from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from openshard.history.shard_contract import build_shard_receipt, render_compact_shard_receipt

PY = sys.executable
CHECK = [PY, "-c", "import sys; sys.exit(0 if open('out.txt').read()=='ok' else 1)"]




def _writes(path, content):
    return json.dumps({"writes": [{"path": path, "content": content}]})


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    (r / "out.txt").write_text("bad")
    return r
















def _git_repo(tmp_path: Path) -> Path:
    r = tmp_path / "proj"
    r.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=r, check=True)
    (r / "out.txt").write_text("bad")
    return r






def _spelled_with_escapes(record: dict) -> str:
    """*record* as JSON with every character of its shard_id written as an escape."""
    plain = record["shard_id"]
    return json.dumps(record).replace(plain, "".join(f"\\u{ord(c):04X}" for c in plain))


def _id_by_parsing_every_line(timestamp: str, lines: list[str]) -> str:
    taken = set()
    for raw in lines:
        try:
            parsed = json.loads(raw)
        except ValueError:
            continue
        if isinstance(parsed, dict) and isinstance(parsed.get("shard_id"), str):
            taken.add(parsed["shard_id"])
    n = len(lines) + 1
    while (candidate := f"shard-{timestamp[:10].replace('-', '')}-{n:04d}") in taken:
        n += 1
    return candidate


























def _two_writes(*pairs):
    return json.dumps({"writes": [{"path": p, "content": c} for p, c in pairs]})


class TestFileEffects:
    """The receipt's file counts and change types come from what OpenShard applied."""






    def test_older_record_that_listed_files_with_zero_counts_reports_them(self):
        old = {"executor": "osn_loop", "files_created": 0, "files_updated": 0, "files_deleted": 0,
               "files_detail": [{"path": "calc.py", "change_type": "update"}],
               "receipt_id": "rcpt_" + "b2" * 16, "timestamp": "2026-09-26T13:31:47Z", "shard_id": "shard-20260926-0002"}
        assert build_shard_receipt(old, index=0).files_changed == 1

    def test_a_record_with_no_files_still_reports_zero(self):
        empty = {"executor": "osn_loop", "files_created": 0, "files_updated": 0, "files_deleted": 0,
                 "files_detail": [], "receipt_id": "rcpt_" + "b3" * 16, "timestamp": "2026-09-26T13:31:47Z",
                 "shard_id": "shard-20260926-0003"}
        assert build_shard_receipt(empty, index=0).files_changed == 0










def test_osn_routing_receipt_is_a_five_second_summary():
    entry = {
        "schema_version": "1.2",
        "timestamp": "2026-09-28T23:02:06Z",
        "task": "Fix the failing tests in this repository.",
        "task_title": "Fix the failing tests",
        "executor": "osn_loop",
        "workflow": "osn_loop",
        "execution_model": "deepseek/deepseek-v4.1-flash",
        "duration_seconds": 287.9,
        "retry_triggered": False,
        "verification_attempted": False,
        "verification_passed": None,
        "verification": {
            "source": None, "observation_mode": "none", "status": "not_run",
            "checks": [], "reason": "verification did not run (provider_error)",
        },
        "files_created": 0,
        "files_updated": 0,
        "files_deleted": 0,
        "files_detail": [],
        "estimated_cost": 0.0069,
        "prompt_tokens": 1200,
        "completion_tokens": 300,
        "tokens_provenance": "provider_reported",
        "summary": "Provider failed before verification; repository unchanged.",
        "error_class": "provider_error",
        "repo_name": "openshard-demo-routing",
        "git_branch": "main",
        "owner": "Michael Obasa",
        "write_path": "sandbox",
        "sandbox": {"sandbox_enabled": True, "sandbox_type": "isolated_copy"},
        "shard_id": "shard-20260928-0001",
        "receipt_id": "rcpt_fd40acf779b54cebb5f4f233e7226fc4",
        "adaptive_routing": {
            "capability": "adaptive_routing",
            "record_mode": "applied",
            "applied": True,
            "selected_model": "deepseek/deepseek-v4.1-flash",
            "routing_class": "routine_coding",
            "escalation_ladder": ["anthropic/claude-opus-5.5"],
            "ladder_source": "recovery_plan",
            "policy": {"name": "deterministic_trajectory_v2", "version": "1"},
        },
        "supervisor_routing": {
            "capability": "supervisor_routing",
            "record_mode": "applied",
            "boundary": "observed_verification_failure",
            "decisions": [],
        },
        "osn_loop": {
            "status": "error",
            "stop_reason": "provider_error",
            "verification_state": "not_run",
            "attempts": [{"n": 1, "proposed": [], "applied": [], "blocked": []}],
            "evidence": {
                "actions": "agent_declared",
                "policy_and_file_effects": "openshard_observed",
                "verification": "openshard_observed",
            },
        },
    }

    out = render_compact_shard_receipt(build_shard_receipt(entry, index=0))

    assert "OPENSHARD · ROUTING RECEIPT" in out
    assert "SHARD #0001" in out
    assert "RECEIPT #FD40ACF779B5" in out
    assert "rcpt_" not in out
    assert "Openshard Native (OSN)" in out
    assert "openshard-demo-routing" in out and "main" in out and "Michael Obasa" in out
    assert "DeepSeek V4.1 Flash" in out
    assert "Claude Opus 5.5" in out and "not used" in out
    assert "provider failed before verification" in out.lower()
    assert "Files modified" in out and "0" in out
    assert "Run cost · recorded" in out and "$0.0069" in out
    assert "PROVIDER ERROR" in out
