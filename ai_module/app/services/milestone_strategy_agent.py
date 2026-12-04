
"""
CrewAI service for Milestone 4 strategy generation.

Responsibilities:
1. Generate roadmap recommendations.
2. Generate executive summaries.

The service consumes upstream analysis and prioritization results.
Gemini generates strategic recommendations.
Pydantic validates response structures.
Python validates feature references where source candidates are available.
"""

import json
import logging
import os
import time
from typing import Any

from crewai import Agent, Crew, Process, Task
from pydantic import BaseModel, ValidationError

from app.core.config import settings
from app.schemas.milestone_strategy import (
    ExecutiveSummaryResult,
    RoadmapRecommendationResult,
)

from app.services.feature_prioritization_agent import _create_llm
from app.services.token_usage import kickoff_with_token_tracking
from app.services.model_router import execute_with_model_failover


logger = logging.getLogger(__name__)


# =========================================================
# CONFIGURATION
# =========================================================

MAX_RETRIES = int(os.getenv("STRATEGY_MAX_RETRIES", "2"))
RETRY_DELAY = float(os.getenv("STRATEGY_RETRY_DELAY", "2"))


# =========================================================
# CONTEXT PREPARATION
# =========================================================

def _serialize_context(context: Any) -> Any:
    """
    Convert Pydantic models and nested objects into JSON-compatible data.
    """

    if isinstance(context, BaseModel):
        return context.model_dump(mode="json")

    if isinstance(context, dict):
        return {
            str(key): _serialize_context(value)
            for key, value in context.items()
        }

    if isinstance(context, (list, tuple)):
        return [
            _serialize_context(item)
            for item in context
        ]

    if hasattr(context, "model_dump"):
        return context.model_dump(mode="json")

    return context


def _prepare_context(context: Any) -> str:
    """
    Convert context into compact JSON to reduce token consumption.
    """

    serialized = _serialize_context(context)

    if not serialized:
        raise ValueError(
            "Strategy generation context cannot be empty."
        )

    return json.dumps(
        serialized,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )


# =========================================================
# OUTPUT PARSING
# =========================================================

def _parse_json_output(crew_result: Any) -> dict[str, Any]:
    """
    Parse CrewAI output from Pydantic, JSON dictionary, or raw text.
    """

    # CrewAI may return a Pydantic object directly.
    pydantic_output = getattr(
        crew_result,
        "pydantic",
        None,
    )

    if pydantic_output is not None:
        if isinstance(pydantic_output, BaseModel):
            return pydantic_output.model_dump()

        if isinstance(pydantic_output, dict):
            return pydantic_output

    # CrewAI may expose parsed JSON as json_dict.
    json_output = getattr(
        crew_result,
        "json_dict",
        None,
    )

    if isinstance(json_output, dict):
        return json_output

    # Handle direct dictionary output.
    if isinstance(crew_result, dict):
        return crew_result

    # Otherwise, parse raw text.
    raw_output = getattr(
        crew_result,
        "raw",
        crew_result,
    )

    if not isinstance(raw_output, str):
        raise ValueError(
            "CrewAI returned an unsupported output format."
        )

    cleaned = raw_output.strip()

    # Remove Markdown code fences.
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()

        if lines and lines[0].startswith("```"):
            lines = lines[1:]

        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]

        cleaned = "\n".join(lines).strip()

        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()

    # Extract JSON object if the model added surrounding text.
    start = cleaned.find("{")
    end = cleaned.rfind("}")

    if start == -1 or end == -1 or end < start:
        raise ValueError(
            "Gemini did not return a valid JSON object."
        )

    cleaned = cleaned[start:end + 1]

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Unable to parse Gemini JSON output: {exc}"
        ) from exc

    if not isinstance(parsed, dict):
        raise ValueError(
            "Expected a JSON object from Gemini."
        )

    return parsed


# =========================================================
# OUTPUT NORMALIZATION
# =========================================================

def _normalize_prioritization_insights(value: Any) -> list[str]:
    """
    Gemini sometimes returns prioritization_insights as an object
    instead of the schema-required list[str]. Convert either shape
    into a safe, readable list of strings.
    """

    if value is None:
        return []

    if isinstance(value, list):
        normalized = []
        for item in value:
            if isinstance(item, str):
                cleaned = item.strip()
                if cleaned:
                    normalized.append(cleaned)
            elif isinstance(item, dict):
                normalized.extend(
                    _normalize_prioritization_insights(item)
                )
            else:
                cleaned = str(item).strip()
                if cleaned:
                    normalized.append(cleaned)
        return normalized

    if isinstance(value, dict):
        normalized = []
        for key, item in value.items():
            key_label = str(key).replace("_", " ").strip().capitalize()

            if item is None or item == "":
                continue

            if isinstance(item, (list, dict)):
                nested = _normalize_prioritization_insights(item)
                normalized.extend(
                    f"{key_label}: {entry}" for entry in nested
                )
            else:
                normalized.append(f"{key_label}: {item}")
        return normalized

    if isinstance(value, str):
        cleaned = value.strip()
        return [cleaned] if cleaned else []

    return [str(value)]



def _normalize_executive_summary_output(
    result: dict[str, Any],
) -> dict[str, Any]:
    """Normalize Gemini output to match ExecutiveSummaryResult."""
    result = dict(result)

    def normalize_list(value: Any, field_name: str = "") -> list[str]:
        if value is None:
            return []

        if isinstance(value, str):
            value = value.strip()
            return [value] if value else []

        if isinstance(value, list):
            normalized = []
            for item in value:
                normalized.extend(normalize_list(item, field_name))
            return normalized

        if isinstance(value, dict):
            normalized = []

            for key, item in value.items():
                if item is None or item == "":
                    continue

                label = str(key).replace("_", " ").capitalize()

                if isinstance(item, (dict, list)):
                    normalized.extend(
                        f"{label}: {entry}"
                        for entry in normalize_list(item, field_name)
                    )
                else:
                    normalized.append(f"{label}: {item}")

            return normalized

        return [str(value)]

    list_fields = (
        "prioritization_insights",
        "risks_and_assumptions",
        "recommended_kpis",
        "next_actions",
        "data_limitations",
    )

    for field in list_fields:
        result[field] = normalize_list(result.get(field), field)

    return result



# =========================================================
# FEATURE REFERENCE VALIDATION
# =========================================================

def _extract_candidate_feature_ids(
    context: Any,
) -> set[str] | None:
    """
    Extract feature IDs from commonly used context structures.

    Supported keys:
    - features
    - feature_candidates

    Returns None when candidate features are not supplied.
    """

    serialized = _serialize_context(context)

    if not isinstance(serialized, dict):
        return None

    candidates = serialized.get("features")

    if candidates is None:
        candidates = serialized.get("feature_candidates")

    if not isinstance(candidates, list):
        return None

    feature_ids = set()

    for feature in candidates:
        if not isinstance(feature, dict):
            continue

        feature_id = feature.get("feature_id")

        if feature_id is not None:
            feature_ids.add(str(feature_id))

    return feature_ids

def _normalize_roadmap_output(result: dict[str, Any]) -> dict[str, Any]:
    """
    Normalize Gemini roadmap output before Pydantic validation.

    Converts object-based feature references into string feature IDs
    and normalizes list fields without changing the schema.
    """
    result = dict(result)

    def normalize_string_list(value: Any) -> list[str]:
        if value is None:
            return []

        if isinstance(value, str):
            cleaned = value.strip()
            return [cleaned] if cleaned else []

        if not isinstance(value, list):
            value = [value]

        normalized = []

        for item in value:
            if item is None:
                continue

            if isinstance(item, str):
                cleaned = item.strip()
                if cleaned:
                    normalized.append(cleaned)

            elif isinstance(item, dict):
                feature_id = (
                    item.get("feature_id")
                    or item.get("id")
                    or item.get("_id")
                )

                if feature_id is not None:
                    normalized.append(str(feature_id))

            else:
                normalized.append(str(item))

        return normalized

    # Normalize top-level list fields.
    for field in (
        "assumptions",
        "overall_risks",
        "unassigned_features",
    ):
        result[field] = normalize_string_list(result.get(field))

    # Normalize milestone fields and nested tasks.
    milestones = result.get("milestones", [])

    if isinstance(milestones, list):
        normalized_milestones = []

        for milestone in milestones:
            if not isinstance(milestone, dict):
                continue

            milestone = dict(milestone)

            for field in (
                "feature_ids",
                "dependencies",
                "success_metrics",
                "risks",
                "deliverables",
                "acceptance_criteria",
            ):
                milestone[field] = normalize_string_list(
                    milestone.get(field)
                )

            tasks = milestone.get("tasks", [])

            if isinstance(tasks, list):
                normalized_tasks = []

                for task in tasks:
                    if not isinstance(task, dict):
                        continue

                    task = dict(task)

                    for field in (
                        "subtasks",
                        "deliverables",
                        "acceptance_criteria",
                        "dependencies",
                    ):
                        task[field] = normalize_string_list(
                            task.get(field)
                        )

                    normalized_tasks.append(task)

                milestone["tasks"] = normalized_tasks

            normalized_milestones.append(milestone)

        result["milestones"] = normalized_milestones

    return result


def _validate_roadmap_feature_references(
    result: RoadmapRecommendationResult,
    context: Any,
) -> None:
    """
    Validate roadmap assignments against supplied feature candidates.

    Also prevents a feature from being assigned to multiple milestones
    or appearing in both assigned and unassigned lists.
    """

    candidate_ids = _extract_candidate_feature_ids(context)

    if candidate_ids is None:
        logger.warning(
            "Feature candidates were not found in strategy context. "
            "Skipping source feature-reference validation."
        )
        return

    assigned_ids = []

    for milestone in result.milestones:
        assigned_ids.extend(milestone.feature_ids)

    if len(assigned_ids) != len(set(assigned_ids)):
        raise ValueError(
            "A feature cannot be assigned to multiple roadmap milestones "
            "or repeated within a milestone."
        )

    unassigned_ids = result.unassigned_features

    if len(unassigned_ids) != len(set(unassigned_ids)):
        raise ValueError(
            "Unassigned feature IDs must be unique."
        )

    referenced_ids = set(assigned_ids) | set(unassigned_ids)

    unknown_ids = referenced_ids - candidate_ids

    if unknown_ids:
        raise ValueError(
            "Roadmap contains unknown feature IDs: "
            f"{sorted(unknown_ids)}"
        )

    overlap = set(assigned_ids) & set(unassigned_ids)

    if overlap:
        raise ValueError(
            "Features cannot be both assigned and unassigned: "
            f"{sorted(overlap)}"
        )


def _validate_executive_feature_references(
    result: ExecutiveSummaryResult,
    context: Any,
) -> None:
    """
    Validate executive-summary feature opportunities against
    supplied feature candidates.
    """

    candidate_ids = _extract_candidate_feature_ids(context)

    if candidate_ids is None:
        logger.warning(
            "Feature candidates were not found in executive-summary "
            "context. Skipping source feature-reference validation."
        )
        return

    opportunity_ids = [
        opportunity.feature_id
        for opportunity in result.feature_opportunities
    ]

    if len(opportunity_ids) != len(set(opportunity_ids)):
        raise ValueError(
            "Executive-summary feature opportunities must have "
            "unique feature IDs."
        )

    unknown_ids = set(opportunity_ids) - candidate_ids

    if unknown_ids:
        raise ValueError(
            "Executive summary contains unknown feature IDs: "
            f"{sorted(unknown_ids)}"
        )


# =========================================================
# CREW EXECUTION
# =========================================================

def _run_strategy_task(
    task_description: str,
    expected_output: str,
    context: Any,
    tracking_name: str,
) -> dict[str, Any]:
    """
    Execute one strategy-generation task using Gemini and CrewAI.
    """

    context_json = _prepare_context(context)

    def _execute(selected_model: str):
        llm = _create_llm(selected_model)
        agent = Agent(
            role="Senior Product Strategy Consultant",
            goal=("Analyze product evidence and produce accurate, actionable, evidence-based product strategy."),
            backstory=("You are an experienced product strategist. You understand customer feedback analysis, feature prioritization, product roadmaps, business impact, and executive communication. You never invent customer evidence, feature identifiers, or metrics."),
            llm=llm, verbose=False, allow_delegation=False,
        )
        task = Task(description=task_description, expected_output=expected_output, agent=agent)
        crew = Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=False)
        logger.info("Running %s with selected model %s", tracking_name, selected_model)
        return kickoff_with_token_tracking(crew, tracking_name, model=selected_model, inputs={"context": context_json})

    crew_result = execute_with_model_failover(tracking_name, _execute)
    return _parse_json_output(crew_result)



# =========================================================
# ROADMAP RECOMMENDATIONS
# =========================================================

def generate_roadmap_recommendations(
    context: dict[str, Any],
) -> RoadmapRecommendationResult:
    """
    Generate a product roadmap using upstream analysis
    and feature prioritization results.
    """

    task_description = """
You are generating a product roadmap for a Product Manager.

Analyze the following product context:

{context}

Your task is to create a realistic, evidence-based roadmap.

Requirements:

1. Use only the feature IDs provided in the context.
2. Prioritize features using the supplied prioritization results.
3. Consider customer pain points, feature demand, trends,
   business goals, available resources, and dependencies.
4. Organize features into logical implementation milestones.
5. Provide realistic start_week and end_week values.
6. Every milestone must have a clear objective.
7. Include measurable success metrics wherever the context
   provides enough information.
8. Include risks and assumptions where relevant.
9. Features that cannot reasonably be assigned to a milestone
   must appear in unassigned_features.
10. Do not invent feature IDs, customer statistics, or business metrics.
11. Do not assign the same feature to multiple milestones.
12. Do not include a feature in both milestones and unassigned_features.
13. Keep the roadmap practical and consistent with the available resources.
14. Make the roadmap implementation-ready, not just a list of broad strategic themes.
15. Detect whether context.source is \"approved_prd\". For approved PRDs, use the PRD as the primary source and create 3-7 implementation milestones covering the full scope.
16. For approved PRDs, EACH milestone MUST contain 3-6 concrete tasks. Do not return empty tasks arrays. Split work across discovery/design, architecture, implementation, integration, testing, deployment, and documentation as applicable; do not force irrelevant phases.
17. Each task must have a unique task_id, specific title, detailed implementation description, and 2-5 actionable subtasks.
18. Each task must include tangible deliverables and at least 2 testable acceptance_criteria.
19. Add owner_role and estimated_days when reasonable; otherwise use null. Estimate effort as planning guidance, not a promise.
20. Task dependencies must refer to task IDs or milestone IDs that actually exist. Respect dependency order and avoid circular dependencies.
21. Include feature IDs only if they were supplied. For PRD tasks without feature IDs, map them to named PRD requirements/sections in the description.
22. Use CSV-derived themes, pain points, trends, mention counts and feedback evidence only when present. Distinguish observed evidence from recommendations.
23. Do not invent exact customer counts, percentages, dates, staffing levels, or delivery commitments absent from context.
24. Avoid generic filler tasks. Every task must be specific to the product context, PRD requirements, and assigned features.
25. For approved PRDs, ensure the roadmap is detailed enough that a development team can begin work without needing to turn vague milestone labels into tasks themselves.
26. For Complete Product Analysis, each milestone should have a distinct outcome, non-overlapping feature assignment, a sensible week range, and concrete deliverables. If there are too few feature candidates for separate feature-based phases, use evidence-backed product improvement phases based on the supplied themes, pain points, and trends without inventing feature IDs.

Return only a valid JSON object.

Required top-level fields:

- roadmap_title
- overall_objective
- planning_horizon
- milestones
- unassigned_features
- assumptions
- overall_risks
- recommendation_summary

Each milestone must contain:

- milestone_id
- name
- objective
- start_week
- end_week
- feature_ids
- rationale
- dependencies
- success_metrics
- risks
- tasks (each with task_id, title, description, subtasks, deliverables,
  acceptance_criteria, dependencies, owner_role, estimated_days)
- deliverables
- acceptance_criteria

Use empty arrays when no supported items are available. For each milestone,
include actionable tasks with concrete outputs and testable acceptance criteria.
Do not add fields outside this structure.
"""

    expected_output = """
A valid JSON object matching RoadmapRecommendationResult.

The response must contain 3-7 distinct milestones for Complete Product Analysis and 3-7 milestones for approved PRD contexts. Never return a single milestone for a Complete Product Analysis roadmap.
For approved PRD contexts, every milestone must contain 3-6 detailed tasks;
each task must have subtasks, deliverables, at least two acceptance criteria,
dependencies, owner_role, and estimated_days (nullable). All feature references
must use IDs supplied in context. Return complete JSON, never a prose summary.
"""

    last_error = None
    for attempt in range(2):
        attempt_prompt = task_description
        if attempt:
            attempt_prompt += "\n\nREPAIR REQUIREMENT: Your previous response did not satisfy validation. Return a corrected complete JSON roadmap with 3-7 distinct milestones. Check unique IDs, week ranges, and that every feature ID is supplied in context. Do not reduce the roadmap to one milestone."
        result = _run_strategy_task(
            task_description=attempt_prompt,
            expected_output=expected_output,
            context=context,
            tracking_name="roadmap_recommendations",
        )
        try:
            # Normalize Gemini output before schema validation
            result = _normalize_roadmap_output(result)

            # Validate against the Pydantic schema
            validated_result = RoadmapRecommendationResult.model_validate(
                result
            )

            # Validate feature references against upstream analysis
            _validate_roadmap_feature_references(
                validated_result,
                context,
            )

            return validated_result

        except (ValidationError, ValueError) as exc:
                    last_error = exc

        logger.warning(
                "Roadmap validation attempt %s failed: %s",
                attempt + 1,
                exc,
            )

# =========================================================
# EXECUTIVE SUMMARY
# =========================================================

def generate_executive_summary(
    context: dict[str, Any],
) -> ExecutiveSummaryResult:
    """
    Generate an executive-level product analysis summary.
    """

    task_description = """
You are preparing an executive product strategy report.

Analyze the following product context:

{context}

Your task is to create a concise, accurate, evidence-based
executive summary for product leadership.

Requirements:

1. Summarize the current product situation.
2. Identify product strengths and weaknesses using supplied evidence.
3. Summarize major customer pain points.
4. Identify important feedback themes and emerging trends.
5. Highlight feature opportunities using only supplied feature IDs.
6. Explain the business value of each feature opportunity.
7. Summarize prioritization insights using actual supplied results.
8. Provide strategic recommendations.
9. Identify risks, assumptions, and data limitations.
10. Recommend useful KPIs only when they are relevant to the context.
11. Provide clear and actionable next steps.
12. Do not invent feature IDs, feature names, customer statistics,
    prioritization scores, or business results.
13. Do not claim that a feature has a particular score unless that
    score is explicitly provided in the context.
14. If information is unavailable, use an empty list or clearly
    mention the limitation.
15. Keep recommendations consistent with the supplied product goals
    and prioritization strategy.

For feature_opportunities, each item must contain exactly:

- feature_id
- name
- business_value

For strategic_recommendations, each item must contain:

- recommendation
- business_impact
- priority
- rationale

The priority value must be one of:

- Critical
- High
- Medium
- Low

Return only a valid JSON object.

Required top-level fields:

- report_title
- executive_summary
- product_health
- customer_insights
- feature_opportunities
- prioritization_insights
- strategic_recommendations
- risks_and_assumptions
- recommended_kpis
- next_actions
- data_limitations

The product_health object must contain:

- overall_assessment
- strengths
- weaknesses
- areas_of_concern

The customer_insights object must contain:

- major_pain_points
- feedback_themes
- emerging_trends

Do not add fields outside this structure.
"""

    expected_output = """
A valid JSON object matching ExecutiveSummaryResult.

All feature opportunities must reference feature IDs supplied
in the context. Strategic recommendation priorities must use
Critical, High, Medium, or Low.
"""

    result = _run_strategy_task(
        task_description=task_description,
        expected_output=expected_output,
        context=context,
        tracking_name="executive_summary",
    )

    try:
        result = _normalize_executive_summary_output(result)

        validated_result = ExecutiveSummaryResult.model_validate(
            result
        )

        _validate_executive_feature_references(
            validated_result,
            context,
        )

        return validated_result

    except (ValidationError, ValueError) as exc:
        logger.exception(
            "Executive summary validation failed."
        )

        raise ValueError(
            f"Invalid executive summary output: {exc}"
        ) from exc
