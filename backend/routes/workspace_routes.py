"""Workspace CRUD routes."""

from fastapi import APIRouter, Request, Body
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
    prefix="/api/workspaces",
    tags=["Workspaces"],
)


def _user_id(request: Request):
    """Return the authenticated user's ID from the session."""
    return request.session.get("user_id")


def _error_response(message: str, status: int = 400, data=None):
    """Return an error using the existing frontend response format."""
    body, status_code = fail(message, data=data, status=status)
    return JSONResponse(content=body, status_code=status_code)


def _log_activity(user_id: str, text: str, workspace_id: str | None = None):
    """Record a workspace activity."""
    get_db()["activity"].insert_one({
        "id": generate_id("act-"),
        "userId": user_id,
        "workspaceId": workspace_id,
        "text": text,
        "at": now_iso(),
    })


def _clear_user_chat_data(db, user_id: str):
    """Clear chat data for this user, including legacy records without workspaceId.

    Chat records created by older versions may not contain workspaceId. Deleting
    by userId prevents those records from surviving a workspace reset and being
    rediscovered by the legacy-chat migration/listing code.
    """
    deleted = {}
    for collection_name in ("chat_messages", "chat_conversations", "chat_artifacts"):
        result = db[collection_name].delete_many({"userId": user_id})
        deleted[collection_name] = result.deleted_count
    return deleted


@router.get("")
def get_all(request: Request):
    """Return the authenticated user's workspaces."""
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", status=401)

    db = get_db()
    items = mongo_docs_to_list(db["workspaces"].find({"userId": uid}))
    state = db["user_state"].find_one({"userId": uid}) or {}

    return ok({
        "items": items,
        "activeId": state.get("activeWorkspaceId", ""),
    })


@router.post("")
def create(request: Request, body: dict = Body(default={})):
    """Create a workspace and make it active."""
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", status=401)

    name = (body.get("name") or "").strip()
    if len(name) < 2:
        return _error_response("Workspace name must be at least 2 characters.")

    ws = {
        "id": generate_id("ws-"),
        "userId": uid,
        "name": name,
        "description": (body.get("description") or "").strip(),
        "createdAt": now_iso(),
    }

    db = get_db()
    db["workspaces"].insert_one(ws)
    db["user_state"].update_one(
        {"userId": uid},
        {"$set": {"activeWorkspaceId": ws["id"]}},
    )
    _log_activity(uid, f'Workspace "{ws["name"]}" created', ws["id"])

    return ok(mongo_doc_to_dict(ws), "Workspace created")


@router.put("/{ws_id}")
def update(ws_id: str, request: Request, body: dict = Body(default={})):
    """Update an existing workspace."""
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", status=401)

    db = get_db()
    ws = db["workspaces"].find_one({"id": ws_id, "userId": uid})
    if not ws:
        return _error_response("Workspace not found.", status=404)

    updates = {}
    if "name" in body:
        name = (body["name"] or "").strip()
        if len(name) < 2:
            return _error_response("Workspace name must be at least 2 characters.")
        updates["name"] = name

    if "description" in body:
        updates["description"] = (body["description"] or "").strip()

    if updates:
        db["workspaces"].update_one(
            {"id": ws_id, "userId": uid},
            {"$set": updates},
        )

    updated = db["workspaces"].find_one({"id": ws_id, "userId": uid})
    _log_activity(uid, f'Workspace "{updated["name"]}" updated', ws_id)
    return ok(mongo_doc_to_dict(updated), "Workspace updated")


@router.post("/{ws_id}/switch")
def switch_to(ws_id: str, request: Request):
    """Switch the active workspace."""
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", status=401)

    db = get_db()
    ws = db["workspaces"].find_one({"id": ws_id, "userId": uid})
    if not ws:
        return _error_response("Workspace not found.", status=404)

    db["user_state"].update_one(
        {"userId": uid},
        {"$set": {"activeWorkspaceId": ws_id}},
    )
    return ok({"activeId": ws_id}, "Workspace switched")


# Explicit allowlist of workspace-owned operational collections. These are
# deleted only when both userId and workspaceId match the selected workspace.
# Chat collections are handled separately during reset because legacy chat
# records may not have a workspaceId field.
RESET_COLLECTIONS = (
    "feedback", "themes", "features", "prds", "prd_versions",
    "roadmap", "milestones", "analysis_runs", "analysis_batches",
    "analysis_results", "pain_points", "feature_insights",
    "prioritization", "imports", "datasets", "notifications", "activity",
)


@router.post("/{ws_id}/reset")
def reset_workspace(ws_id: str, request: Request, body: dict = Body(default={})):
    """Clear workspace data and the user's chat history while retaining the workspace."""
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", status=401)

    if body.get("confirmation") != "RESET":
        return _error_response("Type RESET to confirm this operation.", status=400)

    db = get_db()
    workspace = db["workspaces"].find_one({"id": ws_id, "userId": uid})
    if not workspace:
        return _error_response("Workspace not found.", status=404)

    deleted = {}
    for collection_name in RESET_COLLECTIONS:
        result = db[collection_name].delete_many({"userId": uid, "workspaceId": ws_id})
        deleted[collection_name] = result.deleted_count

    # Chat data is user-scoped rather than reliably workspace-scoped in older
    # records. This also removes legacy messages that would otherwise be
    # migrated back into chat_conversations when the history endpoint is read.
    deleted.update(_clear_user_chat_data(db, uid))

    # Keep the workspace and make it active after reset.
    db["user_state"].update_one(
        {"userId": uid},
        {"$set": {"activeWorkspaceId": ws_id}},
        upsert=True,
    )

    return ok(
        {
            "workspaceId": ws_id,
            "deleted": deleted,
            "totalDeleted": sum(deleted.values()),
        },
        "Workspace data reset successfully.",
    )


@router.delete("/{ws_id}")
def delete_workspace(ws_id: str, request: Request, body: dict = Body(default={})):
    """Delete one owned workspace and its explicitly linked operational data.

    A user must retain at least one workspace. If the active workspace is
    deleted, the oldest remaining workspace becomes active.
    """
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", status=401)

    if body.get("confirmation") != "DELETE":
        return _error_response("Type DELETE to confirm workspace deletion.", status=400)

    db = get_db()
    workspace = db["workspaces"].find_one({"id": ws_id, "userId": uid})
    if not workspace:
        return _error_response("Workspace not found.", status=404)

    remaining = list(
        db["workspaces"].find({"userId": uid, "id": {"$ne": ws_id}}).sort("createdAt", 1)
    )
    if not remaining:
        return _error_response(
            "You must keep at least one workspace. Create another workspace before deleting this one.",
            status=400,
        )

    state = db["user_state"].find_one({"userId": uid}) or {}
    was_active = state.get("activeWorkspaceId") == ws_id

    # Workspace deletion remains strictly scoped. Unlike reset, it does not
    # clear all of the user's chat history or touch legacy unscoped chat data.
    scope = {"userId": uid, "workspaceId": ws_id}
    deleted = {}
    for collection_name in RESET_COLLECTIONS:
        result = db[collection_name].delete_many(scope)
        deleted[collection_name] = result.deleted_count

    db["workspaces"].delete_one({"id": ws_id, "userId": uid})

    next_active_id = remaining[0]["id"] if was_active else state.get("activeWorkspaceId")
    if next_active_id not in {item["id"] for item in remaining}:
        next_active_id = remaining[0]["id"]

    db["user_state"].update_one(
        {"userId": uid},
        {"$set": {"activeWorkspaceId": next_active_id}},
        upsert=True,
    )

    _log_activity(uid, f'Workspace "{workspace.get("name", "Workspace")}" deleted', next_active_id)

    return ok(
        {
            "deletedWorkspaceId": ws_id,
            "activeWorkspaceId": next_active_id,
            "deleted": deleted,
            "totalDeleted": sum(deleted.values()),
        },
        "Workspace deleted successfully.",
    )
