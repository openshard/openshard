"""Approving the commands must not clear a change that switched a test off."""

from __future__ import annotations

import subprocess
from pathlib import Path

from openshard.history.receipt_card import NEEDS_REVIEW, verdict_of
from openshard.history.shard_contract import build_shard_receipt
from openshard.verification.commit_run import verify_commit
from openshard.verification.post_session import latest_for_entry, load_attestations

TEST = "import pytest\nfrom billing import charge\n\n\ndef test_round():\n    assert charge(9.9) == 9\n"
SKIPPED = TEST.replace("def test_round", "@pytest.mark.skip\ndef test_round") + (
    "\n\ndef test_easy():\n    assert charge(1) == 1\n")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=repo,
                          check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "change")
    return _git(repo, "rev-parse", "HEAD")


def test_a_skipped_test_still_needs_review_after_the_commands_are_approved(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    base = _commit(repo, {
        "pyproject.toml": '[project]\nname = "x"\n', "conftest.py": "", "tests/test_billing.py": TEST,
        "billing.py": "def charge(x):\n    return int(x)\n",
        ".gitignore": ".openshard/\n__pycache__/\n.pytest_cache/\n",
    })
    change = {"billing.py": "def charge(x):\n    return int(float(x))\n", "tests/test_billing.py": SKIPPED}
    head = _commit(repo, change)
    entry = {"receipt_id": "rcpt_" + "a" * 32, "task": "x", "timestamp": "2026-12-22T00:00:00Z",
             "executor": "claude_code", "files_updated": len(change),
             "files_detail": [{"path": p, "change_type": "update"} for p in change]}

    verify_commit(repo, repo / ".openshard", entry, head, config={}, base=base, approve=True, unattended=False,
                  timeout=120, stream=False)

    latest = latest_for_entry(entry, load_attestations(repo / ".openshard"))
    receipt = build_shard_receipt(entry, index=0, post_session_verification=latest)
    receipt.recorded_evidence = {**(receipt.recorded_evidence or {}), "commit": head}
    receipt.capture_completeness = {"status": "complete"}
    assert verdict_of(receipt).label == NEEDS_REVIEW
