
"""Orchestrator for the complete AI Product Manager Copilot workflow.

Workflow:
1. Run the four feedback-analysis agents using existing batch processing.
2. Convert feature clusters into validated feature candidates.
3. Prioritize the candidates.
4. Generate roadmap recommendations.
5. Generate and validate an executive summary.

Existing agents and endpoint contracts remain unchanged.
"""

import hashlib
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Any

from app.schemas.complete_analysis import (
    CompleteAnalysisRequest,
    CompleteAnalysisResult,
)
from app.schemas.feature_prioritization import (
    FeatureCandidate,
    FeaturePrioritizationRequest,
    PrioritizationContext,
)
from app.services.orchestrator import run_all_analyses
from app.services.batch_orchestrator import run_batched_analyses
from app.services import feature_prioritization_agent
from app.services.milestone_strategy_agent import (
    generate_roadmap_recommendations,
    generate_executive_summary,
)

logger = logging.getLogger(__name__)

REQUIRED_ANALYSIS_AGENTS = (
    "themes",
    "pain_points",
    "feature_clusters",
    "trends",
)

SUCCESS_AGENT_STATUSES = {
    "completed",
    "completed_no_candidates",
}


# ---------------------------------------------------------------------------
# Serialization and normalization helpers
# ---------------------------------------------------------------------------


def _to_dict(value: Any) -> dict[str, Any]:
    """Convert a dictionary or Pydantic model into a plain dictionary."""
    if isinstance(value, dict):
        return value

    if hasattr(value, "model_dump"):
        data = value.model_dump(mode="json")
        if isinstance(data, dict):
            return data

    raise TypeError(
        "Expected a dictionary or Pydantic model, "
        f"got {type(value).__name__}."
    )


def _get_list(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Safely extract a list of dictionaries from an agent result."""
    value = data.get(key, [])
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _as_dict(value: Any) -> dict[str, Any]:
    """Return a dictionary for nested values, otherwise an empty dictionary."""
    return value if isinstance(value, dict) else {}


def _extract_prioritized_features(
    prioritization: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Read prioritized features from supported response envelopes.

    The prioritization service normally returns a ``result`` object. This
    helper also accepts a direct result object so a harmless response-envelope
    variation does not silently remove all feature opportunities.
    """
    if not isinstance(prioritization, dict):
        return []

    result_data = prioritization.get("result")
    if not isinstance(result_data, dict):
        result_data = prioritization

    features = result_data.get("prioritized_features", [])
    if not isinstance(features, list):
        return []

    return [feature for feature in features if isinstance(feature, dict)]


def _normalize_feature_identity(
    feature_name: str,
    category: str | None,
) -> str:
    """Create a normalized identity from a feature name and category."""
    name = re.sub(r"\s+", " ", feature_name.strip().lower())
    normalized_category = (category or "").strip().lower()
    return f"{name}|{normalized_category}"


def _generate_feature_id(
    feature_name: str,
    category: str | None,
) -> str:
    """Generate a deterministic feature ID."""
    identity = _normalize_feature_identity(feature_name, category)
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12].upper()
    return f"FEAT-{digest}"


# ---------------------------------------------------------------------------
# Feedback analysis and feature preparation
# ---------------------------------------------------------------------------


def _build_feature_candidates(
    analysis: dict[str, Any],
) -> list[FeatureCandidate]:
    """Convert merged feature clusters into validated candidates."""
    results = _as_dict(analysis.get("results"))
    feature_cluster_result = _as_dict(results.get("feature_clusters"))
    clusters = _get_list(feature_cluster_result, "clusters")

    candidates: list[FeatureCandidate] = []
    seen_ids: set[str] = set()

    for cluster in clusters:
        feature_name = str(cluster.get("feature_name") or "").strip()
        if len(feature_name) < 2:
            continue

        category_value = cluster.get("category")
        category = (
            str(category_value).strip()
            if category_value is not None
            else None
        )

        description = str(cluster.get("description") or "").strip()
        if len(description) < 5:
            description = f"Feature opportunity related to {feature_name}."

        feature_id = _generate_feature_id(feature_name, category)
        if feature_id in seen_ids:
            logger.warning(
                "Skipping duplicate feature candidate: %s",
                feature_name,
            )
            continue
        seen_ids.add(feature_id)

        feedback_ids = cluster.get("feedback_ids", [])
        source_channels = cluster.get("source_channels", [])
        if not isinstance(feedback_ids, list):
            feedback_ids = []
        if not isinstance(source_channels, list):
            source_channels = []

        try:
            mention_count = max(0, int(cluster.get("mention_count", 0) or 0))
        except (TypeError, ValueError):
            mention_count = 0

        candidates.append(
            FeatureCandidate(
                feature_id=feature_id,
                feature_name=feature_name,
                description=description,
                category=category,
                mention_count=mention_count,
                feedback_ids=[str(item) for item in feedback_ids],
                source_channels=[str(item) for item in source_channels],
            )
        )

    # Pain-point fallback: Agent 3's previous prompt treated bug reports as
    # unclustered unless customers explicitly requested a feature. That caused
    # actionable reliability/performance issues to disappear before ranking.
    # Convert only evidence-backed Agent 2 pain points into improvement
    # candidates, preserving their original feedback IDs and avoiding duplicates.
    pain_point_result = _as_dict(results.get("pain_points"))
    pain_points = _get_list(pain_point_result, "pain_points")
    for pain_point in pain_points:
        name = str(
            pain_point.get("name")
            or pain_point.get("pain_point")
            or pain_point.get("title")
            or ""
        ).strip()
        description = str(
            pain_point.get("description")
            or pain_point.get("summary")
            or pain_point.get("details")
            or ""
        ).strip()
        category_value = pain_point.get("category") or "Product Improvement"
        category = str(category_value).strip() or "Product Improvement"

        feedback_ids = pain_point.get("feedback_ids", [])
        if not isinstance(feedback_ids, list):
            feedback_ids = []
        feedback_ids = list(dict.fromkeys(str(value).strip() for value in feedback_ids if str(value).strip()))

        # Require traceable evidence. Do not manufacture a candidate from a
        # vague pain point that cannot be tied back to source feedback.
        if len(name) < 3 or not feedback_ids:
            continue

        feature_id = _generate_feature_id(name, category)
        if feature_id in seen_ids:
            continue
        seen_ids.add(feature_id)

        candidates.append(
            FeatureCandidate(
                feature_id=feature_id,
                feature_name=(
                    name if any(word in name.lower() for word in ("improvement", "optimization", "reliability", "stability", "performance"))
                    else f"{name} Improvement"
                ),
                description=description or f"Evidence-backed product improvement for {name}.",
                category=category,
                mention_count=max(1, len(feedback_ids)),
                feedback_ids=feedback_ids,
                source_channels=[],
            )
        )

    return candidates


def _get_analysis_context(
    analysis: dict[str, Any],
) -> PrioritizationContext:
    """Build the context required by the prioritization agent."""
    results = _as_dict(analysis.get("results"))
    themes_result = _as_dict(results.get("themes"))
    pain_points_result = _as_dict(results.get("pain_points"))
    trends_result = _as_dict(results.get("trends"))

    return PrioritizationContext(
        themes=_get_list(themes_result, "themes"),
        pain_points=_get_list(pain_points_result, "pain_points"),
        trends=_get_list(trends_result, "trends"),
    )


# ---------------------------------------------------------------------------
# Strategy context and executive summary
# ---------------------------------------------------------------------------



def _build_strategy_context(
    request: CompleteAnalysisRequest,
    analysis: dict[str, Any],
    candidates: list[FeatureCandidate],
    prioritization: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build a compact shared context for strategy agents."""

    candidate_data = [
        candidate.model_dump(mode="json")
        for candidate in candidates
    ]

    return {
        "source": "complete_product_analysis",
        "product_name": request.product_name,
        "product_context": request.product_context,
        "business_goals": request.business_goals,
        "available_resources": request.available_resources,

        # Keep one authoritative feature list.
        "features": candidate_data,

        # Preserve the original feedback-analysis evidence.
        "analysis": analysis,

        # Preserve prioritization results.
        "prioritization": prioritization,
    }


def _build_executive_summary(
    strategy_context: dict[str, Any],
    prioritized_features: list[dict[str, Any]],
) -> dict[str, Any]:
    """Generate and normalize the executive summary.

    Feature opportunities are reconciled against the actual prioritized
    feature records so IDs and names are authoritative rather than invented
    by the language model.
    """
    summary = generate_executive_summary(strategy_context)
    summary_data = _to_dict(summary)

    # The executive summary schema requires this field. Rebuild it from the
    # prioritization output to keep feature IDs/names consistent with source data.
    actual_opportunities: list[dict[str, str]] = []
    for feature in prioritized_features:
        feature_id = feature.get("feature_id")
        feature_name = feature.get("feature_name") or feature.get("name")
        if not feature_id or not feature_name:
            continue

        business_value = (
            feature.get("business_justification")
            or feature.get("rationale")
            or "Business value assessed during feature prioritization."
        )
        actual_opportunities.append(
            {
                "feature_id": str(feature_id),
                "name": str(feature_name),
                "business_value": str(business_value),
            }
        )

    summary_data["feature_opportunities"] = actual_opportunities
    return summary_data



def _build_fallback_executive_summary(
    request: CompleteAnalysisRequest,
    analysis: dict[str, Any],
    candidates: list[FeatureCandidate],
    prioritized_features: list[dict[str, Any]],
    failure_reason: str,
) -> dict[str, Any]:
    """Build an evidence-based report if the executive-summary LLM call fails.

    This keeps the report usable without pretending that the LLM generation
    succeeded. It only uses information already present in analysis results.
    """
    results = _as_dict(analysis.get("results"))
    themes = _get_list(_as_dict(results.get("themes")), "themes")
    pain_points = _get_list(_as_dict(results.get("pain_points")), "pain_points")
    trends = _get_list(_as_dict(results.get("trends")), "trends")

    def _label(item: dict[str, Any], *keys: str) -> str | None:
        for key in keys:
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    theme_names = [
        value for item in themes
        if (value := _label(item, "name", "theme", "title", "theme_name"))
    ]
    pain_names = [
        value for item in pain_points
        if (value := _label(item, "name", "pain_point", "title"))
    ]
    trend_names = [
        value for item in trends
        if (value := _label(item, "name", "trend", "title", "trend_name"))
    ]

    feature_source = prioritized_features or [
        candidate.model_dump(mode="json") for candidate in candidates
    ]
    opportunities = []
    for feature in feature_source:
        feature_id = feature.get("feature_id")
        feature_name = feature.get("feature_name") or feature.get("name")
        if feature_id and feature_name:
            opportunities.append({
                "feature_id": str(feature_id),
                "name": str(feature_name),
                "business_value": str(
                    feature.get("business_justification")
                    or feature.get("rationale")
                    or "Potential value identified from customer feedback; validate during product planning."
                ),
            })

    evidence_count = len(request.feedback_records)
    summary_text = (
        f"This report summarizes {evidence_count} supplied feedback records for "
        f"{request.product_name}. "
        f"The analysis identified {len(theme_names)} feedback themes, "
        f"{len(pain_names)} pain-point groups, and {len(trend_names)} trends. "
        "The report was assembled from the available analysis results because "
        "automated executive-summary generation did not complete."
    )

    return {
        "report_title": f"{request.product_name} Product Analysis Report",
        "executive_summary": summary_text,
        "product_health": {
            "overall_assessment": (
                "A complete health assessment could not be generated automatically. "
                "Use the evidence sections below as the current analysis snapshot."
            ),
            "strengths": [],
            "weaknesses": pain_names,
            "areas_of_concern": pain_names,
        },
        "customer_insights": {
            "major_pain_points": pain_names,
            "feedback_themes": theme_names,
            "emerging_trends": trend_names,
        },
        "feature_opportunities": opportunities,
        "prioritization_insights": [
            "Feature opportunities are drawn from the available prioritization output "
            "or evidence-backed feature candidates."
        ] if opportunities else [],
        "strategic_recommendations": [],
        "risks_and_assumptions": [
            "This is a deterministic fallback report, not an LLM-generated executive assessment.",
            "Validate priorities and business impact with the product team before making commitments.",
        ],
        "recommended_kpis": [],
        "next_actions": [
            "Review the identified customer pain points and feedback themes.",
            "Validate feature opportunities with product stakeholders.",
            "Retry executive-summary generation after resolving the model error.",
        ],
        "data_limitations": [
            f"Automated executive-summary generation failed: {failure_reason[:500]}",
            "No unsupported product metrics or business outcomes have been inferred.",
        ],
    }


def _validate_executive_summary(
    summary: dict[str, Any] | None,
) -> tuple[bool, str | None]:
    """Check that the generated summary contains displayable report content."""
    if not isinstance(summary, dict) or not summary:
        return False, "The executive summary generator returned an empty response."

    title = summary.get("report_title")
    body = summary.get("executive_summary")

    if not isinstance(title, str) or not title.strip():
        return False, "The executive summary response is missing report_title."

    if not isinstance(body, str) or not body.strip():
        return False, "The executive summary response is missing executive_summary text."

    # The agent's Pydantic schema requires these nested sections. Checking them
    # here gives a clear orchestration error if an unexpected object is returned.
    product_health = summary.get("product_health")
    customer_insights = summary.get("customer_insights")
    if not isinstance(product_health, dict):
        return False, "The executive summary response is missing product_health."
    if not isinstance(customer_insights, dict):
        return False, "The executive summary response is missing customer_insights."

    return True, None


# ---------------------------------------------------------------------------
# Complete workflow
# ---------------------------------------------------------------------------


def run_complete_analysis(
    request: CompleteAnalysisRequest,
) -> CompleteAnalysisResult:
    """Execute the complete product analysis workflow."""
    stage_status: dict[str, str] = {
        "feedback_analysis": "pending",
        "feature_candidate_generation": "pending",
        "feature_prioritization": "pending",
        "roadmap_generation": "pending",
        "executive_summary_generation": "pending",
    }
    errors: list[str] = []
    stage_timings_seconds: dict[str, float] = {}

    analysis: dict[str, Any] = {}
    prioritization: dict[str, Any] | None = None
    roadmap: dict[str, Any] | None = None
    executive_summary: dict[str, Any] | None = None
    candidates: list[FeatureCandidate] = []

    # Stage 1: Run the four analysis agents with batch support.
    stage_started = time.perf_counter()
    try:
        analysis_result = run_batched_analyses(
            records=request.feedback_records,
            single_batch_runner=lambda batch: run_all_analyses(records=batch),
            batch_size=request.batch_size,
        )
        analysis = _to_dict(analysis_result)
        stage_status["feedback_analysis"] = str(
            analysis.get("status", "unknown")
        )
    except Exception as exc:
        logger.exception("Complete analysis failed during feedback analysis.")
        errors.append(f"Feedback analysis failed: {exc}")
        stage_status["feedback_analysis"] = "failed"
        stage_status["feature_candidate_generation"] = "skipped_dependency"
        stage_status["feature_prioritization"] = "skipped_dependency"
        stage_status["roadmap_generation"] = "skipped_dependency"
        stage_status["executive_summary_generation"] = "skipped_dependency"
        return CompleteAnalysisResult(
            success=False,
            status="failed",
            product_name=request.product_name,
            analysis={},
            stage_status=stage_status,
            errors=errors,
            stage_timings_seconds={
                "feedback_analysis": round(time.perf_counter() - stage_started, 3)
            },
        )
    stage_timings_seconds["feedback_analysis"] = round(
        time.perf_counter() - stage_started, 3
    )

    # Stage 2: Ensure every required feedback-analysis agent succeeded.
    agent_status = _as_dict(analysis.get("agent_status"))
    failed_agents = [
        agent
        for agent in REQUIRED_ANALYSIS_AGENTS
        if agent_status.get(agent) not in SUCCESS_AGENT_STATUSES
    ]

    if failed_agents:
        logger.warning(
            "Some feedback agents failed: %s. "
            "Continuing with available analysis results.",
            ", ".join(failed_agents),
        )
        errors.append(
            "Some feedback agents failed: "
            + ", ".join(failed_agents)
            + ". Strategy generation will use available results."
        )

    # Stage 3: Convert feature clusters into validated candidates.
    stage_started = time.perf_counter()
    try:
        candidates = _build_feature_candidates(analysis)
        stage_status["feature_candidate_generation"] = (
            "completed" if candidates else "completed_no_candidates"
        )
    except Exception as exc:
        logger.exception("Feature candidate generation failed.")
        errors.append(f"Feature candidate generation failed: {exc}")
        stage_status["feature_candidate_generation"] = "failed"
        candidates = []
    stage_timings_seconds["feature_candidate_generation"] = round(
        time.perf_counter() - stage_started, 3
    )

    # Stage 4: Prioritize candidates when there are features to prioritize.
    stage_started = time.perf_counter()
    if candidates:
        try:
            prioritization_request = FeaturePrioritizationRequest(
                product_name=request.product_name,
                product_context=request.product_context,
                features=candidates,
                analysis_context=_get_analysis_context(analysis),
                business_goals=request.business_goals,
                available_resources=request.available_resources,
                prioritization_strategy=request.prioritization_strategy,
            )
            prioritization_result = feature_prioritization_agent.prioritize_features(
                prioritization_request
            )
            prioritization = _to_dict(prioritization_result)
            stage_status["feature_prioritization"] = "completed"
        except Exception as exc:
            logger.exception("Feature prioritization failed.")
            errors.append(f"Feature prioritization failed: {exc}")
            stage_status["feature_prioritization"] = "failed"
    else:
        stage_status["feature_prioritization"] = "skipped_no_features"
    stage_timings_seconds["feature_prioritization"] = round(
        time.perf_counter() - stage_started, 3
    )

    # Build context once and pass the same context to both strategy agents.
    strategy_context = _build_strategy_context(
        request=request,
        analysis=analysis,
        candidates=candidates,
        prioritization=prioritization,
    )

    # Stages 5 and 6 are independent after strategy_context is built.
    # Run both in parallel; each receives its own copied ContextVar context.
    prioritized_features = _extract_prioritized_features(prioritization)

    
    def _generate_roadmap():
        started = time.perf_counter()

        try:
            result = generate_roadmap_recommendations(
                strategy_context
            )
            return _to_dict(result)

        except Exception:
            logger.exception(
                "Roadmap generation failed during complete analysis."
            )
            raise

        finally:
            elapsed = time.perf_counter() - started

            stage_timings_seconds["roadmap_generation"] = round(
                elapsed, 3
            )

            logger.info(
                "LATENCY roadmap_generation=%.3fs",
                elapsed,
            )

    def _generate_summary():
        started = time.perf_counter()

        try:
            summary = _build_executive_summary(
                strategy_context=strategy_context,
                prioritized_features=prioritized_features,
            )

            is_valid, validation_error = _validate_executive_summary(
                summary
            )

            if not is_valid:
                raise ValueError(
                    validation_error or "Executive summary is invalid."
                )

            return summary

        except Exception:
            logger.exception(
                "Executive summary generation failed."
            )
            raise

        finally:
            elapsed = time.perf_counter() - started

            stage_timings_seconds[
                "executive_summary_generation"
            ] = round(elapsed, 3)

            logger.info(
                "LATENCY executive_summary_generation=%.3fs",
                elapsed,
            )

    with ThreadPoolExecutor(
        max_workers=2,
        thread_name_prefix="strategy-generation",
    ) as executor:
        roadmap_future = executor.submit(
            copy_context().run,
            _generate_roadmap,
        )
        summary_future = executor.submit(
            copy_context().run,
            _generate_summary,
        )

        try:
            roadmap = roadmap_future.result()
            stage_status["roadmap_generation"] = "completed"
        except Exception as exc:
            logger.exception("Roadmap generation failed.")
            errors.append(f"Roadmap generation failed: {exc}")
            stage_status["roadmap_generation"] = "failed"

        try:
            executive_summary = summary_future.result()
            stage_status["executive_summary_generation"] = "completed"
            logger.info(
                "Executive summary generated successfully for product '%s'.",
                request.product_name,
            )
        except Exception as exc:
            logger.exception("Executive summary generation failed.")
            errors.append(
                f"Executive summary LLM generation failed; an evidence-based "
                f"fallback report was created: {exc}"
            )
            executive_summary = _build_fallback_executive_summary(
                request=request,
                analysis=analysis,
                candidates=candidates,
                prioritized_features=prioritized_features,
                failure_reason=str(exc),
            )
            stage_status["executive_summary_generation"] = "completed_fallback"

    # Stage 7: Determine the overall workflow status.
    failed_stages = [
        stage for stage, status in stage_status.items() if status == "failed"
    ]
    skipped_stages = [
        stage
        for stage, status in stage_status.items()
        if status.startswith("skipped")
    ]

    used_fallback_summary = (
        stage_status.get("executive_summary_generation") == "completed_fallback"
    )
    overall_status = (
        "partial_success"
        if failed_stages or skipped_stages or used_fallback_summary
        else "completed"
    )

    logger.info(
        "COMPLETE ANALYSIS STAGE TIMINGS | product=%s | timings=%s",
        request.product_name,
        stage_timings_seconds,
    )

    return CompleteAnalysisResult(
        success=overall_status == "completed",
        status=overall_status,
        product_name=request.product_name,
        analysis=analysis,
        prioritization=prioritization,
        roadmap=roadmap,
        executive_summary=executive_summary,
        stage_status=stage_status,
        errors=errors,
        token_usage=analysis.get("token_usage", {}),
        stage_timings_seconds=stage_timings_seconds,
    )
