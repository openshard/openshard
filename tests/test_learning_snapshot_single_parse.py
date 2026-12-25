"""Building a learning snapshot parses each Receipt once, with the same result as parsing it twice."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from openshard.learning import snapshot as snap
from openshard.routing.adaptive import history_evidence

NOW = datetime(2026, 9, 20, tzinfo=UTC)


def _lines(count: int) -> list[str]:
    out = []
    for i in range(count):
        verified = {"attempted": True, "passed": i % 3 != 0}
        out.append(json.dumps({
            "timestamp": f"2026-09-{i % 19 + 1:02d}T10:00:00Z", "run_id": f"r{i}", "task": "fix the parser",
            "execution_model": f"model-{i % 2}", "workflow": "osn_loop", "osn_loop": {"enabled": True},
            "verification_attempted": verified["attempted"], "verification_passed": verified["passed"],
            "estimated_cost": 0.01 * i,
        }) + "\n")
    return [*out, "\n", "not json\n", "[1, 2]\n"]


def _build(lines: list[str]) -> dict:
    return snap.build_snapshot(lines, repo="shop", harness="osn_loop", now=NOW)


def test_a_history_within_both_limits_is_parsed_once(monkeypatch):
    lines = _lines(12)
    parsed: list[str] = []
    real = json.loads
    monkeypatch.setattr(json, "loads", lambda text, *a, **kw: parsed.append(text) or real(text, *a, **kw))
    _build(lines)
    texts = [line.strip() for line in lines if line.strip()]
    assert sorted(t for t in parsed if t in texts) == sorted(texts)


@pytest.mark.parametrize("limit", [5, 15, 5000])
def test_routing_history_is_what_the_live_reader_derives(monkeypatch, limit):
    """Below, at and above the limits: the first lines, exactly as ``load_history_evidence`` reads them."""
    monkeypatch.setattr(snap, "MAX_ROUTING_ENTRIES", limit)
    monkeypatch.setattr(history_evidence, "MAX_ENTRIES_SCANNED", limit)
    lines = _lines(12)
    live = history_evidence.history_evidence_from_lines(lines, harness="osn_loop")
    assert live.entries_scanned == min(limit, 12)
    assert _build(lines)["routing"]["broad"] == snap._history_to_dict(live)
