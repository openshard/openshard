from __future__ import annotations

from openshard.tui.plan_mode import answer_plan_mode


def test_plan_header_present():
    assert "PLAN" in answer_plan_mode("refactor auth")


def test_plan_goal_section():
    result = answer_plan_mode("refactor auth")
    assert "Goal" in result
    assert "refactor auth" in result


def test_plan_suggested_approach():
    assert "Suggested approach" in answer_plan_mode("refactor auth")


def test_plan_risk_notes():
    assert "Risk notes" in answer_plan_mode("refactor auth")


def test_plan_next_step():
    assert "Next step" in answer_plan_mode("refactor auth")


def test_local_plan_only_disclaimer():
    result = answer_plan_mode("refactor auth")
    assert "No repo scan" in result
    assert "no provider call" in result
    assert "no files changed" in result


def test_empty_task_returns_usage_hint():
    result = answer_plan_mode("")
    assert "/plan" in result
    assert not result.startswith("PLAN\n")
