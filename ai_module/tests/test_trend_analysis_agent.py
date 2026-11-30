
from datetime import datetime
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.schemas.trend_analysis import (
    TrendFeedbackItem,
    TrendAnalysisRequest,
    TrendDraft,
    TrendAnalysisOutput,
)

from app.services import trend_analysis_agent as agent_module

from app.services.trend_analysis_agent import (
    TrendAnalysisError,
    _build_result,
)


# ---------------------------------------------------------
# TEST HELPERS
# ---------------------------------------------------------


def create_request():
    return TrendAnalysisRequest(
        feedback=[
            TrendFeedbackItem(
                feedback_id="FB-001",
                source_channel="App Review",
                raw_text="Checkout is slow.",
                timestamp="2026-10-05T10:00:00+05:30",
            ),
            TrendFeedbackItem(
                feedback_id="FB-002",
                source_channel="Support Ticket",
                raw_text="Checkout takes too long.",
                timestamp="2026-10-12T10:00:00+05:30",
            ),
            TrendFeedbackItem(
                feedback_id="FB-003",
                source_channel="App Review",
                raw_text="Checkout loading is slow.",
                timestamp="2026-10-13T10:00:00+05:30",
            ),
        ],
        theme_context=[],
        pain_point_context=[],
        feature_context=[],
    )


def create_context_id_map():
    return {
        "R1": ["FB-001"],
        "R2": ["FB-002"],
        "R3": ["FB-003"],
    }


def create_trend(*context_refs):
    return TrendDraft(
        topic="Slow Checkout",
        category="Performance",
        description="Customers report slow checkout performance.",
        context_refs=list(context_refs),
    )


def create_output():
    return TrendAnalysisOutput(
        trends=[
            create_trend(
                "R1",
                "R2",
                "R3",
            )
        ],
        overall_summary="Checkout performance complaints increased.",
        recurring_topics=["Slow Checkout"],
        data_quality_notes=[],
    )


# ---------------------------------------------------------
# REQUEST VALIDATION TESTS
# ---------------------------------------------------------


def test_valid_trend_analysis_request():

    request = create_request()

    assert len(request.feedback) == 3


def test_duplicate_feedback_ids_rejected():

    with pytest.raises(ValidationError):

        TrendAnalysisRequest(
            feedback=[
                TrendFeedbackItem(
                    feedback_id="FB-001",
                    source_channel="App Review",
                    raw_text="Slow checkout.",
                    timestamp="2026-10-05T10:00:00+05:30",
                ),
                TrendFeedbackItem(
                    feedback_id="FB-001",
                    source_channel="Support Ticket",
                    raw_text="Checkout is slow.",
                    timestamp="2026-10-06T10:00:00+05:30",
                ),
            ],
            theme_context=[],
            pain_point_context=[],
            feature_context=[],
        )


# ---------------------------------------------------------
# TREND CALCULATION TESTS
# ---------------------------------------------------------


def test_increasing_trend_direction():

    result = _build_result(
        create_output(),
        create_request(),
        create_context_id_map(),
    )

    trend = result.trends[0]

    assert trend.trend_direction == "Increasing"
    assert trend.total_mentions == 3


def test_weekly_counts_calculated_from_timestamps():

    result = _build_result(
        create_output(),
        create_request(),
        create_context_id_map(),
    )

    weekly_counts = result.trends[0].weekly_counts

    assert len(weekly_counts) == 2
    assert weekly_counts[0].mention_count == 1
    assert weekly_counts[1].mention_count == 2


def test_overlapping_context_references_do_not_duplicate_feedback():

    request = create_request()

    output = TrendAnalysisOutput(
        trends=[
            create_trend(
                "R1",
                "T1",
            )
        ],
        overall_summary="Checkout performance complaints increased.",
    )

    context_id_map = {
        "R1": ["FB-001"],
        "T1": ["FB-001", "FB-002"],
    }

    result = _build_result(
        output,
        request,
        context_id_map,
    )

    trend = result.trends[0]

    assert trend.feedback_ids == [
        "FB-001",
        "FB-002",
    ]

    assert trend.total_mentions == 2


# ---------------------------------------------------------
# CONTEXT REFERENCE VALIDATION TESTS
# ---------------------------------------------------------


def test_unknown_context_reference_rejected():

    request = create_request()

    output = TrendAnalysisOutput(
        trends=[
            create_trend(
                "R1",
                "R999",
            )
        ],
        overall_summary="Test summary.",
    )

    with pytest.raises(
        TrendAnalysisError,
        match="Unknown context references",
    ):

        _build_result(
            output,
            request,
            create_context_id_map(),
        )


def test_duplicate_context_references_within_trend_rejected():

    with pytest.raises(
        ValidationError,
        match="Duplicate context references inside a trend",
    ):

        create_trend(
            "R1",
            "R1",
        )


def test_feedback_not_belonging_to_a_trend_is_allowed():

    request = create_request()

    output = TrendAnalysisOutput(
        trends=[
            create_trend("R1")
        ],
        overall_summary=(
            "Only one recurring topic was identified."
        ),
    )

    result = _build_result(
        output,
        request,
        create_context_id_map(),
    )

    assert result.total_feedback_analyzed == 3
    assert result.total_trends_identified == 1
    assert result.trends[0].feedback_ids == ["FB-001"]


# ---------------------------------------------------------
# TIMESTAMP VALIDATION TEST
# ---------------------------------------------------------


def test_naive_timestamp_rejected():

    request = TrendAnalysisRequest(
        feedback=[
            TrendFeedbackItem(
                feedback_id="FB-001",
                source_channel="App Review",
                raw_text="Slow checkout.",
                timestamp=datetime(
                    2026, 10, 5, 10, 0
                ),
            ),
            TrendFeedbackItem(
                feedback_id="FB-002",
                source_channel="Support Ticket",
                raw_text="Checkout is slow.",
                timestamp=datetime(
                    2026, 10, 6, 10, 0
                ),
            ),
        ],
        theme_context=[],
        pain_point_context=[],
        feature_context=[],
    )

    output = TrendAnalysisOutput(
        trends=[],
        overall_summary="Test summary.",
    )

    with pytest.raises(TrendAnalysisError):

        _build_result(
            output,
            request,
            {},
        )


# ---------------------------------------------------------
# MOCKED AGENT EXECUTION TEST
# ---------------------------------------------------------


def test_agent_execution_with_mocked_crewai(monkeypatch):

    fake_output = create_output()

    # Mock Gemini configuration.
    monkeypatch.setattr(
        agent_module,
        "_create_llm",
        lambda: object(),
    )

    # Mock CrewAI Agent.
    monkeypatch.setattr(
        agent_module,
        "Agent",
        lambda **kwargs: object(),
    )

    # Mock CrewAI Task.
    monkeypatch.setattr(
        agent_module,
        "Task",
        lambda **kwargs: object(),
    )

    # Mock CrewAI Crew.
    class FakeCrew:

        def __init__(self, **kwargs):
            self.kwargs = kwargs

    monkeypatch.setattr(
        agent_module,
        "Crew",
        FakeCrew,
    )

    # Mock the shared token-tracking wrapper.
    def fake_kickoff_with_tracking(
        crew,
        agent_name,
        model=None,
        inputs=None,
    ):

        assert isinstance(crew, FakeCrew)
        assert agent_name == "trend_analysis"
        assert inputs is not None

        # Verify Agent 4 receives upstream contexts.
        assert "theme_context" in inputs
        assert "pain_point_context" in inputs
        assert "feature_context" in inputs
        assert "weekly_activity" in inputs
        assert "feedback_data" in inputs

        return SimpleNamespace(
            pydantic=fake_output
        )

    monkeypatch.setattr(
        agent_module,
        "kickoff_with_token_tracking",
        fake_kickoff_with_tracking,
    )

    # Execute Agent 4.
    request = create_request()

    result = agent_module.analyze_feedback_trends(
        request
    )

    # Verify the final result.
    assert result.total_feedback_analyzed == 3
    assert result.total_trends_identified == 1
    assert result.trends[0].topic == "Slow Checkout"
    assert result.trends[0].trend_direction == "Increasing"
