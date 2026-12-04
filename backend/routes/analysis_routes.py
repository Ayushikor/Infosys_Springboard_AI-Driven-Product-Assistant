"""AI analysis execution and retrieval routes."""

from datetime import datetime, timezone
import logging
import time
from uuid import uuid4

from fastapi import APIRouter, Request, Body, Query
from fastapi.responses import JSONResponse, StreamingResponse
import httpx
import asyncio

from db import get_db
from helpers import ok, fail
from config import Config

from services.analysis_service import (
    AnalysisServiceError,
    run_and_save_analysis,
    run_and_save_complete_analysis,
    list_analysis_runs,
    get_latest_analysis_run,
    get_analysis_run,
)


logger = logging.getLogger(__name__)


router = APIRouter(
    prefix="/api/analysis",
    tags=["AI Analysis"],
)


# ---------------------------------------------------------
# AUTHENTICATION AND ERROR HANDLING
# ---------------------------------------------------------


def _user_id(request: Request):
    """Return the authenticated user's ID from the session."""
    return request.session.get("user_id")


def _error_response(
    message: str,
    status: int = 400,
):
    """Return an error using the existing frontend response format."""

    body, status_code = fail(
        message,
        status=status,
    )

    return JSONResponse(
        content=body,
        status_code=status_code,
    )


# ---------------------------------------------------------
# NOTIFICATION HELPER
# ---------------------------------------------------------


def _create_analysis_notification(
    user_id: str,
    result: dict,
    workspace_id: str | None = None,
):
    """
    Create a notification after analysis completes.

    Notification failures must never interrupt or invalidate
    a successfully completed analysis.
    """

    try:
        db = get_db()

        status = result.get("status", "completed")

        if status == "completed":
            title = "Analysis Completed"
            message = "Your AI feedback analysis has completed successfully."
            notification_type = "success"

        else:
            title = "Analysis Completed with Partial Results"
            message = (
                "Your AI feedback analysis has completed, "
                "but some agents or results may be incomplete."
            )
            notification_type = "warning"

        run_id = (
            result.get("run_id")
            or result.get("runId")
            or result.get("id")
            or result.get("analysisId")
        )

        notification = {
            "id": str(uuid4()),
            "userId": user_id,
            "title": title,
            "message": message,
            "type": notification_type,
            "read": False,
            "isRead": False,
            "createdAt": datetime.now(timezone.utc).isoformat(),
            "link": "/analysis",
            "metadata": {
                "event": "analysis_completed",
                "status": status,
                "runId": run_id,
                "workspaceId": workspace_id,
            },
        }

        db["notifications"].insert_one(notification)

    except Exception as exc:
        # Notification failure must not break the main analysis.
        print(
            "[Notification] Failed to create analysis notification:",
            str(exc),
        )


# ---------------------------------------------------------
# WORKSPACE VALIDATION
# ---------------------------------------------------------


def _resolve_workspace(
    user_id: str,
    requested_workspace_id: str | None = None,
):
    """
    Validate requested workspace ownership.

    If no workspace is supplied, use the user's active workspace
    when it exists and belongs to that user.
    """

    db = get_db()

    if requested_workspace_id:
        workspace = db["workspaces"].find_one({
            "id": requested_workspace_id,
            "userId": user_id,
        })

        if not workspace:
            return None, "Workspace not found."

        return requested_workspace_id, None

    state = db["user_state"].find_one({
        "userId": user_id,
    }) or {}

    active_id = state.get("activeWorkspaceId")

    if not active_id:
        return None, None

    workspace = db["workspaces"].find_one({
        "id": active_id,
        "userId": user_id,
    })

    if not workspace:
        return None, None

    return active_id, None


def _validate_workspace_filter(
    user_id: str,
    workspace_id: str | None,
):
    """Validate an optional workspace filter for GET requests."""

    if not workspace_id:
        return None

    workspace = get_db()["workspaces"].find_one({
        "id": workspace_id,
        "userId": user_id,
    })

    if not workspace:
        return None

    return workspace_id


# ---------------------------------------------------------
# RUN COMPLETE FOUR-AGENT ANALYSIS
# ---------------------------------------------------------


@router.post("/run")
def run_analysis(
    request: Request,
    body: dict | None = Body(default=None),
):
    """
    Execute AI analysis.

    A request may select one imported dataset by importId or one
    historical dataset by datasetName.

    Omitting both preserves the existing workspace-based
    analysis behaviour.
    """

    uid = _user_id(request)

    if not uid:
        return _error_response(
            "Not authenticated.",
            401,
        )

    body = body or {}

    # -----------------------------------------------------
    # 1. VALIDATE SELECTED DATASET AND OWNERSHIP
    # -----------------------------------------------------

    import_id = body.get("importId")
    dataset_name = body.get("datasetName")

    if import_id is not None and dataset_name is not None:
        return _error_response(
            "Select either an uploaded or historical dataset, not both.",
            400,
        )

    # Validate uploaded dataset
    if import_id is not None:

        if not isinstance(import_id, str) or not import_id.strip():
            return _error_response(
                "Invalid import ID.",
                400,
            )

        import_id = import_id.strip()

        owned_dataset = get_db()["feedback"].find_one(
            {
                "userId": uid,
                "import_id": import_id,
            },
            {
                "_id": 1,
            },
        )

        if not owned_dataset:
            return _error_response(
                "Uploaded dataset not found or does not belong to you.",
                404,
            )

    # Validate historical dataset
    if dataset_name is not None:

        if not isinstance(dataset_name, str) or not dataset_name.strip():
            return _error_response(
                "Invalid historical dataset name.",
                400,
            )

        dataset_name = dataset_name.strip()

        owned_dataset = get_db()["feedback"].find_one(
            {
                "userId": uid,
                "dataset": dataset_name,
                "$or": [
                    {
                        "import_id": {
                            "$exists": False,
                        }
                    },
                    {
                        "import_id": None,
                    },
                    {
                        "import_id": "",
                    },
                ],
            },
            {
                "_id": 1,
            },
        )

        if not owned_dataset:
            return _error_response(
                "Historical dataset not found or does not belong to you.",
                404,
            )

    # -----------------------------------------------------
    # 2. RESOLVE THE WORKSPACE
    # -----------------------------------------------------

    workspace_id, workspace_error = _resolve_workspace(
        uid,
        body.get("workspaceId"),
    )

    if workspace_error:
        return _error_response(
            workspace_error,
            404,
        )

    # -----------------------------------------------------
    # 3. EXECUTE ANALYSIS
    # -----------------------------------------------------

    try:

        result = run_and_save_analysis(
            user_id=uid,
            workspace_id=workspace_id,
            import_id=import_id,
            dataset_name=dataset_name,
        )

        # -------------------------------------------------
        # 4. CREATE NOTIFICATION
        # -------------------------------------------------

        _create_analysis_notification(
            user_id=uid,
            result=result,
            workspace_id=workspace_id,
        )

        message = (
            "Analysis completed successfully."
            if result.get("status") == "completed"
            else "Analysis saved with partial results."
        )

        return ok(
            result,
            message,
        )

    except AnalysisServiceError as exc:

        return _error_response(
            str(exc),
            exc.status_code,
        )

# ---------------------------------------------------------
# RUN COMPLETE PRODUCT ANALYSIS
# ---------------------------------------------------------


@router.post("/complete")
def run_complete_product_analysis(
    request: Request,
    body: dict | None = Body(default=None),
):
    """
    Execute the complete AI product management workflow.

    Includes feedback analysis, feature candidate generation,
    feature prioritization, roadmap recommendations,
    and executive summary generation.
    """

    uid = _user_id(request)

    if not uid:
        return _error_response(
            "Not authenticated.",
            401,
        )

    body = body or {}

    # -----------------------------------------------------
    # 1. VALIDATE DATASET SELECTION
    # -----------------------------------------------------

    import_id = body.get("importId")
    dataset_name = body.get("datasetName")

    if import_id is not None and dataset_name is not None:
        return _error_response(
            "Select either an uploaded or historical dataset, not both.",
            400,
        )

    if import_id is not None:

        if not isinstance(import_id, str) or not import_id.strip():
            return _error_response(
                "Invalid import ID.",
                400,
            )

        import_id = import_id.strip()

        owned_dataset = get_db()["feedback"].find_one(
            {
                "userId": uid,
                "import_id": import_id,
            },
            {"_id": 1},
        )

        if not owned_dataset:
            return _error_response(
                "Uploaded dataset not found or does not belong to you.",
                404,
            )

    if dataset_name is not None:

        if not isinstance(dataset_name, str) or not dataset_name.strip():
            return _error_response(
                "Invalid historical dataset name.",
                400,
            )

        dataset_name = dataset_name.strip()

        owned_dataset = get_db()["feedback"].find_one(
            {
                "userId": uid,
                "dataset": dataset_name,
                "$or": [
                    {"import_id": {"$exists": False}},
                    {"import_id": None},
                    {"import_id": ""},
                ],
            },
            {"_id": 1},
        )

        if not owned_dataset:
            return _error_response(
                "Historical dataset not found or does not belong to you.",
                404,
            )

    # -----------------------------------------------------
    # 2. VALIDATE PRODUCT NAME
    # -----------------------------------------------------

    product_name = body.get("productName") or body.get("product_name")

    if not isinstance(product_name, str) or not product_name.strip():
        return _error_response(
            "Product name is required.",
            422,
        )

    product_name = product_name.strip()

    # -----------------------------------------------------
    # 3. RESOLVE WORKSPACE
    # -----------------------------------------------------

    workspace_id, workspace_error = _resolve_workspace(
        uid,
        body.get("workspaceId"),
    )

    if workspace_error:
        return _error_response(
            workspace_error,
            404,
        )

    # -----------------------------------------------------
    # 4. EXECUTE COMPLETE AI WORKFLOW
    # -----------------------------------------------------

    try:

        result = run_and_save_complete_analysis(
            user_id=uid,
            product_name=product_name,
            workspace_id=workspace_id,
            import_id=import_id,
            dataset_name=dataset_name,
            product_context=body.get("productContext"),
            business_goals=body.get("businessGoals") or [],
            available_resources=body.get("availableResources"),
            prioritization_strategy=body.get(
                "prioritizationStrategy",
                "balanced",
            ),
            batch_size=body.get("batchSize", 500),
        )

        # -------------------------------------------------
        # 5. CREATE NOTIFICATION
        # -------------------------------------------------

        _create_analysis_notification(
            user_id=uid,
            result=result,
            workspace_id=workspace_id,
        )

        message = (
            "Complete product analysis finished successfully."
            if result.get("status") == "completed"
            else "Complete product analysis finished with partial results."
        )

        return ok(
            result,
            message,
        )

    except AnalysisServiceError as exc:

        return _error_response(
            str(exc),
            exc.status_code,
        )


# ---------------------------------------------------------
# LIVE MODEL ACTIVITY (SESSION AUTHENTICATED PROXY)
# ---------------------------------------------------------

@router.get("/events/{run_id}")
async def stream_analysis_events(run_id: str, request: Request):
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", 401)
    # Verify ownership before exposing any model activity for this run.
    url = f"{Config.AI_SERVICE_URL.rstrip('/')}/analysis/events/{run_id}"
    async def relay():
        try:
            # The UI opens SSE just before POST /complete. Wait briefly for
            # the POST handler to persist the run, then enforce ownership.
            owned = None
            for _ in range(100):
                if await request.is_disconnected():
                    return
                owned = get_db()["analysis_runs"].find_one({"run_id": run_id, "userId": uid}, {"_id": 1})
                if owned:
                    break
                await asyncio.sleep(0.2)
            if not owned:
                yield 'data: {"event":"stream_error","message":"Analysis run was not created or does not belong to this account."}\n\n'
                return
            async with httpx.AsyncClient(timeout=None) as client:
                async with client.stream("GET", url, headers={"Accept": "text/event-stream"}) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_text():
                        if await request.is_disconnected():
                            break
                        yield chunk
        except Exception:
            logger.exception("Could not relay live model activity for %s", run_id)
            yield 'data: {"event":"stream_error","message":"Live model activity stream disconnected."}\n\n'
    return StreamingResponse(relay(), media_type="text/event-stream", headers={"Cache-Control":"no-cache", "X-Accel-Buffering":"no"})


# ---------------------------------------------------------
# LIST ANALYSIS HISTORY
# ---------------------------------------------------------


@router.get("/runs")
def get_analysis_history(
    request: Request,
    workspaceId: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
):
    """Retrieve analysis history belonging to the current user."""

    uid = _user_id(request)

    if not uid:
        return _error_response(
            "Not authenticated.",
            401,
        )

    workspace_id = _validate_workspace_filter(
        uid,
        workspaceId,
    )

    if workspaceId and not workspace_id:
        return _error_response(
            "Workspace not found.",
            404,
        )

    items = list_analysis_runs(
        user_id=uid,
        workspace_id=workspace_id,
        limit=limit,
    )

    return ok({
        "items": items,
        "count": len(items),
    })


# ---------------------------------------------------------
# RETRIEVE LATEST ANALYSIS
# ---------------------------------------------------------


@router.get("/runs/latest")
def get_latest_analysis(
    request: Request,
    workspaceId: str | None = Query(default=None),
):
    """Retrieve the latest analysis run for the current user."""

    uid = _user_id(request)

    if not uid:
        return _error_response(
            "Not authenticated.",
            401,
        )

    started_at = time.perf_counter()

    workspace_id = _validate_workspace_filter(
        uid,
        workspaceId,
    )

    if workspaceId and not workspace_id:
        return _error_response(
            "Workspace not found.",
            404,
        )

    result = get_latest_analysis_run(
        user_id=uid,
        workspace_id=workspace_id,
    )

    elapsed_ms = (time.perf_counter() - started_at) * 1000
    logger.info(
        "GET /api/analysis/runs/latest completed in %.2f ms "
        "(workspace_filter=%s, found=%s)",
        elapsed_ms,
        bool(workspace_id),
        bool(result),
    )

    if not result:
        return _error_response(
            "No analysis runs were found.",
            404,
        )

    return ok(result)


# ---------------------------------------------------------
# RETRIEVE SPECIFIC ANALYSIS RUN
# ---------------------------------------------------------


@router.get("/runs/{run_id}")
def get_analysis_details(
    run_id: str,
    request: Request,
):
    """Retrieve a specific run belonging to the current user."""

    uid = _user_id(request)

    if not uid:
        return _error_response(
            "Not authenticated.",
            401,
        )

    result = get_analysis_run(
        user_id=uid,
        run_id=run_id,
    )

    if not result:
        return _error_response(
            "Analysis run not found.",
            404,
        )

    return ok(result)