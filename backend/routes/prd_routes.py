"""PRD CRUD routes using FastAPI."""

from fastapi import APIRouter, Request, Body
from datetime import datetime, timedelta, timezone
import httpx

from config import AI_SERVICE_URL, AI_SERVICE_TIMEOUT_SECONDS
from fastapi.responses import JSONResponse

from db import get_db
from helpers import (
    ok,
    fail,
    generate_id,
    now_iso,
    mongo_doc_to_dict,
    mongo_docs_to_list,
)

router = APIRouter(
    prefix="/api/prds",
    tags=["PRDs"],
)


# ---------------------------------------------------------
# ERROR HANDLING
# ---------------------------------------------------------


def _error_response(message, status_code=400):
    """Convert the existing fail() result to a FastAPI response."""

    body, status = fail(
        message,
        status=status_code,
    )

    return JSONResponse(
        content=body,
        status_code=status,
    )


# ---------------------------------------------------------
# AUTHENTICATION
# ---------------------------------------------------------


def _user_id(request: Request):
    """Get the logged-in user ID from the session."""
    return request.session.get("user_id")


# ---------------------------------------------------------
# ACTIVITY LOGGING
# ---------------------------------------------------------


def _log_activity(user_id, text):
    """Record an activity for the user."""

    get_db()["activity"].insert_one(
        {
            "id": generate_id("act-"),
            "userId": user_id,
            "text": text,
            "at": now_iso(),
        }
    )


# ---------------------------------------------------------
# NOTIFICATION HELPER
# ---------------------------------------------------------


def _create_prd_notification(
    user_id,
    title,
    event,
    message,
    prd_id=None,
):
    """
    Create a PRD notification.

    Notification failures must not affect the main PRD operation.
    """

    try:
        notification = {
            "id": generate_id("notif-"),
            "userId": user_id,
            "title": title,
            "message": message,
            "type": "success",
            "read": False,
            "isRead": False,
            "createdAt": now_iso(),
            "link": "/prds",
            "metadata": {
                "event": event,
                "prdId": prd_id,
            },
        }

        get_db()["notifications"].insert_one(notification)

    except Exception as exc:
        print(
            "[Notification] Failed to create PRD notification:",
            str(exc),
        )


# ---------------------------------------------------------
# GET ALL PRDS
# ---------------------------------------------------------


@router.get("")
def get_all(request: Request):
    """Return all PRDs belonging to the logged-in user."""

    uid = _user_id(request)

    if not uid:
        return _error_response(
            "Not authenticated.",
            401,
        )

    items = mongo_docs_to_list(
        get_db()["prds"].find({
            "userId": uid,
        })
    )

    return ok(items)


# ---------------------------------------------------------
# CREATE PRD
# ---------------------------------------------------------


@router.post("")
def create(
    request: Request,
    body: dict | None = Body(default=None),
):
    """Create a new PRD."""

    uid = _user_id(request)

    if not uid:
        return _error_response(
            "Not authenticated.",
            401,
        )

    body = body or {}

    title = (body.get("title") or "").strip()

    if not title:
        return _error_response(
            "PRD title is required.",
        )

    current_time = now_iso()

    prd = {
        "id": generate_id("prd-"),
        "userId": uid,
        "title": title,
        "featureId": body.get("featureId", ""),
        "version": body.get("version", "0.1"),
        "status": body.get("status", "Draft"),
        "createdAt": current_time,
        "updatedAt": current_time,
        "content": body.get("content"),
    }

    get_db()["prds"].insert_one(prd)

    # Log activity
    _log_activity(
        uid,
        f'PRD "{prd["title"]}" created',
    )

    # Create notification
    _create_prd_notification(
        user_id=uid,
        title="PRD Created Successfully",
        event="prd_created",
        message=f'Your PRD "{prd["title"]}" has been created successfully.',
        prd_id=prd["id"],
    )

    return ok(
        mongo_doc_to_dict(prd),
        "PRD created",
    )


# ---------------------------------------------------------
# AI ROADMAP GENERATION
# ---------------------------------------------------------

def _generate_roadmap_from_approved_prd(prd, uid, db):
    """Generate and persist roadmap milestones for an approved PRD.

    This function is idempotent: it will not create duplicate milestones
    for a PRD that already has successfully generated roadmap records.
    """
    prd_id = prd["id"]
    existing = list(db["roadmap"].find({
        "userId": uid,
        "$or": [
            {"prdId": prd_id},
            {"prd_id": prd_id},
            {"prd_id_ref": prd_id},
        ],
    }))
    generation_state = (prd.get("roadmapGeneration") or {}).get("status")
    if existing and generation_state == "completed":
        return {
            "status": "completed",
            "created": 0,
            "items": mongo_docs_to_list(existing),
            "message": "Roadmap milestones already exist for this PRD.",
        }
    # Remove any partial records left by a previous failed generation before retrying.
    if existing and generation_state != "completed":
        db["roadmap"].delete_many({
            "userId": uid,
            "$and": [
                {"$or": [{"prdId": prd_id}, {"prd_id": prd_id}, {"prd_id_ref": prd_id}]},
                {"$or": [{"generatedByAI": True}, {"generated_by_ai": True}, {"generationSource": "approved_prd"}, {"generation_source": "approved_prd"}]},
            ],
        })

    db["prds"].update_one(
        {"id": prd_id, "userId": uid},
        {"$set": {"roadmapGeneration": {"status": "generating", "startedAt": now_iso()}}},
    )

    feature = None
    feature_id = prd.get("featureId") or ""
    if feature_id:
        feature = db["features"].find_one({"id": feature_id, "userId": uid})

    context = {
        "source": "approved_prd",
        "prd": {
            "id": prd_id,
            "title": prd.get("title", ""),
            "version": prd.get("version", "1.0"),
            "content": prd.get("content") or {},
        },
        "product_context": {
            "goal": "Turn this approved PRD into a practical implementation roadmap.",
            "feature_ids": [feature_id] if feature_id else [],
        },
        "features": ([{
            "feature_id": feature.get("id"),
            "name": feature.get("name", ""),
            "description": feature.get("description", ""),
            "theme": feature.get("theme", ""),
            "reach": feature.get("reach", 0),
            "impact": feature.get("impact", 1),
            "confidence": feature.get("confidence", 0),
            "effort": feature.get("effort", 1),
            "status": feature.get("status", "Backlog"),
        }] if feature else []),
        "prioritization": [],
        "feedback": [],
        "available_resources": "Not specified. Make conservative assumptions and list them.",
    }

    try:
        response = httpx.post(
            f"{AI_SERVICE_URL.rstrip('/')}/roadmap/recommendations",
            json={"context": context},
            timeout=AI_SERVICE_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
        result = payload.get("data") or payload
        milestones = result.get("milestones") or []
        if not milestones:
            raise ValueError("The AI returned no roadmap milestones.")

        # PRD-based roadmaps must be implementation-ready, not milestone-only.
        for milestone_index, milestone in enumerate(milestones, start=1):
            tasks = milestone.get("tasks") or []
            if not tasks:
                raise ValueError(
                    f"Milestone {milestone_index} has no implementation tasks. "
                    "The AI must return detailed tasks for approved PRDs."
                )
            for task_index, task in enumerate(tasks, start=1):
                task.setdefault("task_id", f"milestone-{milestone_index}-task-{task_index}")
                task.setdefault("title", f"Implementation task {task_index}")
                task.setdefault("description", "")
                task.setdefault("subtasks", [])
                task.setdefault("deliverables", [])
                task.setdefault("acceptance_criteria", [])
                task.setdefault("dependencies", [])
                task.setdefault("owner_role", None)
                task.setdefault("estimated_days", None)
                if not task.get("subtasks"):
                    task["subtasks"] = [task.get("description") or task["title"]]
                if not task.get("deliverables"):
                    task["deliverables"] = [task["title"]]
                if not task.get("acceptance_criteria"):
                    task["acceptance_criteria"] = [
                        f"{task['title']} is implemented and verified against the PRD requirements."
                    ]

        base_date = datetime.now(timezone.utc).date()
        created_items = []
        for index, milestone in enumerate(milestones, start=1):
            start_week = max(1, int(milestone.get("start_week", index)))
            end_week = max(start_week, int(milestone.get("end_week", start_week)))
            start_date = base_date + timedelta(days=(start_week - 1) * 7)
            target_date = base_date + timedelta(days=end_week * 7 - 1)
            milestone_feature_ids = milestone.get("feature_ids") or []
            item = {
                "id": generate_id("rm-"),
                "userId": uid,
                "prdId": prd_id,
                "featureId": (milestone_feature_ids[0] if milestone_feature_ids else feature_id),
                "name": milestone.get("name") or f"Milestone {index}",
                "objective": milestone.get("objective", ""),
                "startDate": start_date.isoformat(),
                "targetDate": target_date.isoformat(),
                "priority": "High" if index == 1 else "Medium",
                "status": "Planned",
                "owner": "Unassigned",
                "theme": prd.get("title", "PRD Roadmap"),
                "milestoneId": milestone.get("milestone_id", f"milestone-{index}"),
                "featureIds": milestone_feature_ids,
                "rationale": milestone.get("rationale", ""),
                "dependencies": milestone.get("dependencies") or [],
                "successMetrics": milestone.get("success_metrics") or [],
                "risks": milestone.get("risks") or [],
                "deliverables": milestone.get("deliverables") or [],
                "acceptanceCriteria": milestone.get("acceptance_criteria") or [],
                "tasks": milestone.get("tasks") or [],
                "prdTitle": prd.get("title", ""),
                "prdVersion": prd.get("version", "1.0"),
                "generatedByAI": True,
                "generationSource": "approved_prd",
                "generation_source": "approved_prd",
                "createdAt": now_iso(),
            }
            db["roadmap"].insert_one(item)
            created_items.append(item)

        generation = {
            "status": "completed",
            "completedAt": now_iso(),
            "created": len(created_items),
            "roadmapTitle": result.get("roadmap_title", prd.get("title", "Roadmap")),
            "summary": result.get("recommendation_summary", ""),
            "overallObjective": result.get("overall_objective", ""),
            "planningHorizon": result.get("planning_horizon", ""),
            "assumptions": result.get("assumptions") or [],
            "risks": result.get("overall_risks") or [],
        }
        db["prds"].update_one(
            {"id": prd_id, "userId": uid},
            {"$set": {"roadmapGeneration": generation}},
        )
        _log_activity(uid, f'AI generated {len(created_items)} roadmap milestones from PRD "{prd.get("title", "")}"')
        _create_prd_notification(
            user_id=uid,
            title="Roadmap Generated",
            event="prd_roadmap_generated",
            message=f'{len(created_items)} roadmap milestones generated from "{prd.get("title", "PRD")}".',
            prd_id=prd_id,
        )
        return {"status": "completed", "created": len(created_items), "items": mongo_docs_to_list(created_items), "generation": generation}
    except Exception as exc:
        # Roll back partial generated milestones so a retry is clean.
        db["roadmap"].delete_many({
            "userId": uid,
            "$and": [
                {"$or": [{"prdId": prd_id}, {"prd_id": prd_id}, {"prd_id_ref": prd_id}]},
                {"$or": [{"generatedByAI": True}, {"generated_by_ai": True}, {"generationSource": "approved_prd"}, {"generation_source": "approved_prd"}]},
            ],
        })
        generation = {"status": "failed", "failedAt": now_iso(), "error": str(exc)[:500]}
        db["prds"].update_one(
            {"id": prd_id, "userId": uid},
            {"$set": {"roadmapGeneration": generation}},
        )
        _create_prd_notification(
            user_id=uid,
            title="Roadmap Generation Failed",
            event="prd_roadmap_generation_failed",
            message=f'PRD "{prd.get("title", "PRD")}" was approved, but roadmap generation failed. You can retry from the PRD.',
            prd_id=prd_id,
        )
        return {"status": "failed", "created": 0, "message": "PRD approved, but AI roadmap generation failed. Retry from the PRD page.", "error": str(exc)[:500]}


# ---------------------------------------------------------
# UPDATE PRD
# ---------------------------------------------------------


@router.put("/{prd_id}")
def update(
    prd_id: str,
    request: Request,
    body: dict | None = Body(default=None),
):
    """Update an existing PRD."""

    uid = _user_id(request)

    if not uid:
        return _error_response(
            "Not authenticated.",
            401,
        )

    db = get_db()

    existing = db["prds"].find_one(
        {
            "id": prd_id,
            "userId": uid,
        }
    )

    if not existing:
        return _error_response(
            "PRD not found.",
            404,
        )

    body = body or {}

    updates = {}

    for field in (
        "title",
        "featureId",
        "version",
        "status",
        "content",
    ):
        if field in body:
            updates[field] = body[field]

    # Validate title if supplied
    if "title" in updates:

        if (
            not isinstance(updates["title"], str)
            or not updates["title"].strip()
        ):
            return _error_response(
                "PRD title is required.",
            )

        updates["title"] = updates["title"].strip()

    updates["updatedAt"] = now_iso()

    db["prds"].update_one(
        {
            "id": prd_id,
            "userId": uid,
        },
        {
            "$set": updates,
        },
    )

    updated = db["prds"].find_one(
        {
            "id": prd_id,
            "userId": uid,
        }
    )

    # Log activity
    _log_activity(
        uid,
        f'PRD "{updated["title"]}" updated',
    )

    # Create notification
    _create_prd_notification(
        user_id=uid,
        title="PRD Updated Successfully",
        event="prd_updated",
        message=f'Your PRD "{updated["title"]}" has been saved successfully.',
        prd_id=prd_id,
    )

    response_data = mongo_doc_to_dict(updated)

    # Approval is the workflow transition that triggers roadmap generation.
    # Keep the PRD approved even if the AI service is temporarily unavailable.
    became_approved = (
        updates.get("status") == "Approved"
        and existing.get("status") != "Approved"
    )
    if became_approved:
        roadmap_result = _generate_roadmap_from_approved_prd(updated, uid, db)
        response_data["roadmapGenerationResult"] = roadmap_result
        refreshed_prd = db["prds"].find_one({"id": prd_id, "userId": uid})
        response_data["roadmapGeneration"] = (refreshed_prd or {}).get("roadmapGeneration")

    return ok(response_data, "PRD saved")


@router.post("/{prd_id}/generate-roadmap")
def generate_roadmap_for_prd(prd_id: str, request: Request, force: bool = False):
    """Retry roadmap generation for an approved PRD."""
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", 401)

    db = get_db()
    prd = db["prds"].find_one({"id": prd_id, "userId": uid})
    if not prd:
        return _error_response("PRD not found.", 404)
    if prd.get("status") != "Approved":
        return _error_response("Only approved PRDs can generate roadmaps.")

    if force:
        # Explicit regeneration replaces the old PRD roadmap records.
        db["roadmap"].delete_many({
            "userId": uid,
            "$and": [
                {"$or": [{"prdId": prd_id}, {"prd_id": prd_id}, {"prd_id_ref": prd_id}]},
                {"$or": [{"generatedByAI": True}, {"generated_by_ai": True}, {"generationSource": "approved_prd"}, {"generation_source": "approved_prd"}]},
            ],
        })
        db["prds"].update_one(
            {"id": prd_id, "userId": uid},
            {"$set": {"roadmapGeneration": {"status": "pending", "forceRegeneratedAt": now_iso()}}},
        )
        prd["roadmapGeneration"] = {"status": "pending"}

    result = _generate_roadmap_from_approved_prd(prd, uid, db)
    if result.get("status") == "failed":
        return _error_response(result.get("message", "Roadmap generation failed."), 503)
    return ok(result, "Roadmap generated")


# ---------------------------------------------------------
# DELETE PRD
# ---------------------------------------------------------


@router.delete("/{prd_id}")
def remove(
    prd_id: str,
    request: Request,
):
    """Delete a PRD belonging to the logged-in user."""

    uid = _user_id(request)

    if not uid:
        return _error_response(
            "Not authenticated.",
            401,
        )

    db = get_db()

    target = db["prds"].find_one(
        {
            "id": prd_id,
            "userId": uid,
        }
    )

    if not target:
        return _error_response(
            "PRD not found.",
            404,
        )

    db["prds"].delete_one(
        {
            "id": prd_id,
            "userId": uid,
        }
    )

    # Log activity
    _log_activity(
        uid,
        f'PRD "{target["title"]}" deleted',
    )

    return ok(
        {
            "id": prd_id,
        },
        "PRD deleted",
    )