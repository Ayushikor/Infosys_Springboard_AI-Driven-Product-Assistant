"""Workspace-scoped roadmap CRUD routes using FastAPI."""

from fastapi import APIRouter, Request, Body
from fastapi.responses import JSONResponse

from db import get_db
from helpers import (
    ok,
    fail,
    generate_id,
    now_iso,
    mongo_doc_to_dict,
)
from workspace_context import get_active_workspace_id

router = APIRouter(prefix="/api/roadmap", tags=["Roadmap"])


def _error_response(message, status_code=400):
    body, status = fail(message, status=status_code)
    return JSONResponse(content=body, status_code=status)


def _user_id(request: Request):
    return request.session.get("user_id")


def _workspace_id(user_id):
    workspace_id = get_active_workspace_id(user_id)
    return workspace_id if isinstance(workspace_id, str) and workspace_id.strip() else None


def _log_activity(user_id, workspace_id, text):
    get_db()["activity"].insert_one(
        {
            "id": generate_id("act-"),
            "userId": user_id,
            "workspaceId": workspace_id,
            "text": text,
            "at": now_iso(),
        }
    )


def _normalize_source(item):
    source = str(
        item.get("generationSource")
        or item.get("generation_source")
        or item.get("source")
        or ""
    ).lower()

    if source in {"ai_analysis", "approved_prd"}:
        item["generationSource"] = source
    elif (
        item.get("prdId")
        or item.get("prd_id")
        or item.get("prd_id_ref")
    ):
        item["generationSource"] = "approved_prd"
    elif item.get("generatedByAI") is True or item.get("generated_by_ai") is True:
        item["generationSource"] = "ai_analysis"
    else:
        item["generationSource"] = "manual"

    return item


@router.get("")
def get_all(request: Request):
    """Return roadmap items for the authenticated user's active workspace."""
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", 401)

    workspace_id = _workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace selected.", 400)

    docs = get_db()["roadmap"].find(
        {"userId": uid, "workspaceId": workspace_id}
    )

    items = [_normalize_source(mongo_doc_to_dict(doc)) for doc in docs]
    items.sort(
        key=lambda item: (
            str(item.get("startDate") or item.get("start_date") or ""),
            str(item.get("targetDate") or item.get("target_date") or ""),
            str(item.get("name") or ""),
        )
    )
    return ok(items)


@router.post("")
def create(request: Request, body: dict | None = Body(default=None)):
    """Create a manual roadmap item in the active workspace."""
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", 401)

    workspace_id = _workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace selected.", 400)

    body = body or {}
    name = body.get("name") or ""
    if not isinstance(name, str) or not name.strip():
        return _error_response("Name is required.")

    start = body.get("startDate", "")
    target = body.get("targetDate", "")
    if start and target and target < start:
        return _error_response("Target date cannot be before start date.")

    item = {
        "id": generate_id("rm-"),
        "userId": uid,
        "workspaceId": workspace_id,
        "featureId": body.get("featureId", ""),
        "name": name.strip(),
        "startDate": start,
        "targetDate": target,
        "priority": body.get("priority", "Medium"),
        "status": body.get("status", "Planned"),
        "owner": body.get("owner", "Unassigned"),
        "theme": body.get("theme", ""),
        "generationSource": "manual",
        "generatedByAI": False,
        "createdAt": now_iso(),
        "updatedAt": now_iso(),
    }

    get_db()["roadmap"].insert_one(item)
    _log_activity(uid, workspace_id, f'Roadmap item "{item["name"]}" added')
    return ok(mongo_doc_to_dict(item), "Roadmap item created")


@router.put("/{item_id}")
def update(
    item_id: str,
    request: Request,
    body: dict | None = Body(default=None),
):
    """Update a roadmap item only inside the active workspace."""
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", 401)

    workspace_id = _workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace selected.", 400)

    db = get_db()
    query = {"id": item_id, "userId": uid, "workspaceId": workspace_id}
    existing = db["roadmap"].find_one(query)
    if not existing:
        return _error_response("Roadmap item not found.", 404)

    body = body or {}
    merged = {**existing, **body}
    start = merged.get("startDate", "")
    target = merged.get("targetDate", "")
    if start and target and target < start:
        return _error_response("Target date cannot be before start date.")

    allowed_fields = (
        "name", "featureId", "startDate", "targetDate",
        "priority", "status", "owner", "theme",
    )
    updates = {field: body[field] for field in allowed_fields if field in body}

    if "name" in updates:
        if not isinstance(updates["name"], str) or not updates["name"].strip():
            return _error_response("Name is required.")
        updates["name"] = updates["name"].strip()

    if updates:
        updates["updatedAt"] = now_iso()
        db["roadmap"].update_one(query, {"$set": updates})

    updated = db["roadmap"].find_one(query)
    _log_activity(uid, workspace_id, f'Roadmap item "{updated.get("name", "")}" updated')
    return ok(mongo_doc_to_dict(updated), "Roadmap item updated")


@router.delete("/{item_id}")
def remove(item_id: str, request: Request):
    """Delete a roadmap item only inside the active workspace."""
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", 401)

    workspace_id = _workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace selected.", 400)

    db = get_db()
    query = {"id": item_id, "userId": uid, "workspaceId": workspace_id}
    target = db["roadmap"].find_one(query)
    if not target:
        return _error_response("Roadmap item not found.", 404)

    db["roadmap"].delete_one(query)
    _log_activity(
        uid,
        workspace_id,
        f'Roadmap item "{target.get("name", "")}" deleted',
    )
    return ok({"id": item_id}, "Roadmap item deleted")
