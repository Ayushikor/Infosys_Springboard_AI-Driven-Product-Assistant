
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.batch_orchestrator import (
    DEFAULT_BATCH_SIZE,
    MAX_TOTAL_FEEDBACK_RECORDS,
)


class CompleteAnalysisRequest(BaseModel):
    """Request for the complete product analysis workflow."""

    model_config = ConfigDict(extra="forbid")

    feedback_records: list[dict[str, Any]] = Field(
        ...,
        min_length=2,
        max_length=MAX_TOTAL_FEEDBACK_RECORDS,
    )

    batch_size: int = Field(
        default=DEFAULT_BATCH_SIZE,
        ge=2,
        le=500,
    )

    product_name: str = Field(..., min_length=2)
    run_id: str | None = Field(default=None, min_length=8, max_length=128)
    product_context: str | None = None

    business_goals: list[str] = Field(default_factory=list)
    available_resources: str | None = None

    prioritization_strategy: Literal[
        "balanced",
        "customer_value",
        "business_impact",
        "quick_wins",
    ] = "balanced"

    @field_validator("product_name")
    @classmethod
    def validate_product_name(cls, value: str) -> str:
        value = value.strip()

        if len(value) < 2:
            raise ValueError("Product name must contain at least 2 characters.")

        return value

    @field_validator("business_goals")
    @classmethod
    def validate_business_goals(cls, value: list[str]) -> list[str]:
        cleaned_goals = [goal.strip() for goal in value if goal.strip()]

        return cleaned_goals


class CompleteAnalysisResult(BaseModel):
    """Combined output from analysis, prioritization, and strategy stages."""

    model_config = ConfigDict(extra="forbid")

    success: bool
    status: Literal["completed", "partial_success", "failed"]

    product_name: str

    analysis: dict[str, Any]
    prioritization: dict[str, Any] | None = None
    roadmap: dict[str, Any] | None = None
    executive_summary: dict[str, Any] | None = None

    stage_status: dict[str, str] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)

    token_usage: dict[str, Any] = Field(default_factory=dict)
    stage_timings_seconds: dict[str, float] = Field(
    default_factory=dict
)