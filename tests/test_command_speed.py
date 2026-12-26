"""Everyday commands may not start doing more work as a history grows.

A time limit would depend on the machine, so this counts work instead: how many
JSON values a command parses, and how many function calls each extra Receipt
costs. Both come out the same on a slow machine as on a fast one.

If a command fails here, find what now reads or handles the whole history.
Raise a limit only when the extra work is meant, and say why in the pull request.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.history.shard_hash import compute_shard_hash

SMALL, LARGE = 100, 300
RECEIPT = "rcpt_" + "7".zfill(32)

# Commands that need a few Receipts: the most JSON values parsed, however long the history is.
FEW = {
    (): 5,
    ("last",): 3,
    ("verify", "--receipt", RECEIPT): 6,
    ("ci", "check"): 3,
    ("diff-last",): 3,
    ("usage", "show"): 3,
}

# Commands that read every Receipt: the most function calls each extra Receipt may cost.
# About one and a half times what each cost when this was written.
EVERY = {
    ("history",): 50,
    ("history", "--limit", "5"): 50,
    ("stats",): 2000,
    ("stats", "--limit", "5"): 200,
    ("context", "change m3"): 230,
    ("metrics",): 45,
    ("doctor",): 30,
}


def _record(n: int) -> dict:
    entry = {
        "shard_id": f"shard_{n:06d}", "receipt_id": f"rcpt_{n:032d}", "task_id": f"task-{n}", "run_id": f"r{n}",
        "timestamp": f"2026-12-{1 + n % 25:02d}T10:{n % 60:02d}:00Z", "task": f"change number {n}",
        "executor": "claude_code_hooks", "workflow": "external", "verification_passed": True,
        "files_detail": [{"path": f"src/m{n % 50}.py", "change_type": "update"}], "estimated_cost": 0.1,
    }
    entry["content_hash"] = compute_shard_hash(entry)
    return entry


@pytest.fixture(autouse=True)
def _quiet_machine(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("openshard.cli.ui.onboarding._should_run_onboarding", lambda: False)
    monkeypatch.setenv("OPENSHARD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OPENSHARD_CAPTURE_DISABLE", "1")


def _work(command: tuple[str, ...], receipts: int, folder: Path, monkeypatch) -> tuple[int, int]:
    """JSON values parsed and functions called by *command* on a history of *receipts*."""
    (folder / ".openshard").mkdir(parents=True)
    lines = [json.dumps(_record(n)) + "\n" for n in range(receipts)]
    (folder / ".openshard" / "runs.jsonl").write_bytes("".join(lines).encode("utf-8"))
    parsed = calls = 0
    loads = json.loads

    def counting_loads(*args, **kwargs):
        nonlocal parsed
        parsed += 1
        return loads(*args, **kwargs)

    def count_call(_frame, event, _arg) -> None:
        nonlocal calls
        calls += event in ("call", "c_call")

    with monkeypatch.context() as patch:
        patch.chdir(folder)
        patch.setattr(json, "loads", counting_loads)
        before = sys.getprofile()
        sys.setprofile(count_call)
        try:
            result = CliRunner().invoke(cli, list(command))
        finally:
            sys.setprofile(before)
    assert result.exit_code == 0, result.output
    return parsed, calls


@pytest.mark.parametrize(("command", "most"), FEW.items(), ids=[" ".join(c) or "home" for c in FEW])
def test_a_command_that_needs_a_few_receipts_parses_only_those(command, most, tmp_path, monkeypatch) -> None:
    parsed, _ = _work(command, LARGE, tmp_path, monkeypatch)
    assert parsed <= most


@pytest.mark.parametrize(("command", "most"), EVERY.items(), ids=[" ".join(c) or "home" for c in EVERY])
def test_each_extra_receipt_costs_no_more_than_it_did(command, most, tmp_path, monkeypatch) -> None:
    _work(command, 1, tmp_path / "first", monkeypatch)  # imports and caches a first run fills
    _, small = _work(command, SMALL, tmp_path / "small", monkeypatch)
    parsed, large = _work(command, LARGE, tmp_path / "large", monkeypatch)
    assert (large - small) / (LARGE - SMALL) <= most
    assert parsed <= LARGE + 10  # once each, not once per use
