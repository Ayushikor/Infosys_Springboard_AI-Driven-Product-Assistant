"""Feedback CRUD routes using FastAPI."""

import os

import httpx

from fastapi import APIRouter, Request, Body

from fastapi.responses import JSONResponse

from datetime import datetime, timezone

from db import get_db

from helpers import (

    ok,

    fail,

    generate_id,

    now_iso,

    mongo_doc_to_dict,

    mongo_docs_to_list,

    normalize_feedback,

)

router = APIRouter(

    prefix="/api/feedback",

    tags=["Feedback"],

)

@router.post("/{feedback_id}/analyze")

def analyze_feedback(feedback_id: str, request: Request):

    """Analyze saved feedback using the separate AI service."""

    # 1. Verify authentication.

    uid = request.session.get("user_id")

    if not uid:

        return _error_response("Not authenticated.", status=401)

    # 2. Find feedback belonging to the logged-in user.

    workspace_id = _active_workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace found.", status=404)

    feedback = get_db()["feedback"].find_one({
        "id": feedback_id,
        "userId": uid,
        "workspaceId": workspace_id,
    })

    if not feedback:

        return _error_response("Feedback not found.", status=404)

    # 3. Get the actual feedback message.

    feedback_text = str(feedback.get("message", "")).strip()

    if not feedback_text:

        return _error_response(

            "Feedback message is empty.",

            status=400,

        )

    # 4. Read the AI service URL from the environment.

    ai_service_url = os.getenv(

        "AI_SERVICE_URL",

        "http://127.0.0.1:8001",

    ).rstrip("/")

    # 5. Call the AI service.

    try:

        response = httpx.post(

            f"{ai_service_url}/feedback/analyze",

            json={"text": feedback_text},

            timeout=30.0,

        )

        response.raise_for_status()

        analysis = response.json()

    except httpx.TimeoutException:

        return _error_response(

            "AI analysis timed out. Please try again.",

            status=504,

        )

    except httpx.HTTPStatusError:

        return _error_response(

            "AI analysis service returned an error.",

            status=502,

        )

    except httpx.RequestError:

        return _error_response(

            "Could not connect to the AI analysis service.",

            status=503,

        )

    except ValueError:

        return _error_response(

            "AI analysis service returned an invalid response.",

            status=502,

        )

    # 6. Return the analysis using your existing response format.

    return ok(

        {

            "feedback_id": feedback_id,

            "analysis": analysis,

        },

        "Feedback analyzed successfully",

    )

def _user_id(request: Request):

    """Get the authenticated user's ID from the session."""

    return request.session.get("user_id")


def _active_workspace_id(user_id: str):
    """Return the authenticated user's active, owned workspace ID."""
    db = get_db()
    state = db["user_state"].find_one({"userId": user_id}) or {}
    workspace_id = state.get("activeWorkspaceId")
    if not workspace_id:
        return None

    workspace = db["workspaces"].find_one({
        "id": workspace_id,
        "userId": user_id,
    })
    return workspace_id if workspace else None

def _error_response(message: str, status: int = 400, data=None):

    """Return an error in the existing frontend response format."""

    body, status_code = fail(message, data=data, status=status)

    return JSONResponse(content=body, status_code=status_code)

def _log_activity(user_id: str, text: str):

    """Record a feedback-related activity."""

    get_db()["activity"].insert_one({

        "id": generate_id("act-"),

        "userId": user_id,

        "text": text,

        "at": now_iso(),

    })

def _create_import_notification(
    user_id: str,
    file_name: str,
    added: int,
    skipped: int,
    import_id: str,
    workspace_id: str | None = None,
):
    """Create a dataset-import notification without affecting the import."""

    try:
        notification = {
            "id": generate_id("ntf-"),
            "userId": user_id,
            "workspaceId": workspace_id,
            "title": "Dataset Imported Successfully",
            "message": (
                f"{file_name} was imported successfully. "
                f"{added} record(s) added"
                + (f", {skipped} skipped." if skipped else ".")
            ),
            "type": "success",
            "read": False,
            "isRead": False,
            "createdAt": now_iso(),
            "link": "/feedback",
            "metadata": {
                "event": "dataset_imported",
                "importId": import_id,
                "fileName": file_name,
                "added": added,
                "skipped": skipped,
            },
        }

        get_db()["notifications"].insert_one(notification)

    except Exception as exc:
        # A notification failure must not undo a successful import.
        print(
            "[Notification] Failed to create dataset-import notification:",
            str(exc),
        )

@router.get("")

def get_all(request: Request):

    """Get all feedback belonging to the authenticated user."""

    uid = _user_id(request)

    if not uid:

        return _error_response("Not authenticated.", status=401)

    workspace_id = _active_workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace found.", status=404)

    items = mongo_docs_to_list(
        get_db()["feedback"]
        .find({"userId": uid, "workspaceId": workspace_id})
        .sort("createdAt", -1)
    )

    return ok(items)

@router.post("")

def create(

    request: Request,

    body: dict = Body(default={}),

):

    """Create a feedback record."""

    uid = _user_id(request)

    if not uid:

        return _error_response("Not authenticated.", status=401)

    record, error = normalize_feedback(body)

    if error:

        return _error_response(error)

    workspace_id = _active_workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace found.", status=404)

    record["id"] = generate_id("fb-")
    record["userId"] = uid
    record["workspaceId"] = workspace_id

    db = get_db()

    db["feedback"].insert_one(record)

    _log_activity(

        uid,

        f'Feedback "{record["title"]}" added',

    )

    return ok(

        mongo_doc_to_dict(record),

        "Feedback created",

    )

@router.put("/{feedback_id}")

def update(

    feedback_id: str,

    request: Request,

    body: dict = Body(default={}),

):

    """Update an existing feedback record."""

    uid = _user_id(request)

    if not uid:

        return _error_response("Not authenticated.", status=401)

    db = get_db()
    workspace_id = _active_workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace found.", status=404)

    existing = db["feedback"].find_one({

        "id": feedback_id,

        "userId": uid,
        "workspaceId": workspace_id,

    })

    if not existing:

        return _error_response(

            "Feedback not found.",

            status=404,

        )

    record, error = normalize_feedback(body, existing)

    if error:

        return _error_response(error)

    record["id"] = feedback_id

    record["userId"] = uid

    db["feedback"].update_one(

        {

            "id": feedback_id,

            "userId": uid,
        "workspaceId": workspace_id,

        },

        {"$set": record},

    )

    updated = db["feedback"].find_one({

        "id": feedback_id,

        "userId": uid,
        "workspaceId": workspace_id,

    })

    _log_activity(

        uid,

        f'Feedback "{record["title"]}" updated',

    )

    return ok(

        mongo_doc_to_dict(updated),

        "Feedback updated",

    )

@router.delete("/{feedback_id}")

def remove(

    feedback_id: str,

    request: Request,

):

    """Delete an existing feedback record."""

    uid = _user_id(request)

    if not uid:

        return _error_response("Not authenticated.", status=401)

    db = get_db()
    workspace_id = _active_workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace found.", status=404)

    target = db["feedback"].find_one({

        "id": feedback_id,

        "userId": uid,
        "workspaceId": workspace_id,

    })

    if not target:

        return _error_response(

            "Feedback not found.",

            status=404,

        )

    db["feedback"].delete_one({

        "id": feedback_id,

        "userId": uid,
        "workspaceId": workspace_id,

    })

    _log_activity(

        uid,

        f'Feedback "{target["title"]}" deleted',

    )

    return ok(

        {"id": feedback_id},

        "Feedback deleted",

    )

@router.post("/import")
def import_many(request: Request, body: dict = Body(default={})):
    """Import feedback records into the authenticated user's active workspace."""
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", status=401)

    records = body.get("records", [])
    if not isinstance(records, list):
        return _error_response("records must be an array.", status=400)
    if not records:
        return _error_response("No records were provided for import.", status=400)

    db = get_db()
    workspace_id = _active_workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace found.", status=404)

    feedback_collection = db["feedback"]
    import_id = generate_id("imp-")
    file_name = str(body.get("fileName") or "Uploaded dataset").strip()
    imported_at = datetime.now(timezone.utc).isoformat()

    existing_ids = {
        str(doc["id"])
        for doc in feedback_collection.find(
            {"userId": uid, "workspaceId": workspace_id},
            {"id": 1},
        )
        if doc.get("id")
    }

    added = 0
    skipped = 0

    for raw in records:
        if not isinstance(raw, dict):
            skipped += 1
            continue

        # Accept the CSV field names used by Stratov's upload template.
        normalized_input = dict(raw)
        if not normalized_input.get("message"):
            normalized_input["message"] = (
                normalized_input.get("raw_text")
                or normalized_input.get("feedback")
                or normalized_input.get("text")
                or ""
            )
        if not normalized_input.get("title"):
            normalized_input["title"] = (
                normalized_input.get("subject")
                or normalized_input.get("message")
                or "Customer feedback"
            )

        record, error = normalize_feedback(normalized_input)
        if error:
            skipped += 1
            continue

        record_id = str(raw.get("id") or generate_id("fb-"))
        if record_id in existing_ids:
            skipped += 1
            continue

        # Normalize date/date-only CSV values to a timezone-aware UTC ISO string.
        raw_date = (
            raw.get("createdAt")
            or raw.get("date")
            or raw.get("timestamp")
        )
        try:
            if isinstance(raw_date, datetime):
                parsed_date = raw_date
            elif raw_date:
                date_text = str(raw_date).strip()
                try:
                    parsed_date = datetime.fromisoformat(
                        date_text.replace("Z", "+00:00")
                    )
                except ValueError:
                    # Also accept common date-only formats from CSV exports.
                    parsed_date = None
                    for date_format in ("%Y-%m-%d", "%d-%m-%Y", "%m/%d/%Y"):
                        try:
                            parsed_date = datetime.strptime(date_text, date_format)
                            break
                        except ValueError:
                            continue
                    if parsed_date is None:
                        raise ValueError(f"Unsupported date value: {date_text}")
            else:
                parsed_date = datetime.now(timezone.utc)

            if parsed_date.tzinfo is None:
                parsed_date = parsed_date.replace(tzinfo=timezone.utc)
            created_at = parsed_date.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError):
            # Invalid/missing CSV dates should not make otherwise valid feedback unusable.
            created_at = imported_at

        record["id"] = record_id
        record["userId"] = uid
        record["workspaceId"] = workspace_id
        record["createdAt"] = created_at
        record["date"] = str(raw.get("date") or raw.get("createdAt") or "").strip()
        record["sentiment"] = str(raw.get("sentiment") or record.get("sentiment") or "neutral").lower()
        try:
            record["votes"] = int(raw.get("votes") or 0)
        except (TypeError, ValueError):
            record["votes"] = 0

        # Dataset tracking metadata used by GET /datasets.
        record["import_id"] = import_id
        record["import_filename"] = file_name
        record["importedAt"] = imported_at

        feedback_collection.insert_one(record)
        existing_ids.add(record_id)
        added += 1

    if added == 0:
        return _error_response(
            "No new valid feedback records were imported.",
            status=400,
            data={"added": 0, "skipped": skipped},
        )

    _log_activity(uid, f"Imported {added} record(s) from {file_name}")
    _create_import_notification(
        user_id=uid,
        file_name=file_name,
        added=added,
        skipped=skipped,
        import_id=import_id,
        workspace_id=workspace_id,
    )

    return ok(
        {
            "added": added,
            "skipped": skipped,
            "import_id": import_id,
            "fileName": file_name,
            "recordCount": added,
            "importedAt": imported_at,
        },
        f"Successfully imported {added} record(s).",
    )

@router.post("/pain-points/identify")

def identify_pain_points(

    request: Request,

    body: dict = Body(default={}),

):

    """Identify customer pain points using Agent 2."""

    # 1. Verify authentication.

    uid = _user_id(request)

    if not uid:

        return _error_response(

            "Not authenticated.",

            status=401,

        )

    # 2. Get optional feedback IDs.

    feedback_ids = body.get("feedback_ids")

    if feedback_ids is not None:

        if (

            not isinstance(feedback_ids, list)

            or not feedback_ids

            or len(feedback_ids) > 500

            or not all(

                isinstance(item, str) and item.strip()

                for item in feedback_ids

            )

        ):

            return _error_response(

                "feedback_ids must be a non-empty array "

                "containing at most 500 valid IDs.",

                status=400,

            )

        feedback_ids = [

            item.strip() for item in feedback_ids

        ]

        if len(feedback_ids) != len(set(feedback_ids)):

            return _error_response(

                "Feedback IDs must be unique.",

                status=400,

            )

    # 3. Fetch feedback belonging to the logged-in user.

    db = get_db()
    workspace_id = _active_workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace found.", status=404)

    query = {"userId": uid, "workspaceId": workspace_id}

    if feedback_ids is not None:

        query["id"] = {"$in": feedback_ids}

    feedback_documents = list(

        db["feedback"]

        .find(query)

        .sort("createdAt", -1)

        .limit(501)

    )

    if feedback_ids is not None:

        if len(feedback_documents) != len(feedback_ids):

            return _error_response(

                "Some feedback records were not found.",

                status=404,

            )

    if not feedback_documents:

        return _error_response(

            "No feedback records found.",

            status=404,

        )

    if len(feedback_documents) > 500:

        return _error_response(

            "Maximum 500 feedback records can be analyzed at once.",

            status=400,

        )

    # 4. Prepare feedback for Agent 2.

    feedback_records = [

        {

            "id": str(item["id"]),

            "title": str(item.get("title", "")),

            "message": str(item.get("message", "")),

        }

        for item in feedback_documents

    ]

    # 5. Read AI service URL.

    ai_service_url = os.getenv(

        "AI_SERVICE_URL",

        "http://127.0.0.1:8001",

    ).rstrip("/")

    # 6. Send feedback to Agent 2.

    try:

        response = httpx.post(

            f"{ai_service_url}/pain-points/identify",

            json={

                "feedback": feedback_records,

            },

            timeout=120.0,

        )

        response.raise_for_status()

        result = response.json()

    except httpx.TimeoutException:

        return _error_response(

            "Pain-point identification timed out. Please try again.",

            status=504,

        )

    except httpx.HTTPStatusError:

        return _error_response(

            "AI pain-point identification service returned an error.",

            status=502,

        )

    except httpx.RequestError:

        return _error_response(

            "Could not connect to the AI service.",

            status=503,

        )

    except ValueError:

        return _error_response(

            "AI service returned an invalid response.",

            status=502,

        )

    # 7. Return results to the frontend.

    return ok(

        {

            "total_feedback_analyzed": len(feedback_records),

            "pain_points": result.get("pain_points", []),

        },

        "Customer pain points identified successfully.",

    )

@router.post("/features/cluster")

def cluster_features(

    request: Request,

    body: dict = Body(default={}),

):

    """Cluster similar customer feature requests using Agent 3."""

    uid = _user_id(request)

    if not uid:

        return _error_response("Not authenticated.", status=401)

    feedback_ids = body.get("feedback_ids")

    if feedback_ids is not None:

        if (

            not isinstance(feedback_ids, list)

            or not feedback_ids

            or len(feedback_ids) > 500

            or not all(isinstance(item, str) and item.strip()

                       for item in feedback_ids)

        ):

            return _error_response(

                "feedback_ids must be a non-empty array of valid IDs.",

                status=400,

            )

        feedback_ids = [item.strip() for item in feedback_ids]

        if len(feedback_ids) != len(set(feedback_ids)):

            return _error_response(

                "Feedback IDs must be unique.",

                status=400,

            )

    db = get_db()
    workspace_id = _active_workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace found.", status=404)

    query = {"userId": uid, "workspaceId": workspace_id}

    if feedback_ids is not None:

        query["id"] = {"$in": feedback_ids}

    documents = list(

        db["feedback"].find(query).sort("createdAt", -1).limit(501)

    )

    if feedback_ids is not None and len(documents) != len(feedback_ids):

        return _error_response(

            "Some feedback records were not found.",

            status=404,

        )

    if not documents:

        return _error_response("No feedback records found.", status=404)

    if len(documents) > 500:

        return _error_response(

            "Maximum 500 feedback records can be analyzed.",

            status=400,

        )

    feedback_records = [

        {

            "feedback_id": str(item["id"]),

            "source_channel": str(item.get("source") or "Customer Feedback"),

            "raw_text": str(

                item.get("message") or item.get("title") or ""

            ).strip(),

        }

        for item in documents

    ]

    feedback_records = [

        item for item in feedback_records if item["raw_text"]

    ]

    if not feedback_records:

        return _error_response(

            "No feedback contains usable text.",

            status=400,

        )

    ai_service_url = os.getenv(

        "AI_SERVICE_URL",

        "http://127.0.0.1:8001",

    ).rstrip("/")

    try:

        response = httpx.post(

            f"{ai_service_url}/features/cluster",

            json={"feedback": feedback_records},

            timeout=120.0,

        )

        response.raise_for_status()

        result = response.json()

    except httpx.TimeoutException:

        return _error_response(

            "Feature clustering timed out.",

            status=504,

        )

    except httpx.HTTPStatusError:

        return _error_response(

            "AI feature clustering service returned an error.",

            status=502,

        )

    except httpx.RequestError:

        return _error_response(

            "Could not connect to the AI service.",

            status=503,

        )

    except ValueError:

        return _error_response(

            "AI service returned an invalid response.",

            status=502,

        )

    return ok(

        result,

        "Feature requests clustered successfully.",

    )

@router.post("/trends/analyze")

def analyze_trends(

    request: Request,

    body: dict = Body(default={}),

):

    """Analyze feedback trends over time using Agent 4."""

    uid = _user_id(request)

    if not uid:

        return _error_response("Not authenticated.", status=401)

    feedback_ids = body.get("feedback_ids")

    if feedback_ids is not None:

        if (

            not isinstance(feedback_ids, list)

            or not feedback_ids

            or len(feedback_ids) > 500

            or not all(isinstance(item, str) and item.strip()

                       for item in feedback_ids)

        ):

            return _error_response(

                "feedback_ids must be a non-empty array of valid IDs.",

                status=400,

            )

        feedback_ids = [item.strip() for item in feedback_ids]

        if len(feedback_ids) != len(set(feedback_ids)):

            return _error_response(

                "Feedback IDs must be unique.",

                status=400,

            )

    db = get_db()
    workspace_id = _active_workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace found.", status=404)

    query = {"userId": uid, "workspaceId": workspace_id}

    if feedback_ids is not None:

        query["id"] = {"$in": feedback_ids}

    documents = list(

        db["feedback"].find(query).sort("createdAt", -1).limit(501)

    )

    if feedback_ids is not None and len(documents) != len(feedback_ids):

        return _error_response(

            "Some feedback records were not found.",

            status=404,

        )

    if not documents:

        return _error_response("No feedback records found.", status=404)

    if len(documents) > 500:

        return _error_response(

            "Maximum 500 feedback records can be analyzed.",

            status=400,

        )

    if len(documents) < 2:

        return _error_response(

            "At least 2 feedback records are required for trend analysis.",

            status=400,

        )

    feedback_records = []

    for item in documents:

        timestamp = item.get("createdAt")

        if not timestamp:

            return _error_response(

                "Some feedback records are missing creation dates. "

                "Trend analysis requires timestamps.",

                status=400,

            )

        if isinstance(timestamp, datetime):

            timestamp = timestamp.isoformat()

        else:

            timestamp = str(timestamp).strip()

        try:

            datetime.fromisoformat(timestamp.replace("Z", "+00:00"))

        except ValueError:

            return _error_response(

                "A feedback record contains an invalid creation date.",

                status=400,

            )

        raw_text = str(

            item.get("message") or item.get("title") or ""

        ).strip()

        if not raw_text:

            continue

        feedback_records.append({

            "feedback_id": str(item["id"]),

            "source_channel": str(

                item.get("source") or "Customer Feedback"

            ),

            "raw_text": raw_text,

            "timestamp": timestamp,

        })

    if len(feedback_records) < 2:

        return _error_response(

            "At least 2 valid, timestamped feedback records are required.",

            status=400,

        )

    ai_service_url = os.getenv(

        "AI_SERVICE_URL",

        "http://127.0.0.1:8001",

    ).rstrip("/")

    try:

        response = httpx.post(

            f"{ai_service_url}/trends/analyze",

            json={"feedback": feedback_records},

            timeout=120.0,

        )

        response.raise_for_status()

        result = response.json()

    except httpx.TimeoutException:

        return _error_response(

            "Trend analysis timed out.",

            status=504,

        )

    except httpx.HTTPStatusError:

        return _error_response(

            "AI trend analysis service returned an error.",

            status=502,

        )

    except httpx.RequestError:

        return _error_response(

            "Could not connect to the AI service.",

            status=503,

        )

    except ValueError:

        return _error_response(

            "AI service returned an invalid response.",

            status=502,

        )

    return ok(

        result,

        "Feedback trends analyzed successfully.",

    )

@router.get("/datasets")

def get_uploaded_datasets(request: Request):

    """Return imported and historical datasets owned by the current user."""

    uid = _user_id(request)

    if not uid:

        return _error_response("Not authenticated.", status=401)

    workspace_id = _active_workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace found.", status=404)

    collection = get_db()["feedback"]

    imported_pipeline = [

        {

            "$match": {

                "userId": uid,
                "workspaceId": workspace_id,
                "import_id": {"$exists": True, "$nin": [None, ""]},

            }

        },

        {

            "$group": {

                "_id": "$import_id",

                "fileName": {"$first": "$import_filename"},

                "recordCount": {"$sum": 1},

                "importedAt": {"$max": "$importedAt"},

            }

        },

        {

            "$project": {

                "_id": 0,

                "dataset_type": {"$literal": "import"},

                "import_id": "$_id",

                "fileName": {"$ifNull": ["$fileName", "Uploaded dataset"]},

                "recordCount": 1,

                "importedAt": 1,

            }

        },

    ]

    historical_pipeline = [

        {

            "$match": {

                "userId": uid,
                "workspaceId": workspace_id,
                "dataset": {"$exists": True, "$nin": [None, ""]},

                "$or": [

                    {"import_id": {"$exists": False}},

                    {"import_id": None},

                    {"import_id": ""},

                ],

            }

        },

        {

            "$group": {

                "_id": "$dataset",

                "recordCount": {"$sum": 1},

                "importedAt": {"$max": "$createdAt"},

            }

        },

        {

            "$project": {

                "_id": 0,

                "dataset_type": {"$literal": "legacy"},

                "dataset_name": "$_id",

                "fileName": "$_id",

                "recordCount": 1,

                "importedAt": 1,

            }

        },

    ]

    datasets = list(collection.aggregate(imported_pipeline))

    datasets.extend(collection.aggregate(historical_pipeline))

    datasets.sort(

        key=lambda item: str(item.get("importedAt") or ""),

        reverse=True,

    )

    return ok(datasets, "Uploaded and historical datasets retrieved successfully.")


@router.delete("/datasets")
def clear_uploaded_datasets(request: Request):
    """Delete all imported feedback datasets in the active workspace only."""
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", status=401)

    workspace_id = _active_workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace found.", status=404)

    result = get_db()["feedback"].delete_many({
        "userId": uid,
        "workspaceId": workspace_id,
        "import_id": {"$exists": True, "$nin": [None, ""]},
    })

    return ok(
        {"deleted": result.deleted_count, "workspaceId": workspace_id},
        f"Deleted {result.deleted_count} imported feedback record(s).",
    )


@router.delete("/datasets/{import_id}")
def delete_uploaded_dataset(import_id: str, request: Request):
    """Delete one uploaded dataset and its feedback records in the active workspace."""
    uid = _user_id(request)
    if not uid:
        return _error_response("Not authenticated.", status=401)

    workspace_id = _active_workspace_id(uid)
    if not workspace_id:
        return _error_response("No active workspace found.", status=404)

    query = {
        "userId": uid,
        "workspaceId": workspace_id,
        "import_id": import_id,
    }
    result = get_db()["feedback"].delete_many(query)
    if result.deleted_count == 0:
        return _error_response("Uploaded dataset not found in this workspace.", status=404)

    return ok(
        {"importId": import_id, "deleted": result.deleted_count, "workspaceId": workspace_id},
        f"Deleted uploaded dataset and {result.deleted_count} feedback record(s).",
    )
