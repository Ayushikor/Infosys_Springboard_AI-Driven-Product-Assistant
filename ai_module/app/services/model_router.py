
"""Shared model configuration and provider failover with live activity events.

Agent callbacks receive a model-name string. Each agent constructs its own
CrewAI LLM and executes its own request.
"""

import logging
from typing import Callable, TypeVar

from crewai import LLM

from app.core.config import settings
from app.services.model_activity import publish

logger = logging.getLogger(__name__)
T = TypeVar("T")

FALLBACK_MODELS = ("gemini-3.8-flash", "gemini-3.6-flash")
TRANSIENT_STATUS_CODES = {408, 429, 500, 502, 503, 504}


def normalize_model_name(model_name: str) -> str:
    selected = model_name.strip()
    if not selected:
        raise ValueError("Model name cannot be empty.")
    if selected.startswith(("gemini/", "groq/", "openai/")):
        return selected
    return f"gemini/{selected}"


def get_model_candidates() -> list[str]:
    candidates: list[str] = []
    primary_model = (settings.gemini_model or "").strip()

    if primary_model:
        candidates.append(primary_model)

    groq_model = (settings.groq_model or "").strip()
    if settings.groq_api_key and groq_model:
        candidates.append(
            groq_model if groq_model.startswith("groq/") else f"groq/{groq_model}"
        )

    if primary_model:
        primary_normalized = normalize_model_name(primary_model)
        for fallback in FALLBACK_MODELS:
            if normalize_model_name(fallback) != primary_normalized:
                candidates.append(fallback)
                break

    candidates = list(dict.fromkeys(candidates))
    max_attempts = max(1, int(settings.llm_max_model_attempts or 3))
    return candidates[:max_attempts]


def create_gemini_llm(
    model_name: str | None = None,
    temperature: float = 0.2,
) -> LLM:
    selected_model = (model_name or settings.gemini_model).strip()
    timeout = max(120, settings.llm_request_timeout_seconds)

    if selected_model.startswith("groq/"):
        if not settings.groq_api_key:
            raise RuntimeError("Groq API key is missing.")

        return LLM(
            model=selected_model,
            api_key=settings.groq_api_key,
            temperature=temperature,
            timeout=timeout,
            max_retries=2,
        )

    if not settings.gemini_api_key:
        raise RuntimeError("Gemini API key is not configured.")

    return LLM(
        model=normalize_model_name(selected_model),
        api_key=settings.gemini_api_key,
        temperature=temperature,
        timeout=timeout,
        max_retries=2,
    )


def create_llm(
    model_name: str | None = None,
    temperature: float = 0.2,
) -> LLM:
    return create_gemini_llm(
        model_name=model_name,
        temperature=temperature,
    )


def is_retryable_error(error: Exception) -> bool:
    status_code = getattr(error, "status_code", None)

    if status_code is None:
        response = getattr(error, "response", None)
        status_code = getattr(response, "status_code", None)

    if status_code in {400, 401, 403, 404}:
        return False

    if status_code in TRANSIENT_STATUS_CODES:
        return True

    error_text = str(error).lower()

    return any(
        phrase in error_text
        for phrase in (
            "timeout",
            "timed out",
            "connection error",
            "connection reset",
            "service unavailable",
            "rate limit",
            "temporarily unavailable",
            "429",
            "502",
            "503",
            "504",
        )
    )


def execute_with_model_failover(
    operation_name: str,
    operation: Callable[[str], T],
    temperature: float = 0.2,
) -> T:
    """Execute an agent operation with model failover and activity events."""

    del temperature

    candidates = get_model_candidates()

    if not candidates:
        raise RuntimeError(
            "No model candidates are configured. Check Gemini/Groq settings."
        )

    last_error: Exception | None = None

    for attempt, model_name in enumerate(candidates, start=1):
        provider = (
            "Groq" if model_name.startswith("groq/")
            else "Gemini"
        )

        event_data = {
            "operation": operation_name,
            "provider": provider,
            "model": model_name,
            "attempt": attempt,
            "total_attempts": len(candidates),
        }

        logger.info(
            "%s: trying %s (attempt %d/%d)",
            operation_name,
            model_name,
            attempt,
            len(candidates),
        )

        publish("model_attempt_started", **event_data)

        try:
            result = operation(model_name)

            logger.info(
                "%s: completed successfully using %s",
                operation_name,
                model_name,
            )

            publish(
                "model_attempt_succeeded",
                **event_data,
            )

            return result

        except Exception as error:
            last_error = error

            logger.exception(
                "%s: model %s failed",
                operation_name,
                model_name,
            )

            retryable = is_retryable_error(error)

            publish(
                "model_attempt_failed",
                **event_data,
                error=str(error)[:500],
                retryable=retryable,
            )

            if not retryable:
                raise

            if attempt < len(candidates):
                publish(
                    "model_failover",
                    **event_data,
                    next_model=candidates[attempt],
                )

    assert last_error is not None
    raise last_error
