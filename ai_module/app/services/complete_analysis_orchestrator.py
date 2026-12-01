
"""
Orchestrator for the complete AI Product Manager Copilot workflow.

Workflow:
1. Run the four feedback-analysis agents using existing batch processing.
2. Convert feature clusters into validated feature candidates.
3. Prioritize the candidates.
4. Generate roadmap recommendations.
5. Generate an executive summary.

Existing agents and endpoints remain unchanged.
"""

import hashlib
import logging
import re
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


def _to_dict(value: Any) -> dict[str, Any]:
    """Convert a Pydantic model or dictionary into a dictionary."""

    if isinstance(value, dict):
        return value

    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")

    raise TypeError(
        f"Expected a dictionary or Pydantic model, got {type(value).__name__}."
    )


def _get_list(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Safely extract a list of dictionaries from an agent result."""

    value = data.get(key, [])

    if not isinstance(value, list):
        return []

    return [
        item
        for item in value
        if isinstance(item, dict)
    ]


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
    """
    Generate a deterministic feature ID.

    The same normalized feature name and category produce the same ID.
    """

    identity = _normalize_feature_identity(
        feature_name,
        category,
    )

    digest = hashlib.sha256(
        identity.encode("utf-8")
    ).hexdigest()[:12].upper()

    return f"FEAT-{digest}"


def _build_feature_candidates(
    analysis: dict[str, Any],
) -> list[FeatureCandidate]:
    """Convert merged feature clusters into validated candidates."""

    results = analysis.get("results", {})

    if not isinstance(results, dict):
        return []

    feature_cluster_result = results.get(
        "feature_clusters",
        {},
    )

    if not isinstance(feature_cluster_result, dict):
        return []

    clusters = _get_list(
        feature_cluster_result,
        "clusters",
    )

    candidates: list[FeatureCandidate] = []
    seen_ids: set[str] = set()

    for cluster in clusters:
        feature_name = str(
            cluster.get("feature_name", "")
        ).strip()

        if len(feature_name) < 2:
            continue

        category_value = cluster.get("category")
        category = (
            str(category_value).strip()
            if category_value is not None
            else None
        )

        description = str(
            cluster.get("description", "")
        ).strip()

        if len(description) < 5:
            description = (
                f"Feature opportunity related to {feature_name}."
            )

        feature_id = _generate_feature_id(
            feature_name,
            category,
        )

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

        candidates.append(
            FeatureCandidate(
                feature_id=feature_id,
                feature_name=feature_name,
                description=description,
                category=category,
                mention_count=max(
                    0,
                    int(cluster.get("mention_count", 0)),
                ),
                feedback_ids=[
                    str(item)
                    for item in feedback_ids
                ],
                source_channels=[
                    str(item)
                    for item in source_channels
                ],
            )
        )

    return candidates


def _get_analysis_context(
    analysis: dict[str, Any],
) -> PrioritizationContext:
    """Build the context required by the prioritization agent."""

    results = analysis.get("results", {})

    if not isinstance(results, dict):
        results = {}

    themes_result = results.get("themes", {})
    pain_points_result = results.get("pain_points", {})
    trends_result = results.get("trends", {})

    if not isinstance(themes_result, dict):
        themes_result = {}

    if not isinstance(pain_points_result, dict):
        pain_points_result = {}

    if not isinstance(trends_result, dict):
        trends_result = {}

    return PrioritizationContext(
        themes=_get_list(themes_result, "themes"),
        pain_points=_get_list(pain_points_result, "pain_points"),
        trends=_get_list(trends_result, "trends"),
    )


def _build_strategy_context(
    request: CompleteAnalysisRequest,
    analysis: dict[str, Any],
    candidates: list[FeatureCandidate],
    prioritization: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build the shared context for roadmap and executive-summary agents."""

    candidate_data = [
        candidate.model_dump(mode="json")
        for candidate in candidates
    ]

    prioritization_result = {}
    if isinstance(prioritization, dict):
        prioritization_result = prioritization.get("result", {})
    if not isinstance(prioritization_result, dict):
        prioritization_result = {}
    prioritized_features = prioritization_result.get("prioritized_features", [])
    if not isinstance(prioritized_features, list):
        prioritized_features = []

    return {
        "product_name": request.product_name,
        "product_context": request.product_context,
        "business_goals": request.business_goals,
        "available_resources": request.available_resources,
        "features": candidate_data,
        "feature_candidates": candidate_data,
        "analysis": analysis,
        "prioritization": prioritization,
        "prioritized_features": prioritized_features,
        "roadmap_generation_guidance": {
            "detail_level": "implementation_ready",
            "include_tasks": True,
            "include_subtasks": True,
            "include_deliverables": True,
            "include_acceptance_criteria": True,
        },
    }


def _build_executive_summary(
    strategy_context: dict[str, Any],
    prioritized_features: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Generate the executive summary.

    Feature opportunities are reconciled against the actual prioritized
    feature records so that the returned IDs and names are authoritative.
    """

    summary = generate_executive_summary(strategy_context)

    summary_data = _to_dict(summary)

    actual_opportunities = []

    for feature in prioritized_features:
        feature_id = feature.get("feature_id")
        feature_name = feature.get("feature_name")

        if not feature_id or not feature_name:
            continue

        business_value = (
            feature.get("business_justification")
            or feature.get("rationale")
            or "Business value assessed during feature prioritization."
        )

        actual_opportunities.append(
            {
                "feature_id": feature_id,
                "name": feature_name,
                "business_value": str(business_value),
            }
        )

    summary_data["feature_opportunities"] = actual_opportunities

    return summary_data


def run_complete_analysis(
    request: CompleteAnalysisRequest,
) -> CompleteAnalysisResult:
    """
    Execute the complete product analysis workflow.

    Large feedback datasets are processed through the existing batch
    orchestrator rather than being passed directly to a single agent run.
    """

    stage_status: dict[str, str] = {
        "feedback_analysis": "pending",
        "feature_candidate_generation": "pending",
        "feature_prioritization": "pending",
        "roadmap_generation": "pending",
        "executive_summary_generation": "pending",
    }

    errors: list[str] = []

    analysis: dict[str, Any] = {}
    prioritization: dict[str, Any] | None = None
    roadmap: dict[str, Any] | None = None
    executive_summary: dict[str, Any] | None = None

    # ---------------------------------------------------------
    # Stage 1: Run the four analysis agents with batch support.
    # ---------------------------------------------------------

    try:
        analysis = run_batched_analyses(
            records=request.feedback_records,
            single_batch_runner=lambda batch: run_all_analyses(
                records=batch
            ),
            batch_size=request.batch_size,
        )

        stage_status["feedback_analysis"] = analysis.get(
            "status",
            "unknown",
        )

    except Exception as exc:
        logger.exception(
            "Complete analysis failed during feedback analysis."
        )

        errors.append(
            f"Feedback analysis failed: {str(exc)}"
        )

        stage_status["feedback_analysis"] = "failed"

        return CompleteAnalysisResult(
            success=False,
            status="failed",
            product_name=request.product_name,
            analysis={},
            stage_status=stage_status,
            errors=errors,
        )

    # ---------------------------------------------------------
    # Stage 2: Check the four upstream agent statuses.
    # ---------------------------------------------------------

    agent_status = analysis.get("agent_status", {})

    if not isinstance(agent_status, dict):
        agent_status = {}

    failed_agents = [
        agent
        for agent in REQUIRED_ANALYSIS_AGENTS
        if agent_status.get(agent) not in SUCCESS_AGENT_STATUSES
    ]

    if failed_agents:
        stage_status["feature_candidate_generation"] = (
            "skipped_dependency"
        )
        stage_status["feature_prioritization"] = (
            "skipped_dependency"
        )
        stage_status["roadmap_generation"] = (
            "skipped_dependency"
        )
        stage_status["executive_summary_generation"] = (
            "skipped_dependency"
        )

        errors.append(
            "Downstream generation skipped because these analysis "
            f"agents did not complete successfully: {', '.join(failed_agents)}."
        )

        return CompleteAnalysisResult(
            success=False,
            status="partial_success",
            product_name=request.product_name,
            analysis=analysis,
            stage_status=stage_status,
            errors=errors,
            token_usage=analysis.get("token_usage", {}),
        )

    # ---------------------------------------------------------
    # Stage 3: Convert feature clusters into feature candidates.
    # ---------------------------------------------------------

    try:
        candidates = _build_feature_candidates(analysis)

        stage_status["feature_candidate_generation"] = (
            "completed"
            if candidates
            else "completed_no_candidates"
        )

    except Exception as exc:
        logger.exception(
            "Feature candidate generation failed."
        )

        errors.append(
            f"Feature candidate generation failed: {str(exc)}"
        )

        stage_status["feature_candidate_generation"] = "failed"

        candidates = []

    # ---------------------------------------------------------
    # Stage 4: Prioritize feature candidates.
    # ---------------------------------------------------------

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

            prioritization_result = (
                feature_prioritization_agent.prioritize_features(
                    prioritization_request
                )
            )

            prioritization = _to_dict(
                prioritization_result
            )

            stage_status["feature_prioritization"] = "completed"

        except Exception as exc:
            logger.exception(
                "Feature prioritization failed."
            )

            errors.append(
                f"Feature prioritization failed: {str(exc)}"
            )

            stage_status["feature_prioritization"] = "failed"

    else:
        stage_status["feature_prioritization"] = (
            "skipped_no_features"
        )

    # ---------------------------------------------------------
    # Stage 5: Generate roadmap recommendations.
    # ---------------------------------------------------------

    if prioritization is not None:
        try:
            strategy_context = _build_strategy_context(
                request=request,
                analysis=analysis,
                candidates=candidates,
                prioritization=prioritization,
            )

            roadmap_result = generate_roadmap_recommendations(
                strategy_context
            )

            roadmap = _to_dict(roadmap_result)

            stage_status["roadmap_generation"] = "completed"

        except Exception as exc:
            logger.exception(
                "Roadmap generation failed."
            )

            errors.append(
                f"Roadmap generation failed: {str(exc)}"
            )

            stage_status["roadmap_generation"] = "failed"

    else:
        stage_status["roadmap_generation"] = (
            "skipped_dependency"
            if candidates
            else "skipped_no_features"
        )

    # ---------------------------------------------------------
    # Stage 6: Generate the executive summary.
    # ---------------------------------------------------------

    try:
        if "strategy_context" not in locals():
            strategy_context = _build_strategy_context(
                request=request,
                analysis=analysis,
                candidates=candidates,
                prioritization=prioritization,
            )

        prioritized_features = []

        if prioritization:
            result_data = prioritization.get("result", {})

            if isinstance(result_data, dict):
                prioritized_features = result_data.get(
                    "prioritized_features",
                    [],
                )

        if not isinstance(prioritized_features, list):
            prioritized_features = []

        executive_summary = _build_executive_summary(
            strategy_context=strategy_context,
            prioritized_features=prioritized_features,
        )

        stage_status["executive_summary_generation"] = "completed"

    except Exception as exc:
        logger.exception(
            "Executive summary generation failed."
        )

        errors.append(
            f"Executive summary generation failed: {str(exc)}"
        )

        stage_status["executive_summary_generation"] = "failed"

    # ---------------------------------------------------------
    # Stage 7: Determine the overall workflow status.
    # ---------------------------------------------------------

    failed_stages = [
        status
        for status in stage_status.values()
        if status == "failed"
    ]

    skipped_stages = [
        status
        for status in stage_status.values()
        if status.startswith("skipped")
    ]

    if failed_stages or skipped_stages:
        overall_status = "partial_success"
    else:
        overall_status = "completed"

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
    )
