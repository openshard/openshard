"""Scoreboard: pairs not models, verified outcomes kept apart from agent claims."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from itertools import count

from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.history.verification import build_verification
from openshard.learning.scoreboard import (
    AGENT_NATIVE,
    AGENT_OPENSHARD_RUN,
    ALL_CLASSES,
    MIN_VERIFIED_FOR_RATE,
    agent_for,
    build_scoreboard,
    pair_observation,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
LAYOUT = "Fix responsive dashboard layout"  # task class: visual
LOGIN = "Fix login bug in the auth token check"  # task class: security
CLAUDE = ("claude_code", "claude-opus-5-5")
CODEX = ("codex", "gpt-6.1-sol")
_seq = count(1)


def receipt(
    pair: tuple[str, str] = CLAUDE,
    outcome: str | None = "passed",
    *,
    source: str = "directly_observed",
    cost: float | None = 1.0,
    days_ago: float = 1,
    task: str = LAYOUT,
    retried: bool = False,
    session: str | None = None,
    repo: str = "github.com/acme/shop",
) -> dict:
    """A capture Receipt. *outcome* is ``passed`` / ``failed`` / None (no check observed)."""
    n = next(_seq)
    agent, model = pair
    entry: dict = {
        "schema_version": "1.2",
        "timestamp": (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "receipt_id": f"rcpt-{n:04d}",
        "task": task,
        "execution_model": model,
        "executor": f"{agent}_hooks",
        "capture": {"agent": agent, "session_id": session or f"session-{n}"},
        "repo_identity": repo,
        "retry_triggered": retried,
    }
    if cost is not None:
        entry["estimated_cost"] = cost
    if outcome:
        mode = "agent_claim" if source == "agent_reported" else "openshard_executed"
        entry["verification"] = build_verification(
            source=source, observation_mode=mode,
            checks=[{"name": "tests", "status": outcome, "kind": "test"}],
            status=outcome, checks_attempted=1,
            checks_passed=int(outcome == "passed"), checks_failed=int(outcome == "failed"),
        )
    return entry


def history(pair, passed: int, failed: int = 0, **kw) -> list[dict]:
    return ([receipt(pair, "passed", **kw) for _ in range(passed)]
            + [receipt(pair, "failed", **kw) for _ in range(failed)])


def category(task: str) -> str:
    obs = pair_observation(receipt(task=task))
    assert obs is not None and obs.task_category
    return obs.task_category


# --- scoreboard --------------------------------------------------------------


def test_agent_comes_from_the_receipt_not_the_model():
    assert agent_for({"capture": {"agent": "claude_code"}}) == "claude_code"
    assert agent_for({"executor": "codex_hooks"}) == "codex"
    assert agent_for({"executor": "osn_loop"}) == AGENT_NATIVE
    assert agent_for({"execution_model": "z-ai/glm-5.1"}) == AGENT_OPENSHARD_RUN


def test_same_model_under_two_agents_is_two_rows():
    same_model = "claude-opus-5-5"
    board = build_scoreboard(history(("claude_code", same_model), 2) + history(("hermes", same_model), 3))
    assert board.row("claude_code", same_model).receipts == 2
    assert board.row("hermes", same_model).receipts == 3


def test_agent_claims_are_counted_but_never_verified():
    entries = (history(CLAUDE, 2) + [receipt(CLAUDE, "passed", source="agent_reported") for _ in range(4)]
               + [receipt(CLAUDE, None) for _ in range(3)])
    board = build_scoreboard(entries)
    row = board.row(*CLAUDE)
    assert (row.verified_passed, row.claimed_passed, row.unchecked) == (2, 4, 3)
    assert row.first_attempt_pass_rate is None  # two verified outcomes are not a rate
    assert (board.receipts_with_verified_outcome, board.receipts_claimed_only, board.receipts_unchecked) == (2, 4, 3)


def test_rate_needs_enough_verified_outcomes_and_a_retry_is_not_first_attempt():
    entries = history(CLAUDE, MIN_VERIFIED_FOR_RATE - 1) + [receipt(CLAUDE, "passed", retried=True)]
    row = build_scoreboard(entries).row(*CLAUDE)
    assert row.verified == MIN_VERIFIED_FOR_RATE
    assert row.verified_pass_rate == 1.0
    assert row.first_attempt_pass_rate == 0.8


def test_cost_per_verified_success_counts_failed_spend_and_refuses_unknown_cost():
    row = build_scoreboard(history(CLAUDE, 3, cost=2.0) + history(CLAUDE, 1, 0, cost=2.0)
                           + [receipt(CLAUDE, "failed", cost=4.0)]).row(*CLAUDE)
    assert row.cost_per_verified_success_usd == 3.0  # $12 spent, 4 verified passes
    missing = build_scoreboard(history(CLAUDE, 4, cost=2.0) + [receipt(CLAUDE, "passed", cost=None)]).row(*CLAUDE)
    assert missing.cost_per_verified_success_usd is None
    assert missing.cost_basis == "some_costs_unknown"
    assert missing.cost_total_usd == 8.0 and missing.cost_known == 4


def test_rows_split_by_task_class_and_since_filters_old_receipts():
    entries = history(CLAUDE, 2, task=LAYOUT) + history(CLAUDE, 1, task=LOGIN) + history(CLAUDE, 1, days_ago=90)
    board = build_scoreboard(entries, now=NOW)
    assert board.row(*CLAUDE, ALL_CLASSES).receipts == 4
    assert board.row(*CLAUDE, category(LOGIN)).receipts == 1
    assert build_scoreboard(entries, now=NOW, since_days=30).receipts == 3


def test_session_costed_in_two_repositories_is_flagged():
    entries = [receipt(session="s-1", repo="github.com/acme/shop"),
               receipt(session="s-1", repo="github.com/acme/api"),
               receipt(session="s-2")]
    assert build_scoreboard(entries).sessions_costed_in_several_repos == 1


# --- CLI ---------------------------------------------------------------------


def _write(tmp_path, name: str, entries: list[dict]) -> str:
    path = tmp_path / name
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return str(path)


def test_cli_scoreboard_reads_several_files_and_is_honest_about_thin_evidence(tmp_path):
    a = _write(tmp_path, "a.jsonl", history(CLAUDE, 6, cost=2.0))
    b = _write(tmp_path, "b.jsonl", [receipt(CODEX, None, cost=None) for _ in range(3)])
    out = CliRunner().invoke(cli, ["learn", "scoreboard", "--runs", a, "--runs", b])
    assert out.exit_code == 0, out.output
    assert "9 · 6 with a verified outcome" in out.output
    assert "First-attempt pass 100% of 6 verified" in out.output
    assert "Cost per verified success $2.00" in out.output
    assert "needs 5 verified outcomes, has 0" in out.output
    assert "Cost unknown" in out.output
    data = json.loads(CliRunner().invoke(cli, ["learn", "scoreboard", "--runs", a, "--runs", b, "--json"]).output)
    assert data["receipts"] == 9 and {r["agent"] for r in data["rows"]} == {"claude_code", "codex"}
