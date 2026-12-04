import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    force=True,
)

logging.getLogger().setLevel(logging.INFO)
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from app.services.model_activity import set_run_id, reset_run_id, publish, subscribe, unsubscribe, sse
import asyncio
import queue
from pydantic import BaseModel, ConfigDict, Field

# Enable application-level INFO logs
logging.getLogger().setLevel(logging.INFO)
logging.getLogger("app").setLevel(logging.INFO)

# Schemas
from app.schemas.feedback import FeedbackAnalysis, FeedbackRequest

from app.schemas.theme_extraction import (
    ThemeExtractionRequest,
    ThemeExtractionResult,
)

from app.schemas.pain_point import (
    PainPointExtractionRequest,
    PainPointExtractionResult,
)

from app.schemas.feature_clustering import (
    FeatureClusteringRequest,
    FeatureClusteringResult,
)

from app.schemas.trend_analysis import (
    TrendAnalysisRequest,
    TrendAnalysisResult,
)

from app.schemas.prd import (
    PRDGenerationRequest,
    PRDGenerationResult,
)

from app.schemas.user_story import (
    UserStoryGenerationRequest,
    UserStoryGenerationResult,
)

from app.schemas.feature_prioritization import (
    FeaturePrioritizationRequest,
    FeaturePrioritizationResult,
)

from app.schemas.milestone_strategy import (
    StrategyGenerationRequest,
)

from app.schemas.chat import (
    ChatRequest,
    ChatResponse,
)

from app.schemas.complete_analysis import (
    CompleteAnalysisRequest,
    CompleteAnalysisResult,
)


# Existing AI services
from app.services import (
    feedback_analyzer,
    theme_extraction_agent,
    pain_point_agent,
    feature_clustering_agent,
    trend_analysis_agent,
    prd_generation_agent,
    user_story_agent,
    feature_prioritization_agent,
)

from app.services.milestone_strategy_agent import (
    generate_roadmap_recommendations,
    generate_executive_summary,
)

from app.services.chat_orchestrator import (
    ChatOrchestrationError,
    process_chat,
)

from app.services.orchestrator import (
    OrchestrationError,
    run_all_analyses,
)

from app.services.batch_orchestrator import (
    BatchAnalysisError,
    DEFAULT_BATCH_SIZE,
    MAX_TOTAL_FEEDBACK_RECORDS,
    run_batched_analyses,
    aggregate_batch_responses,
)

from app.services.complete_analysis_orchestrator import (
    run_complete_analysis as orchestrate_complete_analysis,
)


logger = logging.getLogger(__name__)



# =========================================================
# REQUEST MODELS
# =========================================================

class AnalysisRunRequest(BaseModel):
    """Feedback records supplied by the authenticated main backend."""

    model_config = ConfigDict(extra="forbid")

    feedback_records: list[dict[str, Any]] = Field(
        ...,
        min_length=2,
        max_length=MAX_TOTAL_FEEDBACK_RECORDS,
        description="Normalized feedback records (2 to 10,000).",
    )

    batch_size: int = Field(
        default=DEFAULT_BATCH_SIZE,
        ge=2,
        le=500,
        description="Maximum feedback records per AI batch.",
    )


class BatchAggregationRequest(BaseModel):
    """Request to merge previously completed AI batch outputs."""

    model_config = ConfigDict(extra="forbid")

    batch_responses: list[dict[str, Any]] = Field(
        ...,
        min_length=1,
        max_length=5000,
        description="Previously completed batch analysis responses.",
    )

    total_feedback_analyzed: int = Field(
        ...,
        ge=2,
        le=MAX_TOTAL_FEEDBACK_RECORDS,
    )

    source_counts: dict[str, int]

    batch_size: int = Field(
        default=DEFAULT_BATCH_SIZE,
        ge=2,
        le=500,
    )


# =========================================================
# FASTAPI APPLICATION
# =========================================================

app = FastAPI(
    title="AI Feedback Intelligence",
    description=(
        "AI-powered customer feedback analysis using four "
        "specialized sequential agents, batch execution, "
        "and deterministic batch aggregation."
    ),
    version="1.3.0",
)


# =========================================================
# HEALTH CHECK
# =========================================================

@app.get("/health")
def health() -> dict[str, str]:
    return {
        "status": "ok",
        "service": "ai_module",
    }


# =========================================================
# SINGLE FEEDBACK ANALYSIS
# =========================================================

@app.post(
    "/feedback/analyze",
    response_model=FeedbackAnalysis,
)
def analyze_feedback(
    request: FeedbackRequest,
) -> FeedbackAnalysis:

    try:
        return feedback_analyzer.analyze_feedback(request.text)

    except feedback_analyzer.FeedbackAnalysisError:
        raise HTTPException(
            status_code=503,
            detail="Feedback analysis is temporarily unavailable.",
        ) from None


# =========================================================
# AGENT 1: THEME EXTRACTION
# =========================================================

@app.post(
    "/themes/extract",
    response_model=ThemeExtractionResult,
)
def extract_themes(
    request: ThemeExtractionRequest,
) -> ThemeExtractionResult:

    try:
        return theme_extraction_agent.extract_themes(request)

    except theme_extraction_agent.ThemeExtractionError:
        raise HTTPException(
            status_code=503,
            detail="Theme extraction is temporarily unavailable.",
        ) from None


# =========================================================
# AGENT 2: PAIN POINT IDENTIFICATION
# =========================================================

@app.post(
    "/pain-points/identify",
    response_model=PainPointExtractionResult,
)
def identify_pain_points(
    request: PainPointExtractionRequest,
) -> PainPointExtractionResult:

    try:
        return pain_point_agent.identify_pain_points(request)

    except pain_point_agent.PainPointExtractionError:
        raise HTTPException(
            status_code=503,
            detail="Pain-point identification is temporarily unavailable.",
        ) from None


# =========================================================
# AGENT 3: FEATURE CLUSTERING
# =========================================================

@app.post(
    "/features/cluster",
    response_model=FeatureClusteringResult,
)
def cluster_features(
    request: FeatureClusteringRequest,
) -> FeatureClusteringResult:

    try:
        return feature_clustering_agent.identify_feature_clusters(
            request
        )

    except feature_clustering_agent.FeatureClusteringError:
        raise HTTPException(
            status_code=503,
            detail="Feature clustering is temporarily unavailable.",
        ) from None


# =========================================================
# AGENT 4: TREND ANALYSIS
# =========================================================

@app.post(
    "/trends/analyze",
    response_model=TrendAnalysisResult,
)
def analyze_trends(
    request: TrendAnalysisRequest,
) -> TrendAnalysisResult:

    try:
        return trend_analysis_agent.analyze_feedback_trends(
            request
        )

    except trend_analysis_agent.TrendAnalysisError:
        raise HTTPException(
            status_code=503,
            detail="Trend analysis is temporarily unavailable.",
        ) from None

# =========================================================
# AGENT 5: PRD GENERATION
# =========================================================


@app.post(
    "/prd/generate",
    response_model=PRDGenerationResult,
)
def generate_product_requirements(
    request: PRDGenerationRequest,
) -> PRDGenerationResult:
    """
    Generate a Product Requirements Document.

    Consumes:
        Selected feature cluster from Agent 3.
        Original customer feedback.
        Theme context from Agent 1.
        Pain-point context from Agent 2.

    Returns:
        A structured and validated Product Requirements Document.
    """

    try:
        return prd_generation_agent.generate_prd(request)

    except prd_generation_agent.PRDGenerationError:
        logger.exception(
            "PRD generation failed."
        )

        raise HTTPException(
            status_code=503,
            detail="PRD generation is temporarily unavailable.",
        ) from None

    except Exception:
        logger.exception(
            "Unexpected error during PRD generation."
        )

        raise HTTPException(
            status_code=500,
            detail="An unexpected error occurred during PRD generation.",
        ) from None

# =========================================================
# AGENT 6: USER STORY AND ACCEPTANCE CRITERIA GENERATION
# =========================================================

@app.post(
    "/user-stories/generate",
    response_model=UserStoryGenerationResult,
)
def generate_user_stories(
    request: UserStoryGenerationRequest,
) -> UserStoryGenerationResult:

    try:
        return user_story_agent.generate_user_stories(request)

    except user_story_agent.UserStoryGenerationError:
        logger.exception("User story generation failed.")

        raise HTTPException(
            status_code=503,
            detail="User story generation is temporarily unavailable.",
        ) from None

    except Exception:
        logger.exception(
            "Unexpected error during user story generation."
        )

        raise HTTPException(
            status_code=500,
            detail="An unexpected error occurred during user story generation.",
        ) from None

# =========================================================
# AGENT 7: FEATURE PRIORITIZATION
# =========================================================

@app.post(
    "/features/prioritize",
    response_model=FeaturePrioritizationResult,
)
def prioritize_product_features(
    request: FeaturePrioritizationRequest,
) -> FeaturePrioritizationResult:

    try:
        return feature_prioritization_agent.prioritize_features(
            request
        )

    except feature_prioritization_agent.FeaturePrioritizationError:
        logger.exception("Feature prioritization failed.")

        raise HTTPException(
            status_code=503,
            detail="Feature prioritization is temporarily unavailable.",
        ) from None

    except Exception:
        logger.exception(
            "Unexpected error during feature prioritization."
        )

        raise HTTPException(
            status_code=500,
            detail="An unexpected error occurred during feature prioritization.",
        ) from None

# =========================================================
# MILESTONE 4: ROADMAP AND STRATEGY GENERATION
# =========================================================

@app.post("/roadmap/recommendations")
def recommend_roadmap(
    request: StrategyGenerationRequest,
) -> dict:
    """
    Generate AI-powered roadmap and milestone recommendations.
    """

    try:
        result = generate_roadmap_recommendations(
            request.context
        )

        return {
            "success": True,
            "data": result,
            "message": "Roadmap recommendations generated successfully.",
        }

    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from None

    except Exception:
        logger.exception(
            "Roadmap recommendation generation failed."
        )

        raise HTTPException(
            status_code=503,
            detail="Roadmap recommendation service is temporarily unavailable.",
        ) from None


@app.post("/strategy/executive-summary")
def create_executive_summary(
    request: StrategyGenerationRequest,
) -> dict:
    """
    Generate an AI-powered executive summary and product strategy report.
    """

    try:
        result = generate_executive_summary(
            request.context
        )

        return {
            "success": True,
            "data": result,
            "message": "Executive summary generated successfully.",
        }

    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from None

    except Exception:
        logger.exception(
            "Executive summary generation failed."
        )

        raise HTTPException(
            status_code=503,
            detail="Executive summary service is temporarily unavailable.",
        ) from None

# =========================================================
# UNIFIED PRODUCT ASSISTANT CHATBOT
# =========================================================

@app.post(
    "/chat",
    response_model=ChatResponse,
)
def unified_product_assistant(
    request: ChatRequest,
) -> ChatResponse:

    try:
        return process_chat(request)

    except ChatOrchestrationError:
        logger.exception(
            "Unified Product Assistant request failed."
        )

        raise HTTPException(
            status_code=503,
            detail="The Product Assistant is temporarily unavailable.",
        ) from None

    except Exception:
        logger.exception(
            "Unexpected unified chatbot error."
        )

        raise HTTPException(
            status_code=500,
            detail="An unexpected chatbot error occurred.",
        ) from None

# =========================================================
# COMPLETE FOUR-AGENT PIPELINE
# =========================================================

@app.post("/analysis/run-all")
def run_complete_analysis(
    request: AnalysisRunRequest | None = None,
) -> dict:
    """
    Execute the four-agent sequential analysis pipeline.

    Production:
        The main backend supplies feedback records.
        Records are processed in bounded batches.

    Streaming backend:
        Sends one MongoDB batch per request.

    Development:
        An empty request body uses local JSON datasets.
    """

    try:
        # Local development fallback.
        if request is None:

            logger.info(
                "Starting four-agent analysis using local JSON datasets."
            )

            result = run_all_analyses()

        else:

            records = request.feedback_records
            batch_size = request.batch_size

            logger.info(
                "Starting AI analysis: %d records, batch size %d.",
                len(records),
                batch_size,
            )

            # Preserve compatibility with requests containing up to
            # 10,000 records. The backend streaming service sends
            # only one bounded batch in each request.
            result = run_batched_analyses(
                records=records,
                single_batch_runner=lambda batch: run_all_analyses(
                    records=batch
                ),
                batch_size=batch_size,
            )

        logger.info(
            "Analysis finished: status=%s, records=%s, batches=%s.",
            result.get("status"),
            result.get("total_feedback_analyzed"),
            (result.get("batch_summary") or {}).get(
                "total_batches",
                1,
            ),
        )

        return result

    except (OrchestrationError, BatchAnalysisError) as exc:

        logger.exception(
            "Analysis orchestration could not start."
        )

        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from None

    except Exception:

        logger.exception(
            "Unexpected error during multi-agent analysis."
        )

        raise HTTPException(
            status_code=500,
            detail=(
                "An unexpected error occurred during "
                "multi-agent analysis."
            ),
        ) from None


# =========================================================
# DETERMINISTIC BATCH AGGREGATION
# =========================================================

@app.post("/analysis/aggregate-batches")
def aggregate_streamed_batches(
    request: BatchAggregationRequest,
) -> dict:
    """
    Merge already-completed batch results.

    This endpoint does not execute Gemini or any AI agent.
    It performs deterministic Python aggregation only.

    Used by the main backend after all MongoDB batches
    have been independently processed and persisted.
    """

    try:

        result = aggregate_batch_responses(
            request.batch_responses,
            total_feedback_analyzed=request.total_feedback_analyzed,
            source_counts=request.source_counts,
            batch_size=request.batch_size,
        )

        # Batch documents are already persisted by the main backend.
        # Avoid returning a second copy of all individual batch results.
        result.pop("batch_results", None)

        return result

    except BatchAnalysisError as exc:

        logger.warning(
            "Invalid batch aggregation request: %s",
            exc,
        )

        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from None

    except Exception:

        logger.exception(
            "Could not aggregate streamed analysis batches."
        )

        raise HTTPException(
            status_code=500,
            detail="Could not merge the analysis batches.",
        ) from None

# =========================================================
# COMPLETE PRODUCT ANALYSIS WORKFLOW
# =========================================================

@app.post(
    "/analysis/complete",
    response_model=CompleteAnalysisResult,
)
def complete_product_analysis(
    request: CompleteAnalysisRequest,
) -> CompleteAnalysisResult:
    """
    Execute the complete AI Product Manager Copilot workflow.

    Workflow:
    1. Feedback analysis through four CrewAI agents.
    2. Feature candidate generation.
    3. Feature prioritization.
    4. Roadmap recommendation generation.
    5. Executive summary generation.

    Supports large feedback datasets through batch processing.
    """

    token = set_run_id(request.run_id) if request.run_id else None
    try:
        if request.run_id:
            publish("analysis_started", product=request.product_name)
        logger.info("Starting complete product analysis for: %s", request.product_name)
        result = orchestrate_complete_analysis(request)
        publish("analysis_completed", status=result.status, token_usage=result.token_usage)
        logger.info("Complete product analysis finished with status: %s", result.status)
        return result
    except Exception as exc:
        publish("analysis_failed", reason=str(exc)[:500])
        logger.exception("Unexpected error during complete product analysis.")
        raise HTTPException(status_code=500, detail="An unexpected error occurred during complete product analysis.") from None
    finally:
        if token is not None:
            reset_run_id(token)


@app.get("/analysis/events/{run_id}")
async def stream_model_activity(run_id: str):
    """Internal SSE stream. The authenticated backend proxies this endpoint."""
    q, history, done = subscribe(run_id)
    async def generate():
        try:
            for item in history:
                yield sse(item)
            if done:
                yield sse({"event": "stream_end", "run_id": run_id})
                return
            while True:
                try:
                    item = await asyncio.to_thread(q.get, True, 15)
                    yield sse(item)
                    if item.get("event") in {"analysis_completed", "analysis_failed"}:
                        yield sse({"event": "stream_end", "run_id": run_id})
                        break
                except queue.Empty:
                    yield ": keep-alive\n\n"
        finally:
            unsubscribe(run_id, q)
    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )

