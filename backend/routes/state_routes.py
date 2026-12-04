"""Return application data scoped to the authenticated user's active workspace."""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from db import get_db
from helpers import ok, fail, mongo_docs_to_list

router = APIRouter(prefix="/api", tags=["State"])

@router.get("/state")
def load_state(request: Request):
    user_id = request.session.get("user_id")
    if not user_id:
        body, status_code = fail("Not authenticated. Please log in.", status=401)
        return JSONResponse(content=body, status_code=status_code)

    db = get_db()
    user_state = db["user_state"].find_one(
        {"userId": user_id},
        {"_id": 0, "activeWorkspaceId": 1, "preferences": 1},
    ) or {}
    workspaces = mongo_docs_to_list(db["workspaces"].find({"userId": user_id}))
    active_id = user_state.get("activeWorkspaceId")
    owned_ids = {w.get("id") for w in workspaces}
    if active_id not in owned_ids:
        active_id = workspaces[0]["id"] if workspaces else ""
        if active_id:
            db["user_state"].update_one({"userId": user_id}, {"$set": {"activeWorkspaceId": active_id}}, upsert=True)

    # Do not mix legacy records without workspaceId into a workspace.
    scoped = {"userId": user_id, "workspaceId": active_id} if active_id else {"userId": user_id, "workspaceId": "__no_active_workspace__"}
    data = {
        "themes": mongo_docs_to_list(db["themes"].find(scoped)),
        "feedback": mongo_docs_to_list(db["feedback"].find(scoped).sort("createdAt", -1)),
        "features": mongo_docs_to_list(db["features"].find(scoped)),
        "prds": mongo_docs_to_list(db["prds"].find(scoped)),
        "roadmap": mongo_docs_to_list(db["roadmap"].find(scoped)),
        "workspaces": workspaces,
        "activeWorkspaceId": active_id,
        "activity": mongo_docs_to_list(db["activity"].find(scoped).sort("at", -1).limit(50)),
        "chat": [],
        "preferences": user_state.get("preferences", {"theme": "light", "compactTables": False}),
    }
    return ok(data)
