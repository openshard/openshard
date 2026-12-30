"""Durable OSN run state: checkpoints at every loop boundary, and a resume that is safe or refused."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from openshard.history.receipt_evidence import resumed_block

PY = sys.executable
CHECK = [PY, "-c", "import sys; sys.exit(0 if open('out.txt').read()=='ok' else 1)"]
TASK = "make out.txt contain ok"


def _turn(*actions, note=""):
    return json.dumps({"actions": list(actions), "note": note})


def _a(kind, **kw):
    return {"kind": kind, "intent": kw.pop("intent", f"{kind} step"), **kw}




@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    (r / "out.txt").write_bytes(b"bad")
    (r / "README.md").write_bytes(b"# demo\n")
    return r


def _git_repo(tmp_path: Path) -> Path:
    r = tmp_path / "proj"
    r.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=r, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init"],
                   cwd=r, check=True)
    (r / "out.txt").write_text("bad")
    return r








def test_resumed_block_projects_counts_only():
    block = resumed_block({"attempts_restored": 1, "plan_restored": True, "files_restored": 2,
                           "checkpoint_phase": "attempt_done", "interrupted": {"reason": "keyboard_interrupt"},
                           "prior_model_calls": 3, "prior_cost_usd": 0.01, "unsaved_progress_discarded": True,
                           "times_resumed": 1, "evidence": "checkpoint_recorded_by_openshard",
                           "original_routing": {"secret": "C:/path"}})
    assert block["interrupted_reason"] == "keyboard_interrupt" and block["prior_cost_usd"] == 0.01
    assert "original_routing" not in block and "C:/path" not in json.dumps(block)
    assert resumed_block(None) is None
