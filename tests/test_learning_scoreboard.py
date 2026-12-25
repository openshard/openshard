"""Scoreboard and shadow picks: pairs not models, verified outcomes only, shadow never acts."""
from __future__ import annotations

import json
import math
import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count

import pytest
from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.history.verification import build_verification
from openshard.learning import scoreboard, shadow
from openshard.learning.scoreboard import (
    AGENT_NATIVE,
    AGENT_OPENSHARD_RUN,
    ALL_CLASSES,
    MIN_VERIFIED_FOR_RATE,
    agent_for,
    build_scoreboard,
    pair_observation,
)
from openshard.learning.shadow import (
    REASON_CHEAPER,
    REASON_DEFAULT_UNPROVEN,
    REASON_HIGHER_RATE,
    REASON_NO_HISTORY,
    REASON_NO_RIVAL,
    REASON_NO_VERIFIED,
    REASON_NOT_BETTER,
    pair_observations,
    pick_pair,
    replay,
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


# --- shadow picks ------------------------------------------------------------


def _pick(entries: list[dict], task: str = LAYOUT):
    return pick_pair(pair_observations(entries), category(task), NOW)


def test_no_history_means_no_pick():
    assert _pick([]).reason == REASON_NO_HISTORY
    assert _pick(history(CLAUDE, 6, days_ago=120)).pick is None  # nothing in the default window


def test_default_is_the_most_used_recent_pair_and_stays_without_verified_outcomes():
    entries = [receipt(CLAUDE, None) for _ in range(5)] + [receipt(CODEX, None) for _ in range(2)]
    pick = _pick(entries)
    assert (pick.default, pick.pick, pick.reason) == (CLAUDE, CLAUDE, REASON_NO_VERIFIED)


def test_agent_claims_never_cause_a_switch():
    entries = ([receipt(CLAUDE, "failed", source="agent_reported") for _ in range(8)]
               + [receipt(CODEX, "passed", source="agent_reported") for _ in range(7)])
    pick = _pick(entries)
    assert not pick.switched and pick.reason == REASON_NO_VERIFIED


def test_default_stays_when_it_or_the_rival_lacks_evidence():
    assert _pick(history(CLAUDE, 3) + history(CLAUDE, 4, days_ago=2, task=LOGIN)
                 + history(CODEX, 6)).reason == REASON_DEFAULT_UNPROVEN
    assert _pick(history(CLAUDE, 6) + history(CODEX, 3)).reason == REASON_NO_RIVAL


def test_switch_on_a_clearly_higher_first_attempt_pass_rate():
    pick = _pick(history(CLAUDE, 3, 4) + history(CODEX, 6, 0))
    assert (pick.pick, pick.reason) == (CODEX, REASON_HIGHER_RATE)
    assert pick.evidence["picked"]["verified"] == 6
    assert _pick(history(CLAUDE, 6, 1) + history(CODEX, 6, 0)).reason == REASON_NOT_BETTER  # 86% vs 100%


def test_switch_to_a_cheaper_pair_only_at_the_same_pass_rate_and_never_for_high_stakes():
    cheaper = history(CLAUDE, 7, cost=10.0) + history(CODEX, 6, cost=2.0)
    assert _pick(cheaper).reason == REASON_CHEAPER
    assert _pick(history(CLAUDE, 7, cost=10.0) + history(CODEX, 5, 1, cost=2.0)).reason == REASON_NOT_BETTER
    high = history(CLAUDE, 7, cost=10.0, task=LOGIN) + history(CODEX, 6, cost=2.0, task=LOGIN)
    kept = _pick(high, LOGIN)
    assert kept.high_stakes and kept.pick == CLAUDE and kept.reason == REASON_NOT_BETTER


def test_evidence_from_another_task_class_does_not_count():
    entries = history(CLAUDE, 7, task=LAYOUT) + history(CODEX, 6, 0, task=LOGIN) + history(CLAUDE, 2, 5, task=LOGIN)
    assert _pick(entries, LAYOUT).reason == REASON_NO_RIVAL


def test_replay_never_sees_the_receipt_it_is_picking_for():
    entries = [receipt(CLAUDE, "failed", days_ago=20 - i) for i in range(6)] + [
        receipt(CODEX, "passed", days_ago=10 - i) for i in range(6)] + [receipt(CLAUDE, "passed", days_ago=1)]
    report = replay(entries)
    assert report.steps[0].pick.reason == REASON_NO_HISTORY
    assert not any(s.pick.switched for s in report.steps[:11])  # Codex has under 5 verified outcomes until then
    assert report.steps[11].pick.switched and report.steps[11].agreed is True  # five Codex passes are now behind it
    last = report.steps[-1]  # six uses each: Codex, used most recently, is now the default
    assert last.pick.pick == CODEX and not last.pick.switched
    assert last.agreed is False and last.verified_success is True
    summary = report.to_dict()
    assert summary["mode"] == "shadow" and summary["switches"] == 1 and summary["receipts"] == 13


def _awkward_history(seed: int, n: int = 160) -> list[dict]:
    """Ties, window edges, missing, bad and out-of-order dates, repeated ids, odd costs and classes."""
    rng = random.Random(seed)
    pairs = [CLAUDE, CODEX, ("claude_code", "gpt-6.1-sol"), ("opencode", "unknown")]
    days = [90 - rng.choice((0, 0, 1, 15, 30)) for _ in range(6)] + [40, 30, 10, 0]
    # One unknown cost hides a pair's cost for good, so every third history knows them
    # all and rarely fails: pairs then differ by cost, not by pass rate.
    level = seed % 3 == 0
    odd_costs = (0.5, 2.0) if level else (None, 0.0, 0.5)
    outcomes = ("passed",) * 30 + ("failed", None) if level else ("passed", "passed", "failed", None)
    entries: list[dict] = []
    for _ in range(n):
        pair = rng.choice(pairs)
        entry = receipt(
            pair, rng.choice(outcomes),
            source=rng.choice(("directly_observed", "directly_observed", "agent_reported")),
            cost=rng.choice(odd_costs) if rng.random() < 0.1 else rng.random() * (0.2 if pair == CODEX else 1),
            days_ago=rng.choice(days) + rng.choice((0, 0, 1, -1)) / 86400,
            task=rng.choice((LAYOUT, LOGIN)), retried=rng.random() < (0.02 if level else 0.2),
        )
        if rng.random() < 0.08:
            entry["timestamp"] = rng.choice((None, "garbage", "", "2026-11-01T09:00:00+05:30"))
        if rng.random() < 0.3:
            entry["routing_provenance"] = {"context": {"task_category": rng.choice((ALL_CLASSES, "auth", "odd"))}}
        if entries and rng.random() < 0.05:
            entry["receipt_id"] = rng.choice(entries)["receipt_id"]
        entries.append(entry)
    return entries


@pytest.mark.parametrize("sort", [True, False])
@pytest.mark.parametrize("seed", range(12))
def test_replay_makes_the_same_pick_as_pick_pair_at_every_step(seed, sort):
    entries = _awkward_history(seed)
    if sort:  # long runs in time order, as real files are
        entries.sort(key=lambda e: e["timestamp"] or "")
    observations = pair_observations(entries)
    steps = replay(entries).steps
    assert [s.receipt_id for s in steps] == [o.receipt_id for o in observations]
    for i, (o, step) in enumerate(zip(observations, steps, strict=True)):
        assert step.pick == pick_pair(observations[:i], o.task_category, o.timestamp), i


@pytest.mark.parametrize("seed", range(4))
def test_running_picks_match_pick_pair_when_a_cost_is_not_a_number(seed):
    # Receipts never yield a NaN cost, so it is put on the observations themselves.
    observations = [replace(o, cost_usd=math.nan) if i % 23 == 0 else o
                    for i, o in enumerate(pair_observations(_awkward_history(seed)))]
    prior = shadow._RunningPrior()
    for i, o in enumerate(observations):
        # repr, because NaN never equals itself
        assert (repr(prior.pick(o.task_category, o.timestamp))
                == repr(pick_pair(observations[:i], o.task_category, o.timestamp))), i
        prior.add(o)


def test_the_awkward_histories_reach_every_reason():
    reached = {reason for seed in range(12) for reason in replay(_awkward_history(seed)).reasons}
    assert reached == {REASON_CHEAPER, REASON_DEFAULT_UNPROVEN, REASON_HIGHER_RATE, REASON_NOT_BETTER,
                       REASON_NO_HISTORY, REASON_NO_RIVAL, REASON_NO_VERIFIED}


def test_a_full_tie_goes_to_the_pair_the_window_saw_first():
    # Codex was used first overall, but that use has left the window by the last task.
    entries = [receipt(CODEX, days_ago=40), receipt(CLAUDE, days_ago=5), receipt(CODEX, days_ago=5), receipt(days_ago=1)]
    assert replay(entries).steps[-1].pick.default == CLAUDE


def test_a_use_exactly_thirty_days_old_is_still_in_the_window():
    assert replay([receipt(CODEX, days_ago=31), receipt(days_ago=1)]).steps[-1].pick.default == CODEX
    late = replay([receipt(CODEX, days_ago=31 + 1 / 86400), receipt(days_ago=1)])
    assert late.steps[-1].pick.reason == REASON_NO_HISTORY


def test_replay_counts_each_receipt_once(monkeypatch):
    counted: list[str] = []
    add = scoreboard.PairRow.add
    monkeypatch.setattr(scoreboard.PairRow, "add", lambda row, o: (counted.append(o.receipt_id), add(row, o))[1])
    replay(history(CLAUDE, 30) + history(CODEX, 30))
    assert len(counted) == 2 * 60  # its ``all`` row and its task-class row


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


def test_cli_shadow_reports_picks_and_changes_nothing(tmp_path):
    entries = history(CLAUDE, 2, 5, days_ago=5) + history(CODEX, 6, 0, days_ago=3) + [receipt(CLAUDE, None)]
    path = _write(tmp_path, "runs.jsonl", entries)
    before = (tmp_path / "runs.jsonl").read_bytes()
    out = CliRunner().invoke(cli, ["learn", "shadow", "--runs", path])
    assert out.exit_code == 0, out.output
    assert "nothing was changed" in out.output and "would switch: higher first-attempt pass rate" in out.output
    assert "pick   codex · gpt-6.1-sol" in out.output
    assert (tmp_path / "runs.jsonl").read_bytes() == before
