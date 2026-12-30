"""Parallel writing workers: decomposition, topology decision, scoped authority, synthesis, Receipt evidence."""
from __future__ import annotations

import json
import sys

import pytest

from openshard.history.receipt_evidence import (
    economics_block,
    synthesis_block,
    topology_block,
    workers_block,
)

PY = sys.executable
CHECK = [PY, "-c",
         "import sys; sys.exit(0 if open('src/a.txt').read()=='A' and open('src/b.txt').read()=='B' else 1)"]
TASK = "make src/a.txt contain A and src/b.txt contain B"


def _turn(*actions, note=""):
    return json.dumps({"actions": list(actions), "note": note})


def _a(kind, **kw):
    return {"kind": kind, "intent": kw.pop("intent", f"{kind} step"), **kw}


def _subtask(sid, path, **kw):
    return {"id": sid, "objective": f"write {path}", "allowed_write_paths": [path], "parallel_safe": True,
            "required": True, **kw}


PLAN = {"summary": "two independent files", "files": ["src/a.txt", "src/b.txt"], "steps": ["write both"],
        "verification": ["the check exits 0"], "simple": False,
        "subtasks": [_subtask("a", "src/a.txt"), _subtask("b", "src/b.txt", preferred_capability="deep_reasoning")]}




@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "src").mkdir(parents=True)
    (r / "src" / "a.txt").write_bytes(b"old")
    (r / "src" / "b.txt").write_bytes(b"old")
    (r / "README.md").write_bytes(b"# demo\n")
    return r














class TestReceiptProjection:
    def test_blocks_keep_counts_and_decisions_but_never_paths(self):
        topo = topology_block({"topology_requested": "auto", "topology_selected": "parallel_subtasks",
                               "topology_reason": "independent_subtasks_with_disjoint_scopes", "worker_count": 2,
                               "distinct_models": 2, "expected_extra_cost_usd": 0.02, "actual_extra_cost_usd": 0.004})
        assert topo["selected"] == "parallel_subtasks" and topo["worker_count"] == 2
        assert topology_block({"topology_selected": "made_up"})["selected"] is None
        workers = workers_block([{
            "worker_id": "worker-1", "subtask_id": "a", "status": "changed", "model": "fast/m",
            "changed_files": ["src/secret/a.txt"], "blocked": [], "turns": 1, "calls": 1, "cost_usd": 0.002,
            "cost_source": "provider_reported", "verification": {"status": "failed"}, "sandbox_path": "C:/tmp/x",
        }])
        assert workers[0]["files_changed"] == 1 and workers[0]["own_copy_verification"] == "failed"
        assert "secret" not in json.dumps(workers) and "sandbox_path" not in workers[0]
        synth = synthesis_block({"applied": ["src/a.txt"], "conflicts": [{"path": "x"}], "rejected": [],
                                 "workers_accepted": ["worker-1"], "workers_rejected": [], "missing_required": [],
                                 "resolution": "executor_turns"})
        assert synth == {"applied_count": 1, "conflict_count": 1, "rejected_count": 0, "workers_accepted": 1,
                         "workers_rejected": 0, "missing_required": 0, "resolution": "executor_turns"}
        assert "src/a.txt" not in json.dumps(synth)
        econ = economics_block({"total_cost_usd": 0.006, "cost_complete": True, "model_calls": 3, "verified": True,
                                "cost_per_verified_success": 0.006, "by_role": {"planner": 0.002, "worker": None},
                                "by_worker": {"worker-1": 0.002}, "by_attempt": {"1": 0.006}})
        assert econ["cost_per_verified_success"] == 0.006 and econ["by_role"]["worker"] is None
        assert topology_block(None) is None and workers_block([]) is None and economics_block({}) is None
