"""Bounded parallel read-only exploration for the planner.

Workers are real read-only agent turns on the isolated copy (the harness
refuses writes), they run concurrently up to a small cap, their answers reach
the planner as observations, their usage and cost are recorded per worker,
and the planner stays the single reasoning owner. The only fake is the model.
"""
from __future__ import annotations

import json

import pytest

from openshard.history import receipt_evidence as ev

TASK = "add a batch helper next to the existing slug helper"




def _answer(*findings, sources=()):
    return json.dumps({"findings": list(findings), "sources": list(sources)})


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "src").mkdir(parents=True)
    (r / "src" / "slug.py").write_text("def slugify(t): return t\n")
    (r / "tests").mkdir()
    (r / "tests" / "test_slug.py").write_text("from src.slug import slugify\n")
    return r








class TestReceiptSurfaces:
    def test_local_projection_and_receipt_show_explorers_without_findings_text(self):
        record = {
            "osn_loop": {"mode": "turns", "roles": {"planner": {
                "status": "ran", "model": "plan/m", "calls": 2, "turns": 2, "cost_usd": 0.002,
                "cost_source": "provider_reported",
                "explorers": [{"index": 0, "role": "explorer", "question": "where is secret config", "status": "answered",
                               "model": "fast/m", "turns": 1, "calls": 1, "findings_count": 2,
                               "sources": ["a.py", "b.py"], "cost_usd": 0.001, "cost_source": "provider_reported",
                               "duration_ms": 120, "prompt_tokens": 40, "completion_tokens": 10}]}}},
        }
        block = ev.agent_loop_block(record)
        ex = block["roles"]["planner"]["explorers"][0]
        assert ex["status"] == "answered" and ex["sources_count"] == 2 and ex["findings_count"] == 2
        assert "question" not in ex and "a.py" not in json.dumps(block)
        from openshard.history.shard_contract import build_shard_receipt, render_full_shard_receipt

        entry = {"receipt_id": "rcpt_" + "1" * 32, "timestamp": "2026-10-07T05:00:00Z", "task": "t",
                 "executor": "osn_loop", "schema_version": "1.2", **record}
        text = render_full_shard_receipt(build_shard_receipt(entry, index=0))
        assert "explorer 1" in text and "answered" in text and "2 findings" in text and "$0.0010" in text
