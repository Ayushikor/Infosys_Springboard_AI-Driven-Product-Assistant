
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)


# =========================================================
# REQUEST
# =========================================================

class StrategyGenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    context: dict[str, Any] = Field(
        ...,
        description="Product analysis and prioritization context.",
    )

    @field_validator("context")
    @classmethod
    def validate_context(
        cls,
        value: dict[str, Any],
    ) -> dict[str, Any]:
        if not value:
            raise ValueError(
                "Strategy generation context cannot be empty."
            )
        return value


# =========================================================
# ROADMAP RESPONSE SCHEMAS
# =========================================================

class RoadmapMilestone(BaseModel):
    model_config = ConfigDict(extra="forbid")

    milestone_id: str
    name: str
    objective: str

    start_week: int = Field(ge=1)
    end_week: int = Field(ge=1)

    feature_ids: list[str] = Field(default_factory=list)
    rationale: str

    dependencies: list[str] = Field(default_factory=list)
    success_metrics: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)

    @field_validator("end_week")
    @classmethod
    def validate_week_range(
        cls,
        value: int,
        info,
    ) -> int:
        start_week = info.data.get("start_week")

        if start_week is not None and value < start_week:
            raise ValueError(
                "end_week cannot be earlier than start_week."
            )

        return value


class RoadmapRecommendationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    roadmap_title: str
    overall_objective: str
    planning_horizon: str

    milestones: list[RoadmapMilestone] = Field(
        min_length=1
    )

    unassigned_features: list[str] = Field(
        default_factory=list
    )

    assumptions: list[str] = Field(
        default_factory=list
    )

    overall_risks: list[str] = Field(
        default_factory=list
    )

    recommendation_summary: str

    @field_validator("milestones")
    @classmethod
    def validate_milestones(
        cls,
        milestones: list[RoadmapMilestone],
    ) -> list[RoadmapMilestone]:
        milestone_ids = [
            milestone.milestone_id
            for milestone in milestones
        ]

        if len(milestone_ids) != len(set(milestone_ids)):
            raise ValueError(
                "Milestone IDs must be unique."
            )

        return milestones


# =========================================================
# EXECUTIVE SUMMARY RESPONSE SCHEMAS
# =========================================================

class ProductHealth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overall_assessment: str
    strengths: list[str] = Field(default_factory=list)
    weaknesses: list[str] = Field(default_factory=list)
    areas_of_concern: list[str] = Field(default_factory=list)


class CustomerInsights(BaseModel):
    model_config = ConfigDict(extra="forbid")

    major_pain_points: list[str] = Field(default_factory=list)
    feedback_themes: list[str] = Field(default_factory=list)
    emerging_trends: list[str] = Field(default_factory=list)


class StrategicRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recommendation: str
    business_impact: str

    priority: Literal[
        "Critical",
        "High",
        "Medium",
        "Low",
    ]

    rationale: str

class FeatureOpportunity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feature_id: str
    name: str
    business_value: str

class ExecutiveSummaryResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_title: str
    executive_summary: str

    product_health: ProductHealth
    customer_insights: CustomerInsights

    feature_opportunities: list[FeatureOpportunity] = Field(
        default_factory=list
    )

    prioritization_insights: list[str] = Field(
        default_factory=list
    )

    strategic_recommendations: list[
        StrategicRecommendation
    ] = Field(default_factory=list)

    risks_and_assumptions: list[str] = Field(
        default_factory=list
    )

    recommended_kpis: list[str] = Field(
        default_factory=list
    )

    next_actions: list[str] = Field(
        default_factory=list
    )

    data_limitations: list[str] = Field(
        default_factory=list
    )
