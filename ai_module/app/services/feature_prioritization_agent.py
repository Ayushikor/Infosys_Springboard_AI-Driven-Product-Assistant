
"""
CrewAI service for the Feature Prioritization Agent.

Agent 3 consumes:
- Candidate features from Feature Clustering
- Theme Extraction context
- Pain Point Identification context
- Trend Analysis context
- Product and business goals

Gemini evaluates feature value and recommends priorities.
Python validates feature references, ranking, and dependencies.
"""

import json
import logging
import os
import time

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from crewai import Agent, Crew, LLM, Process, Task
from pydantic import BaseModel, ValidationError

from app.core.config import settings

from app.schemas.feature_prioritization import (
    FeaturePrioritizationRequest,
    FeaturePrioritizationOutput,
    FeaturePrioritizationResult,
    build_feature_prioritization_result,
)

from app.services.token_usage import kickoff_with_token_tracking
from app.services.model_router import create_gemini_llm, execute_with_model_failover


logger = logging.getLogger(__name__)


class FeaturePrioritizationError(RuntimeError):
    """Raised when feature prioritization fails."""


# =========================================================
# GEMINI CONFIGURATION
# =========================================================

def _create_llm(model_name: str | None = None) -> LLM:
    """Create the selected provider model through the shared router."""
    return create_gemini_llm(model_name=model_name, temperature=0.1)


# =========================================================
# SERIALIZATION HELPERS
# =========================================================

def _serialize_context(context: Any) -> Any:
    """Convert Pydantic objects into JSON-compatible data."""

    if isinstance(context, BaseModel):
        return context.model_dump(mode="json")

    if isinstance(context, list):
        return [
            _serialize_context(item)
            for item in context
        ]

    if isinstance(context, dict):
        return {
            key: _serialize_context(value)
            for key, value in context.items()
        }

    return context


def _prepare_agent_context(
    request: FeaturePrioritizationRequest,
) -> dict[str, str]:
    """Prepare compact JSON context for Gemini."""

    features = [
        feature.model_dump(mode="json")
        for feature in request.features
    ]

    analysis_context = _serialize_context(
        request.analysis_context
    )

    return {
        "product_name": request.product_name,
        "product_context": request.product_context or "",
        "features": json.dumps(
            features,
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        "analysis_context": json.dumps(
            analysis_context,
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        "business_goals": json.dumps(
            request.business_goals,
            ensure_ascii=False,
        ),
        "available_resources": (
            request.available_resources or "Not specified"
        ),
        "prioritization_strategy": request.prioritization_strategy,
    }


# =========================================================
# PARSE CREWAI OUTPUT
# =========================================================

def _parse_crew_output(
    crew_output: Any,
) -> FeaturePrioritizationOutput:
    """Parse CrewAI output into the strict Pydantic schema."""

    structured_output = getattr(
        crew_output,
        "pydantic",
        None,
    )

    if isinstance(
        structured_output,
        FeaturePrioritizationOutput,
    ):
        return structured_output

    if isinstance(structured_output, BaseModel):
        return FeaturePrioritizationOutput.model_validate(
            structured_output.model_dump()
        )

    if isinstance(structured_output, dict):
        return FeaturePrioritizationOutput.model_validate(
            structured_output
        )

    json_output = getattr(
        crew_output,
        "json_dict",
        None,
    )

    if isinstance(json_output, dict):
        return FeaturePrioritizationOutput.model_validate(
            json_output
        )

    raw_output = getattr(
        crew_output,
        "raw",
        None,
    )

    if raw_output is None:
        raw_output = str(crew_output)

    if isinstance(raw_output, dict):
        return FeaturePrioritizationOutput.model_validate(
            raw_output
        )

    if not isinstance(raw_output, str):
        raise FeaturePrioritizationError(
            "Gemini returned an unsupported output format."
        )

    cleaned_output = raw_output.strip()

    if cleaned_output.startswith("```"):
        cleaned_output = cleaned_output.replace(
            "```json",
            "",
            1,
        ).replace(
            "```",
            "",
        ).strip()

    try:
        parsed_data = json.loads(cleaned_output)

        return FeaturePrioritizationOutput.model_validate(
            parsed_data
        )

    except (json.JSONDecodeError, ValidationError) as exc:
        raise FeaturePrioritizationError(
            "Gemini returned invalid feature prioritization data."
        ) from exc


# =========================================================
# VALIDATE FEATURE REFERENCES
# =========================================================

def _validate_feature_assignments(
    output: FeaturePrioritizationOutput,
    request: FeaturePrioritizationRequest,
) -> None:
    """Ensure Gemini prioritizes exactly the supplied features."""

    input_ids = {
        feature.feature_id
        for feature in request.features
    }

    output_ids = {
        feature.feature_id
        for feature in output.prioritized_features
    }

    unknown_ids = output_ids - input_ids
    missing_ids = input_ids - output_ids

    if unknown_ids:
        raise FeaturePrioritizationError(
            "Gemini returned unknown feature IDs: "
            f"{sorted(unknown_ids)}"
        )

    if missing_ids:
        raise FeaturePrioritizationError(
            "Gemini omitted supplied feature IDs: "
            f"{sorted(missing_ids)}"
        )

    for feature in output.prioritized_features:
        if feature.feature_id in feature.dependencies:
            raise FeaturePrioritizationError(
                f"Feature '{feature.feature_id}' cannot depend on itself."
            )

        unknown_dependencies = (
            set(feature.dependencies) - input_ids
        )

        if unknown_dependencies:
            raise FeaturePrioritizationError(
                f"Feature '{feature.feature_id}' has unknown dependencies: "
                f"{sorted(unknown_dependencies)}"
            )

    # Verify that the generated feature names match the supplied
    # feature IDs. Keep the original names and descriptions as source data.
    source_features = {
        feature.feature_id: feature
        for feature in request.features
    }

    for prioritized in output.prioritized_features:
        source = source_features[prioritized.feature_id]

        if prioritized.feature_name.strip().lower() != (
            source.feature_name.strip().lower()
        ):
            raise FeaturePrioritizationError(
                f"Feature name mismatch for ID '{prioritized.feature_id}'."
            )

        prioritized.feature_name = source.feature_name
        prioritized.description = source.description


# =========================================================
# CREATE PRIORITIZATION CREW
# =========================================================

def _create_prioritization_crew(model_name: str | None = None) -> Crew:
    """Create the feature prioritization agent and task."""

    llm = _create_llm(model_name)

    prioritization_agent = Agent(
        role="Senior Product Strategy and Feature Prioritization Analyst",

        goal=(
            "Evaluate product features using customer evidence, "
            "business value, urgency, implementation effort, and "
            "strategic alignment. Produce a defensible and ranked "
            "feature roadmap."
        ),

        backstory=(
            "You are an experienced product manager and product "
            "strategy analyst. You specialize in translating customer "
            "feedback, product analytics, and business objectives into "
            "evidence-based product roadmaps. You use structured "
            "prioritization methods and explain the reasoning behind "
            "every recommendation."
        ),

        llm=llm,
        verbose=False,
        allow_delegation=False,
    )


    prioritization_task = Task(
        description="""
Prioritize the supplied product features using the provided evidence.

PRODUCT:
{product_name}

PRODUCT CONTEXT:
{product_context}

FEATURES:
{features}

FEEDBACK ANALYSIS:
{analysis_context}

BUSINESS GOALS:
{business_goals}

AVAILABLE RESOURCES:
{available_resources}

STRATEGY:
{prioritization_strategy}

Evaluate every supplied feature. Use customer feedback, themes,
pain points, trends, business goals, and resource constraints.

For each feature, return:
- Exact feature_id and feature_name
- A concise description
- Five scores from 1 to 5:
  customer_impact, business_value, urgency,
  implementation_effort, confidence
- A rationale supported by the supplied evidence
- Customer evidence and business justification
- Dependencies, risks, implementation considerations

SCORING:
Use this exact formula:
weighted_score = (
    customer_impact * 0.30
    + business_value * 0.25
    + urgency * 0.20
    + (6 - implementation_effort) * 0.15
    + confidence * 0.10
) * 20

Round weighted_score to two decimal places.

STRATEGY:
- balanced: use the formula as written.
- customer_value: emphasize customer impact and evidence.
- business_impact: emphasize business value and business goals.
- quick_wins: favor high-value features with lower effort.

Keep the formula unchanged for every strategy.

PRIORITY:
- P0 - Critical: severe issue requiring immediate attention.
- P1 - High: high-value feature to address soon.
- P2 - Medium: useful feature for a later release.
- P3 - Low: lower-impact backlog item.

RELEASE:
- P0: Immediate
- P1: Next Release
- P2: Future Release
- P3: Backlog

ORDERING:
Rank features by weighted_score, highest first.
Every feature must have one unique consecutive rank starting at 1.

STRICT RULES:
- Include every supplied feature exactly once.
- Do not invent features, IDs, evidence, or dependencies.
- Preserve supplied feature IDs and names exactly.
- Do not invent customer statistics or business results.
- Do not treat mention_count alone as business priority.
- Do not create self-dependencies.
- Use only dependencies supported by the supplied context.
- Clearly identify missing evidence or assumptions.
- Summary counts must match the final priority assignments.

Return only structured output matching FeaturePrioritizationOutput.
""",
        expected_output="""
A valid FeaturePrioritizationOutput containing:
prioritization_method, scoring_explanation, prioritized_features,
and summary. Include all supplied features exactly once, with
five-dimensional scores, weighted scores, ranks, priorities,
release recommendations, evidence, rationale, risks, and dependencies.
""",
        agent=prioritization_agent,
        output_pydantic=FeaturePrioritizationOutput,
    )


    return Crew(
        agents=[prioritization_agent],
        tasks=[prioritization_task],
        process=Process.sequential,
        verbose=False,
    )


# =========================================================
# RETRY CONFIGURATION
# =========================================================

def _get_retry_settings() -> tuple[int, float]:
    """Read retry settings from environment variables."""

    max_attempts = max(
        1,
        int(
            os.getenv(
                "FEATURE_PRIORITIZATION_MAX_ATTEMPTS",
                "2",
            )
        ),
    )

    retry_delay = max(
        0.0,
        float(
            os.getenv(
                "FEATURE_PRIORITIZATION_RETRY_DELAY_SECONDS",
                "1",
            )
        ),
    )

    return max_attempts, retry_delay


def _is_retryable_error(exc: Exception) -> bool:
    """Identify errors that may succeed on retry."""

    message = str(exc).lower()

    retryable_terms = (
        "timeout",
        "timed out",
        "rate limit",
        "429",
        "500",
        "502",
        "503",
        "504",
        "temporarily unavailable",
        "connection reset",
        "connection error",
        "resource exhausted",
        "overloaded",
    )

    return any(
        term in message
        for term in retryable_terms
    )


# =========================================================
# MAIN FEATURE PRIORITIZATION FUNCTION
# =========================================================

def prioritize_features(
    request: FeaturePrioritizationRequest,
) -> FeaturePrioritizationResult:
    """
    Prioritize product features using Gemini and CrewAI.

    Input:
        Feature candidates and existing analysis context.

    Output:
        Ranked and validated feature prioritization result.
    """

    if not request.features:
        raise FeaturePrioritizationError(
            "No feature candidates were supplied."
        )

    try:
        context = _prepare_agent_context(request)

        max_attempts, retry_delay = _get_retry_settings()

        last_error = None

        for attempt in range(1, max_attempts + 1):

            try:
                crew_result = execute_with_model_failover(
                    "feature_prioritization",
                    lambda selected_model: kickoff_with_token_tracking(
                        _create_prioritization_crew(selected_model),
                        "feature_prioritization",
                        model=selected_model,
                        inputs=context,
                    ),
                )

                output = _parse_crew_output(
                    crew_result
                )

                _validate_feature_assignments(
                    output,
                    request,
                )

                result = build_feature_prioritization_result(
                    product_name=request.product_name,
                    output=output,
                    prioritization_id=str(uuid4()),
                    generated_at=datetime.now(
                        timezone.utc
                    ).isoformat(),
                )

                logger.info(
                    "Feature prioritization completed: "
                    "%d features evaluated for product '%s'.",
                    len(request.features),
                    request.product_name,
                )

                return result

            except Exception as exc:
                last_error = exc

                retryable = _is_retryable_error(exc)

                logger.exception(
                    "Feature prioritization attempt %d/%d failed.",
                    attempt,
                    max_attempts,
                )

                if not retryable or attempt >= max_attempts:
                    break

                if retry_delay:
                    time.sleep(
                        retry_delay * (2 ** (attempt - 1))
                    )

        raise FeaturePrioritizationError(
            "Feature prioritization failed after "
            f"{max_attempts} attempt(s): {last_error}"
        ) from last_error

    except FeaturePrioritizationError:
        raise

    except Exception as exc:
        logger.exception(
            "Unexpected feature prioritization failure."
        )

        raise FeaturePrioritizationError(
            "Feature prioritization could not be completed."
        ) from exc
