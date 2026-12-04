"""Helpers for authenticated workspace scoping."""
from db import get_db

def get_active_workspace_id(user_id: str):
    db = get_db()
    state = db["user_state"].find_one({"userId": user_id}, {"activeWorkspaceId": 1}) or {}
    workspace_id = state.get("activeWorkspaceId")
    if not workspace_id:
        return None
    owned = db["workspaces"].find_one({"id": workspace_id, "userId": user_id}, {"_id": 1})
    return workspace_id if owned else None

def resolve_owned_workspace(user_id: str, workspace_id: str | None = None):
    db = get_db()
    selected = workspace_id or get_active_workspace_id(user_id)
    if not selected:
        return None
    owned = db["workspaces"].find_one({"id": selected, "userId": user_id}, {"_id": 1})
    return selected if owned else None
