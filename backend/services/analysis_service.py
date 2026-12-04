"""Streaming analysis execution and MongoDB persistence service."""

import hashlib
import logging
from datetime import datetime, timezone
from math import ceil

import httpx
from pymongo import ASCENDING, DESCENDING
from pymongo.errors import PyMongoError

from config import Config
from db import get_db
from helpers import (
    generate_id,
    now_iso,
    mongo_doc_to_dict,
    mongo_docs_to_list,
)

logger = logging.getLogger(__name__)

MAX_FEEDBACK_RECORDS = 10_000
DEFAULT_ANALYSIS_BATCH_SIZE = 200

AGENT_KEYS = (
    "themes",
    "pain_points",
    "feature_clusters",
    "trends",
)


class AnalysisServiceError(RuntimeError):
    """Raised when analysis execution or persistence fails."""

    def __init__(self, message: str, status_code: int = 503):
        super().__init__(message)
        self.status_code = status_code


def _mark_failed(collection, run_id: str, message: str) -> None:
    """Mark a previously created analysis run as failed."""

    try:
        collection.update_one(
            {"run_id": run_id},
            {
                "$set": {
                    "status": "failed",
                    "success": False,
                    "errors": {"pipeline": message},
                    "completedAt": now_iso(),
                    "updatedAt": now_iso(),
                }
            },
        )
    except PyMongoError:
        logger.exception(
            "Could not update failed analysis run %s.",
            run_id,
        )


def _build_feedback_query(
    user_id: str,
    workspace_id: str | None = None,
    import_id: str | None = None,
    dataset_name: str | None = None,
) -> dict:
    """Build a strict user-, workspace-, and dataset-scoped query."""

    if not isinstance(workspace_id, str) or not workspace_id.strip():
        raise AnalysisServiceError(
            "A valid workspace must be selected before analysis.",
            400,
        )

    query = {
        "userId": user_id,
        "workspaceId": workspace_id.strip(),
    }

    if import_id:
        query["import_id"] = import_id
    elif dataset_name:
        query["dataset"] = dataset_name
        query["$or"] = [
            {"import_id": {"$exists": False}},
            {"import_id": None},
            {"import_id": ""},
        ]

    return query


def _validate_feedback_count(total: int) -> None:
    """Validate the total number of feedback records before processing."""

    if total < 2:
        raise AnalysisServiceError(
            "At least two feedback records are required "
            "for the four-agent analysis pipeline.",
            422,
        )

    if total > MAX_FEEDBACK_RECORDS:
        raise AnalysisServiceError(
            f"The analysis limit is {MAX_FEEDBACK_RECORDS:,} "
            "feedback records per run.",
            422,
        )


def _iter_document_batches(
    cursor,
    total_records: int,
    batch_size: int = DEFAULT_ANALYSIS_BATCH_SIZE,
):
    """
    Lazily yield balanced batches from a MongoDB cursor.

    The iterator never materializes the complete feedback collection.
    It holds at most one batch of documents in memory.
    """

    if total_records < 1:
        return

    if batch_size < 2 or batch_size > 500:
        raise ValueError("Batch size must be between 2 and 500.")

    batch_count = ceil(total_records / batch_size)
    base_size, remainder = divmod(total_records, batch_count)

    iterator = iter(cursor)

    for batch_index in range(1, batch_count + 1):
        current_size = base_size + (
            1 if batch_index <= remainder else 0
        )

        batch = []

        for _ in range(current_size):
            try:
                batch.append(next(iterator))
            except StopIteration:
                raise RuntimeError(
                    "MongoDB returned fewer feedback records than counted."
                ) from None

        yield batch_index, batch


def _normalize_timestamp(document: dict, feedback_id: str) -> str:
    """Resolve common CSV/Mongo timestamp fields and return UTC ISO text.

    Imported CSVs commonly contain a date-only ``date`` field. Older
    imports may have ``importedAt`` but no ``createdAt``. Both are valid
    fallbacks; naive values are interpreted as UTC.
    """

    candidates = (
        document.get("createdAt"),
        document.get("created_at"),
        document.get("timestamp"),
        document.get("date"),
        document.get("importedAt"),
        document.get("imported_at"),
    )

    for value in candidates:
        if value is None or (isinstance(value, str) and not value.strip()):
            continue

        try:
            if isinstance(value, datetime):
                timestamp = value
            elif isinstance(value, str):
                cleaned = value.strip()
                # Support common CSV date formats in addition to ISO-8601.
                try:
                    timestamp = datetime.fromisoformat(
                        cleaned.replace("Z", "+00:00")
                    )
                except ValueError:
                    timestamp = None
                    for fmt in (
                        "%Y-%m-%d",
                        "%Y/%m/%d",
                        "%d-%m-%Y",
                        "%m/%d/%Y",
                        "%Y-%m-%d %H:%M:%S",
                    ):
                        try:
                            timestamp = datetime.strptime(cleaned, fmt)
                            break
                        except ValueError:
                            continue
                    if timestamp is None:
                        continue
            else:
                continue

            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)

            return timestamp.astimezone(timezone.utc).isoformat()
        except (ValueError, TypeError, OverflowError):
            continue

    raise ValueError(
        f"Feedback record {feedback_id} has no usable createdAt, date, "
        "timestamp, or importedAt value."
    )


def _normalize_feedback_document(document: dict) -> dict:
    """Convert a MongoDB feedback document into the AI input format."""

    feedback_id = str(document.get("id") or "").strip()
    if not feedback_id:
        raise ValueError("A MongoDB feedback record is missing its id.")

    title = str(document.get("title") or "").strip()
    message = str(
        document.get("message")
        or document.get("raw_text")
        or document.get("feedback")
        or document.get("text")
        or ""
    ).strip()
    raw_text = message or title

    if not raw_text:
        raise ValueError(
            f"Feedback record {feedback_id} has no usable text."
        )

    timestamp = _normalize_timestamp(document, feedback_id)

    return {
        "feedback_id": feedback_id,
        "id": feedback_id,
        "title": title or raw_text[:100],
        "message": message or title,
        "raw_text": raw_text,
        "source_channel": str(
            document.get("source")
            or document.get("source_channel")
            or "unknown"
        ).strip() or "unknown",
        "timestamp": timestamp,
        "dataset": str(
            document.get("dataset") or "user_feedback"
        ).strip() or "user_feedback",
    }


def _failed_batch_response(
    records: list[dict],
    message: str,
) -> dict:
    """Build a safe, persistable response when one AI request fails."""

    feedback_ids = [
        record["feedback_id"]
        for record in records
    ]

    return {
        "success": False,
        "status": "failed",
        "total_feedback_analyzed": len(records),
        "agent_status": {
            key: "failed" for key in AGENT_KEYS
        },
        "errors": {
            key: message for key in AGENT_KEYS
        },
        "results": {
            key: None for key in AGENT_KEYS
        },
        "token_usage": {},
        "execution_order": [],
        "data_flow": {},
        "_feedback_ids": feedback_ids,
    }


def _call_ai_batch(
    records: list[dict],
    timeout: httpx.Timeout,
) -> dict:
    """Send one bounded batch to the AI module."""

    endpoint = (
        f"{Config.AI_SERVICE_URL.rstrip('/')}/analysis/run-all"
    )

    response = httpx.post(
        endpoint,
        json={
            "feedback_records": records,
            "batch_size": len(records),
        },
        timeout=timeout,
    )

    response.raise_for_status()
    payload = response.json()

    if not isinstance(payload, dict):
        raise ValueError("AI service returned an invalid response.")

    if not isinstance(payload.get("results"), dict):
        raise ValueError("AI response is missing analysis results.")

    if not isinstance(payload.get("agent_status"), dict):
        raise ValueError("AI response is missing agent statuses.")

    if not isinstance(payload.get("success"), bool):
        raise ValueError("AI response is missing its success status.")

    if not isinstance(payload.get("errors"), dict):
        raise ValueError("AI response is missing its error details.")

    payload["total_feedback_analyzed"] = len(records)
    payload["_feedback_ids"] = [
        record["feedback_id"] for record in records
    ]

    return payload


def _save_batch_document(
    *,
    db,
    run_id: str,
    user_id: str,
    workspace_id: str | None,
    batch_index: int,
    response: dict,
) -> str:
    """Persist one batch immediately using a stable idempotent key."""

    batch_id = f"{run_id}-batch-{batch_index}"

    batch_document = {
        "id": batch_id,
        "run_id": run_id,
        "userId": user_id,
        "workspaceId": workspace_id,
        "batch_index": batch_index,
        "record_count": response.get(
            "total_feedback_analyzed", 0
        ),
        "feedback_ids": response.get("_feedback_ids", []),
        "status": response.get("status", "failed"),
        "success": bool(response.get("success", False)),
        "agent_status": response.get("agent_status", {}),
        "errors": response.get("errors", {}),
        "results": response.get("results", {}),
        "token_usage": response.get("token_usage", {}),
        "createdAt": now_iso(),
        "updatedAt": now_iso(),
    }

    db["analysis_batches"].replace_one(
        {
            "run_id": run_id,
            "batch_index": batch_index,
        },
        batch_document,
        upsert=True,
    )

    return batch_id


def _build_aggregation_response(response: dict) -> dict:
    """Keep only the fields needed by the no-LLM aggregation endpoint."""

    return {
        "success": bool(response.get("success", False)),
        "status": response.get("status", "failed"),
        "total_feedback_analyzed": response.get(
            "total_feedback_analyzed", 0
        ),
        "agent_status": response.get("agent_status", {}),
        "errors": response.get("errors", {}),
        "results": response.get("results", {}),
        "token_usage": response.get("token_usage", {}),
        "execution_order": response.get("execution_order", []),
        "data_flow": response.get("data_flow", {}),
        "_feedback_ids": response.get("_feedback_ids", []),
    }


def _aggregate_saved_batches(
    *,
    batch_responses: list[dict],
    source_counts: dict,
    total_records: int,
    batch_size: int,
    timeout: httpx.Timeout,
) -> dict:
    """
    Ask the AI module to merge already-completed batch outputs.

    This endpoint performs deterministic Python aggregation only.
    It does not invoke Gemini or any of the four AI agents.
    """

    endpoint = (
        f"{Config.AI_SERVICE_URL.rstrip('/')}"
        "/analysis/aggregate-batches"
    )

    response = httpx.post(
        endpoint,
        json={
            "total_feedback_analyzed": total_records,
            "source_counts": source_counts,
            "batch_size": batch_size,
            "batch_responses": [
                _build_aggregation_response(item)
                for item in batch_responses
            ],
        },
        timeout=timeout,
    )

    response.raise_for_status()
    payload = response.json()

    if not isinstance(payload, dict):
        raise ValueError("AI aggregation returned an invalid response.")

    if not isinstance(payload.get("results"), dict):
        raise ValueError("AI aggregation is missing merged results.")

    return payload


def run_and_save_analysis(
    user_id: str,
    workspace_id: str | None = None,
    import_id: str | None = None,
    dataset_name: str | None = None,
) -> dict:
    """
    Stream MongoDB feedback through the existing four-agent pipeline.

    Only one feedback batch is held in memory at a time. Each batch
    is persisted before the next batch is fetched.
    """

    if import_id is not None:
        if not isinstance(import_id, str) or not import_id.strip():
            raise AnalysisServiceError("Invalid import ID.", 400)
        import_id = import_id.strip()

    if dataset_name is not None:
        if not isinstance(dataset_name, str) or not dataset_name.strip():
            raise AnalysisServiceError("Invalid historical dataset name.", 400)
        dataset_name = dataset_name.strip()

    if import_id and dataset_name:
        raise AnalysisServiceError(
            "Select either an uploaded or historical dataset, not both.",
            400,
        )

    db = get_db()
    run_collection = db["analysis_runs"]

    run_id = generate_id("analysis-")
    created_at = now_iso()

    initial_document = {
        "id": run_id,
        "run_id": run_id,
        "userId": user_id,
        "workspaceId": workspace_id,
        "input_source": (
            "uploaded_dataset" if import_id
            else "historical_dataset" if dataset_name
            else "mongodb"
        ),
        "import_id": import_id,
        "dataset_name": dataset_name,
        "input_record_count": 0,
        "batch_size": DEFAULT_ANALYSIS_BATCH_SIZE,
        "total_batches": 0,
        "completed_batches": 0,
        "partial_or_failed_batches": 0,
        "batch_ids": [],
        "status": "running",
        "success": False,
        "createdAt": created_at,
        "updatedAt": created_at,
        "startedAt": created_at,
        "completedAt": None,
        "total_feedback_analyzed": 0,
        "agent_status": {},
        "results": {},
        "token_usage": {},
        "errors": {},
    }

    try:
        run_collection.insert_one(initial_document)
    except PyMongoError as exc:
        logger.exception("Could not create analysis run.")
        raise AnalysisServiceError(
            "Could not create the analysis record.",
            503,
        ) from exc

    query = _build_feedback_query(
        user_id=user_id,
        workspace_id=workspace_id,
        import_id=import_id,
        dataset_name=dataset_name,
    )

    projection = {
        "_id": 0,
        "id": 1,
        "title": 1,
        "message": 1,
        "raw_text": 1,
        "feedback": 1,
        "text": 1,
        "source": 1,
        "source_channel": 1,
        "createdAt": 1,
        "created_at": 1,
        "timestamp": 1,
        "date": 1,
        "importedAt": 1,
        "imported_at": 1,
        "dataset": 1,
        "import_id": 1,
    }

    try:
        total_records = db["feedback"].count_documents(query)
        _validate_feedback_count(total_records)

        cursor = (
            db["feedback"]
            .find(query, projection)
            .sort([
                ("createdAt", ASCENDING),
                ("id", ASCENDING),
            ])
            .batch_size(DEFAULT_ANALYSIS_BATCH_SIZE)
        )

    except AnalysisServiceError as exc:
        _mark_failed(run_collection, run_id, str(exc))
        raise

    except PyMongoError as exc:
        logger.exception("Could not count or read feedback records.")
        message = "Could not retrieve feedback records from MongoDB."
        _mark_failed(run_collection, run_id, message)
        raise AnalysisServiceError(message, 503) from exc

    total_batches = ceil(
        total_records / DEFAULT_ANALYSIS_BATCH_SIZE
    )

    try:
        run_collection.update_one(
            {"run_id": run_id, "userId": user_id},
            {
                "$set": {
                    "input_record_count": total_records,
                    "total_batches": total_batches,
                    "updatedAt": now_iso(),
                }
            },
        )
    except PyMongoError as exc:
        _mark_failed(
            run_collection,
            run_id,
            "Could not update analysis input metadata.",
        )
        raise AnalysisServiceError(
            "Could not update analysis input metadata.",
            503,
        ) from exc

    timeout = httpx.Timeout(
        Config.AI_SERVICE_TIMEOUT_SECONDS,
        connect=10.0,
    )

    source_counts = {}
    batch_responses = []
    batch_ids = []
    completed_batches = 0
    partial_or_failed_batches = 0
    processed_records = 0
    seen_feedback_ids = set()

    # -----------------------------------------------------
    # STREAM, ANALYSE AND SAVE ONE BATCH AT A TIME
    # -----------------------------------------------------

    try:
        for batch_index, documents in _iter_document_batches(
            cursor,
            total_records,
            DEFAULT_ANALYSIS_BATCH_SIZE,
        ):
            try:
                batch_records = [
                    _normalize_feedback_document(doc)
                    for doc in documents
                ]

                for record in batch_records:
                    feedback_id = record["feedback_id"]

                    if feedback_id in seen_feedback_ids:
                        raise ValueError(
                            f"Duplicate feedback ID found: {feedback_id}"
                        )

                    seen_feedback_ids.add(feedback_id)

                response = _call_ai_batch(batch_records, timeout)

            except httpx.TimeoutException:
                logger.exception(
                    "AI batch %d timed out.",
                    batch_index,
                )
                response = _failed_batch_response(
                    [
                        {
                            "feedback_id": str(
                                doc.get("id") or f"unknown-{batch_index}"
                            )
                        }
                        for doc in documents
                    ],
                    "The AI analysis service timed out for this batch.",
                )

            except httpx.HTTPStatusError as exc:
                logger.error(
                    "AI batch %d returned HTTP %s.",
                    batch_index,
                    exc.response.status_code,
                )
                response = _failed_batch_response(
                    [
                        {
                            "feedback_id": str(
                                doc.get("id") or f"unknown-{batch_index}"
                            )
                        }
                        for doc in documents
                    ],
                    "The AI analysis service returned an error for this batch.",
                )

            except httpx.RequestError:
                logger.exception(
                    "Could not reach AI service for batch %d.",
                    batch_index,
                )
                response = _failed_batch_response(
                    [
                        {
                            "feedback_id": str(
                                doc.get("id") or f"unknown-{batch_index}"
                            )
                        }
                        for doc in documents
                    ],
                    "The AI analysis service was unavailable for this batch.",
                )

            except (ValueError, TypeError) as exc:
                logger.exception(
                    "Invalid input or response in batch %d.",
                    batch_index,
                )
                response = _failed_batch_response(
                    [
                        {
                            "feedback_id": str(
                                doc.get("id") or f"unknown-{batch_index}"
                            )
                        }
                        for doc in documents
                    ],
                    str(exc),
                )

            # Track source counts without retaining the full dataset.
            for document in documents:
                dataset = str(
                    document.get("dataset") or "user_feedback"
                ).strip() or "user_feedback"
                source_counts[dataset] = (
                    source_counts.get(dataset, 0) + 1
                )

            processed_records += len(documents)

            try:
                batch_id = _save_batch_document(
                    db=db,
                    run_id=run_id,
                    user_id=user_id,
                    workspace_id=workspace_id,
                    batch_index=batch_index,
                    response=response,
                )
            except PyMongoError as exc:
                logger.exception(
                    "Could not persist batch %d.",
                    batch_index,
                )
                message = (
                    f"Could not persist analysis batch {batch_index}. "
                    "Previously saved batches have been preserved."
                )
                _mark_failed(run_collection, run_id, message)
                raise AnalysisServiceError(message, 503) from exc

            batch_ids.append(batch_id)
            batch_responses.append(response)

            if response.get("success"):
                completed_batches += 1
            else:
                partial_or_failed_batches += 1

            logger.info(
                "Saved analysis batch %d/%d (%d records, status=%s).",
                batch_index,
                total_batches,
                len(documents),
                response.get("status"),
            )

    except (RuntimeError, AnalysisServiceError) as exc:
        _mark_failed(run_collection, run_id, str(exc))
        if isinstance(exc, AnalysisServiceError):
            raise
        raise AnalysisServiceError(str(exc), 503) from exc

    if processed_records != total_records:
        message = (
            "The feedback collection changed during analysis. "
            "The number of processed records did not match the initial count."
        )
        _mark_failed(run_collection, run_id, message)
        raise AnalysisServiceError(message, 409)

    # -----------------------------------------------------
    # MERGE THE SAVED BATCH OUTPUTS (NO GEMINI CALL)
    # -----------------------------------------------------

    aggregation_error = None
    aggregate_payload = {}

    try:
        aggregate_payload = _aggregate_saved_batches(
            batch_responses=batch_responses,
            source_counts=source_counts,
            total_records=total_records,
            batch_size=DEFAULT_ANALYSIS_BATCH_SIZE,
            timeout=timeout,
        )
    except (
        httpx.TimeoutException,
        httpx.HTTPStatusError,
        httpx.RequestError,
        ValueError,
        TypeError,
    ):
        logger.exception(
            "Could not merge batch outputs for run %s.",
            run_id,
        )
        aggregation_error = (
            "Batch outputs were saved, but aggregate results "
            "could not be generated."
        )

    aggregate_success = bool(
        aggregate_payload.get("success", False)
    )

    aggregate_status = aggregate_payload.get(
        "status",
        "partial_success",
    )

    if aggregation_error:
        aggregate_status = "partial_success"
        aggregate_success = False

    errors = aggregate_payload.get("errors", {})

    if not isinstance(errors, dict):
        errors = {}

    if aggregation_error:
        errors["aggregation"] = aggregation_error

    analysis_fields = {
        "input_source": (
            "uploaded_dataset" if import_id
            else "historical_dataset" if dataset_name
            else "mongodb"
        ),
        "import_id": import_id,
        "dataset_name": dataset_name,
        "input_record_count": total_records,
        "batch_size": DEFAULT_ANALYSIS_BATCH_SIZE,
        "total_batches": total_batches,
        "completed_batches": completed_batches,
        "partial_or_failed_batches": partial_or_failed_batches,
        "batch_ids": batch_ids,
        "status": aggregate_status,
        "success": aggregate_success,
        "pipeline_type": "sequential_streaming_batched",
        "total_feedback_analyzed": aggregate_payload.get(
            "total_feedback_analyzed",
            processed_records,
        ),
        "source_counts": source_counts,
        "execution_order": aggregate_payload.get(
            "execution_order",
            [],
        ),
        "data_flow": aggregate_payload.get("data_flow", {}),
        "agent_status": aggregate_payload.get("agent_status", {}),
        "errors": errors,
        "results": aggregate_payload.get("results", {}),
        "token_usage": aggregate_payload.get("token_usage", {}),
        "batch_summary": aggregate_payload.get(
            "batch_summary",
            {
                "batch_size": DEFAULT_ANALYSIS_BATCH_SIZE,
                "total_batches": total_batches,
                "completed_batches": completed_batches,
                "partial_or_failed_batches": partial_or_failed_batches,
            },
        ),
        "completedAt": now_iso(),
        "updatedAt": now_iso(),
    }

    try:
        run_collection.update_one(
            {
                "run_id": run_id,
                "userId": user_id,
            },
            {
                "$set": analysis_fields,
            },
        )

        saved_document = run_collection.find_one({
            "run_id": run_id,
            "userId": user_id,
        })

        if saved_document is None:
            raise RuntimeError(
                "Analysis record was not found after saving."
            )

        logger.info(
            "Streaming analysis %s finished: %d records, "
            "%d/%d batches successful, status=%s.",
            run_id,
            total_records,
            completed_batches,
            total_batches,
            aggregate_status,
        )

        return mongo_doc_to_dict(saved_document)

    except (PyMongoError, RuntimeError) as exc:
        logger.exception(
            "Analysis batches were saved, but parent run update failed."
        )
        message = (
            "Analysis batches were saved, but the parent run "
            "could not be updated."
        )
        _mark_failed(run_collection, run_id, message)
        raise AnalysisServiceError(message, 503) from exc


def run_and_save_complete_analysis(
    user_id: str,
    product_name: str,
    workspace_id: str | None = None,
    import_id: str | None = None,
    dataset_name: str | None = None,
    product_context: str | None = None,
    business_goals: list[str] | None = None,
    available_resources: str | None = None,
    prioritization_strategy: str = "balanced",
    batch_size: int = DEFAULT_ANALYSIS_BATCH_SIZE,
) -> dict:
    """Run and persist the complete AI product analysis workflow."""

    if not isinstance(product_name, str) or len(product_name.strip()) < 2:
        raise AnalysisServiceError("A valid product name is required.", 422)

    if batch_size < 2 or batch_size > 500:
        raise AnalysisServiceError("Batch size must be between 2 and 500.", 422)

    if import_id and dataset_name:
        raise AnalysisServiceError(
            "Select either an uploaded dataset or a historical dataset.",
            400,
        )

    db = get_db()
    query = _build_feedback_query(
        user_id=user_id,
        workspace_id=workspace_id,
        import_id=import_id,
        dataset_name=dataset_name,
    )

    projection = {
        "_id": 0,
        "id": 1,
        "title": 1,
        "message": 1,
        "raw_text": 1,
        "feedback": 1,
        "text": 1,
        "source": 1,
        "source_channel": 1,
        "createdAt": 1,
        "created_at": 1,
        "timestamp": 1,
        "date": 1,
        "importedAt": 1,
        "imported_at": 1,
        "dataset": 1,
    }

    try:
        total_records = db["feedback"].count_documents(query)
        _validate_feedback_count(total_records)

        cursor = (
            db["feedback"]
            .find(query, projection)
            .sort([
                ("createdAt", ASCENDING),
                ("id", ASCENDING),
            ])
        )

        records = [
            _normalize_feedback_document(document)
            for document in cursor
        ]

        if len(records) != total_records:
            raise AnalysisServiceError(
                "Feedback records changed during retrieval.",
                409,
            )

    except AnalysisServiceError:
        raise
    except Exception as exc:
        logger.exception("Could not retrieve complete-analysis feedback.")
        raise AnalysisServiceError(
            "Could not retrieve feedback records.",
            503,
        ) from exc

    run_id = generate_id("complete-analysis-")
    created_at = now_iso()

    initial_document = {
        "id": run_id,
        "run_id": run_id,
        "userId": user_id,
        "workspaceId": workspace_id,
        "input_source": "complete_product_analysis",
        "import_id": import_id,
        "dataset_name": dataset_name,
        "product_name": product_name.strip(),
        "input_record_count": total_records,
        "batch_size": batch_size,
        "status": "running",
        "success": False,
        "pipeline_type": "complete_product_analysis",
        "createdAt": created_at,
        "updatedAt": created_at,
        "startedAt": created_at,
        "completedAt": None,
    }

    try:
        db["analysis_runs"].insert_one(initial_document)
    except Exception as exc:
        logger.exception("Could not create complete-analysis record.")
        raise AnalysisServiceError(
            "Could not create the analysis record.",
            503,
        ) from exc

    endpoint = (
        f"{Config.AI_SERVICE_URL.rstrip('/')}/analysis/complete"
    )

    payload = {
        "feedback_records": records,
        "batch_size": batch_size,
        "product_name": product_name.strip(),
        "product_context": product_context,
        "business_goals": business_goals or [],
        "available_resources": available_resources,
        "prioritization_strategy": prioritization_strategy,
        # Reuse the MongoDB run ID in the AI module so model activity
        # events can be correlated with this exact analysis run.
        "run_id": run_id,
    }

    timeout = httpx.Timeout(
        Config.AI_SERVICE_TIMEOUT_SECONDS,
        connect=10.0,
    )

    try:
        response = httpx.post(
            endpoint,
            json=payload,
            timeout=timeout,
        )
        response.raise_for_status()

        result = response.json()

        if not isinstance(result, dict):
            raise ValueError("AI module returned an invalid response.")

        if not isinstance(result.get("analysis"), dict):
            raise ValueError("AI response is missing feedback analysis.")

        logger.info(
            "Complete analysis %s returned from AI module: status=%s, "
            "stage_status=%s, executive_summary_present=%s",
            run_id,
            result.get("status"),
            result.get("stage_status", {}),
            bool(result.get("executive_summary")),
        )

    except httpx.TimeoutException as exc:
        _mark_failed(db["analysis_runs"], run_id, "AI analysis timed out.")
        raise AnalysisServiceError(
            "Complete AI analysis timed out. Try a smaller dataset.",
            504,
        ) from exc

    except httpx.HTTPStatusError as exc:
        logger.exception("AI module returned an HTTP error.")
        _mark_failed(db["analysis_runs"], run_id, "AI module returned an error.")
        raise AnalysisServiceError(
            "The AI analysis service returned an error.",
            503,
        ) from exc

    except (httpx.RequestError, ValueError, TypeError) as exc:
        logger.exception("Complete AI analysis request failed.")
        _mark_failed(db["analysis_runs"], run_id, str(exc))
        raise AnalysisServiceError(
            "Could not complete the AI analysis request.",
            503,
        ) from exc

    analysis = result["analysis"]
    batch_summary = analysis.get("batch_summary", {})

    # Persist AI-ranked feature candidates into the same `features` collection
    # used by Feature Prioritization. Stable feature_id + user/workspace makes
    # this idempotent across reruns and preserves manually edited fields.
    def _persist_prioritized_features():
        """Persist AI-ranked features without colliding across workspaces."""
        prioritization = result.get("prioritization") or {}
        if isinstance(prioritization, dict):
            prioritization = prioritization.get("result") or prioritization

        ranked = (
            prioritization.get("prioritized_features", [])
            if isinstance(prioritization, dict)
            else []
        )
        clusters = (analysis.get("results") or {}).get("feature_clusters", {})
        clusters = clusters.get("clusters", []) if isinstance(clusters, dict) else []
        cluster_by_id = {
            str(item.get("feature_id")): item
            for item in clusters
            if isinstance(item, dict) and item.get("feature_id")
        }

        feature_collection = db["features"]

        for rank, feature in enumerate(ranked, start=1):
            if not isinstance(feature, dict):
                continue

            feature_id = str(
                feature.get("feature_id") or feature.get("id") or ""
            ).strip()
            name = str(
                feature.get("feature_name") or feature.get("name") or feature_id
            ).strip()

            if not feature_id or not name:
                continue

            source = cluster_by_id.get(feature_id, {})
            score = feature.get("score") if isinstance(feature.get("score"), dict) else {}

            try:
                mention_count = max(1, int(source.get("mention_count", 1) or 1))
            except (TypeError, ValueError):
                mention_count = 1

            now = now_iso()
            existing = feature_collection.find_one(
                {
                    "userId": user_id,
                    "workspaceId": workspace_id,
                    "$or": [
                        {"featureId": feature_id},
                        {"id": feature_id},
                    ],
                },
                {"_id": 1},
            )

            # features_user_id_unique indexes (userId, id). Keep the AI's
            # original feature_id in featureId, but make the Mongo id unique
            # within the workspace.
            workspace_hash = hashlib.sha256(
                f"{workspace_id}:{feature_id}".encode("utf-8")
            ).hexdigest()[:16].upper()
            persisted_id = f"AI-{workspace_hash}"

            update = {
                "$set": {
                    "name": name,
                    "description": feature.get("description") or source.get("description") or "",
                    "theme": feature.get("category") or source.get("category") or "AI Generated",
                    "priority": feature.get("priority") or "Medium",
                    "aiRank": feature.get("rank") or rank,
                    "aiScore": score.get("weighted_score", feature.get("weighted_score")),
                    "aiRationale": feature.get("rationale") or feature.get("business_justification") or "",
                    "featureId": feature_id,
                    "workspaceId": workspace_id,
                    "lastAnalyzedRunId": run_id,
                    "updatedAt": now,
                },
                "$setOnInsert": {
                    "id": persisted_id,
                    "userId": user_id,
                    "reach": mention_count,
                    "impact": 1,
                    "confidence": 0.8,
                    "effort": 1,
                    "status": "Backlog",
                    "createdAt": now,
                },
            }

            if existing:
                feature_collection.update_one(
                    {"_id": existing["_id"]},
                    update,
                )
            else:
                feature_collection.update_one(
                    {
                        "userId": user_id,
                        "workspaceId": workspace_id,
                        "id": persisted_id,
                    },
                    update,
                    upsert=True,
                )

    def _persist_ai_roadmap():
        """Persist generated roadmap milestones for the active workspace."""
        roadmap_data = result.get("roadmap") or {}
        if isinstance(roadmap_data, dict):
            roadmap_data = roadmap_data.get("result") or roadmap_data

        if not isinstance(roadmap_data, dict):
            logger.warning("Complete analysis %s returned no roadmap object.", run_id)
            return []

        milestones = roadmap_data.get("milestones") or []
        if not isinstance(milestones, list) or not milestones:
            logger.warning(
                "Complete analysis %s returned no roadmap milestones. roadmap_keys=%s",
                run_id,
                list(roadmap_data.keys()),
            )
            return []

        from datetime import timedelta

        collection = db["roadmap"]
        now_dt = datetime.now(timezone.utc)
        now = now_iso()
        saved = []

        for index, milestone in enumerate(milestones, start=1):
            if not isinstance(milestone, dict):
                continue

            milestone_id = str(
                milestone.get("milestone_id")
                or milestone.get("id")
                or f"{run_id}-milestone-{index}"
            ).strip()
            name = str(milestone.get("name") or f"Milestone {index}").strip()
            if not name:
                continue

            try:
                start_week = max(1, int(milestone.get("start_week", index) or index))
            except (TypeError, ValueError):
                start_week = index
            try:
                end_week = max(start_week, int(milestone.get("end_week", start_week) or start_week))
            except (TypeError, ValueError):
                end_week = start_week

            start_date = (now_dt + timedelta(days=(start_week - 1) * 7)).date().isoformat()
            target_date = (now_dt + timedelta(days=end_week * 7)).date().isoformat()

            milestone_hash = hashlib.sha256(
                f"{workspace_id}:{milestone_id}".encode("utf-8")
            ).hexdigest()[:16].upper()
            persisted_id = f"AI-RM-{milestone_hash}"

            document = {
                "id": persisted_id,
                "userId": user_id,
                "workspaceId": workspace_id,
                "analysisRunId": run_id,
                "milestoneId": milestone_id,
                "featureIds": milestone.get("feature_ids") or [],
                "featureId": (milestone.get("feature_ids") or [""])[0],
                "name": name,
                "objective": milestone.get("objective") or "",
                "description": milestone.get("objective") or milestone.get("rationale") or "",
                "rationale": milestone.get("rationale") or "",
                "startWeek": start_week,
                "endWeek": end_week,
                "startDate": start_date,
                "targetDate": target_date,
                "priority": "High" if index == 1 else ("Medium" if index <= 3 else "Low"),
                "status": "Planned",
                "owner": "Unassigned",
                "theme": roadmap_data.get("roadmap_title") or "AI Generated Roadmap",
                "tasks": milestone.get("tasks") or [],
                "deliverables": milestone.get("deliverables") or [],
                "acceptanceCriteria": milestone.get("acceptance_criteria") or [],
                "dependencies": milestone.get("dependencies") or [],
                "successMetrics": milestone.get("success_metrics") or [],
                "risks": milestone.get("risks") or [],
                "roadmapTitle": roadmap_data.get("roadmap_title") or "",
                "overallObjective": roadmap_data.get("overall_objective") or "",
                "planningHorizon": roadmap_data.get("planning_horizon") or "",
                "recommendationSummary": roadmap_data.get("recommendation_summary") or "",
                "unassignedFeatures": roadmap_data.get("unassigned_features") or [],
                "assumptions": roadmap_data.get("assumptions") or [],
                "overallRisks": roadmap_data.get("overall_risks") or [],
                "generationSource": "ai_analysis",
                "generatedByAI": True,
                "createdAt": now,
                "updatedAt": now,
            }

            collection.update_one(
                {
                    "userId": user_id,
                    "workspaceId": workspace_id,
                    "id": persisted_id,
                },
                {
                    "$set": {
                        key: value
                        for key, value in document.items()
                        if key not in {"id", "userId", "createdAt"}
                    },
                    "$setOnInsert": {
                        "id": persisted_id,
                        "userId": user_id,
                        "createdAt": now,
                    },
                },
                upsert=True,
            )
            saved.append(document)

        logger.info(
            "Persisted %s AI roadmap milestones for analysis %s in workspace %s.",
            len(saved),
            run_id,
            workspace_id,
        )
        return saved

    saved_fields = {
        "status": result.get("status", "partial_success"),
        "success": bool(result.get("success", False)),
        "total_feedback_analyzed": total_records,
        "total_batches": batch_summary.get("total_batches", 1),
        "completed_batches": batch_summary.get("completed_batches", 0),
        "partial_or_failed_batches": batch_summary.get(
            "partial_or_failed_batches", 0
        ),
        "agent_status": analysis.get("agent_status", {}),
        "results": analysis.get("results", {}),
        "complete_analysis": result,
        "prioritization": result.get("prioritization"),
        "roadmap": result.get("roadmap"),
        "executive_summary": result.get("executive_summary"),
        "stage_status": result.get("stage_status", {}),
        "errors": result.get("errors", []),
        "token_usage": result.get("token_usage", {}),
        "source_counts": analysis.get("source_counts", {}),
        "completedAt": now_iso(),
        "updatedAt": now_iso(),
    }

    # Save the analysis run independently from the optional feature sync.
    # A failure while copying ranked features must not turn a successfully
    # saved analysis into a failed API response.
    run_query = {
        "run_id": run_id,
        "userId": user_id,
        "workspaceId": workspace_id,
    }

    try:
        save_result = db["analysis_runs"].update_one(
            run_query,
            {"$set": saved_fields},
        )

        if save_result.matched_count != 1:
            raise RuntimeError(
                "The analysis run was not found for this user and workspace "
                "while saving its results."
            )

        saved_document = db["analysis_runs"].find_one(run_query)
        if saved_document is None:
            raise RuntimeError(
                "The analysis run was updated but could not be retrieved "
                "for this user and workspace."
            )

    except Exception as exc:
        logger.exception(
            "Could not persist complete-analysis results for run %s "
            "(user=%s, workspace=%s).",
            run_id,
            user_id,
            workspace_id,
        )
        _mark_failed(
            db["analysis_runs"],
            run_id,
            f"Could not save complete-analysis results: {type(exc).__name__}: {exc}",
        )
        raise AnalysisServiceError(
            f"AI analysis completed, but saving its run failed: "
            f"{type(exc).__name__}: {exc}",
            503,
        ) from exc

    # Feature synchronization is a secondary side effect. Keep the valid
    # analysis result even if a feature upsert fails (for example, due to a
    # pre-existing unique index or a malformed generated feature).
    try:
        _persist_prioritized_features()
    except Exception:
        logger.exception(
            "Analysis run %s was saved, but generated feature synchronization "
            "failed for workspace %s.",
            run_id,
            workspace_id,
        )

    try:
        _persist_ai_roadmap()
    except Exception:
        logger.exception(
            "Analysis run %s was saved, but AI roadmap milestones could not be "
            "synchronized for workspace %s.",
            run_id,
            workspace_id,
        )

    return mongo_doc_to_dict(saved_document)


def list_analysis_runs(
    user_id: str,
    workspace_id: str | None = None,
    limit: int = 20,
) -> list:
    """Return compact analysis history for one authenticated user."""

    query = {"userId": user_id}

    if workspace_id:
        query["workspaceId"] = workspace_id

    cursor = (
        get_db()["analysis_runs"]
        .find(
            query,
            {
                "results": 0,
                "errors": 0,
                "token_usage": 0,
            },
        )
        .sort("createdAt", DESCENDING)
        .limit(limit)
    )

    return mongo_docs_to_list(cursor)


def get_latest_analysis_run(
    user_id: str,
    workspace_id: str | None = None,
) -> dict | None:
    """Return the latest analysis document for a user."""

    query = {"userId": user_id}

    if workspace_id:
        query["workspaceId"] = workspace_id

    document = get_db()["analysis_runs"].find_one(
        query,
        sort=[("createdAt", DESCENDING)],
    )

    return mongo_doc_to_dict(document)


def get_analysis_run(
    user_id: str,
    run_id: str,
) -> dict | None:
    """Retrieve one analysis run belonging to the user."""

    document = get_db()["analysis_runs"].find_one({
        "run_id": run_id,
        "userId": user_id,
    })

    return mongo_doc_to_dict(document)


def list_analysis_batches(
    user_id: str,
    run_id: str,
) -> list:
    """Return batch records belonging to one user's analysis run."""

    cursor = (
        get_db()["analysis_batches"]
        .find({
            "userId": user_id,
            "run_id": run_id,
        })
        .sort("batch_index", ASCENDING)
    )

    return mongo_docs_to_list(cursor)