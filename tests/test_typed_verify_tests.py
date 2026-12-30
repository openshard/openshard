"""Typing ``openshard verify`` never clears a re-run held back over the tests.

The automatic re-run marks a change that weakened its own tests ``partial``.
A second run of the same edited tests, whoever starts it, says nothing new.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.history.receipt_card import NEEDS_REVIEW, verdict_of
from openshard.history.shard_contract import build_shard_receipt
from openshard.history.verification_truth import interpret_receipt
from openshard.verification.post_session import latest_for_entry, load_attestations

GOOD = "def total(n):\n    return n * 10 - (10 if n >= 10 else 0)\n"
BAD = "def total(n):\n    return n * 10\n"
KEPT = "from shop import total\n\n\ndef test_small():\n    assert total(1) == 10\n"
CATCHES = "\n\ndef test_discount():\n    assert total(20) == 190\n"
EDITED = CATCHES.replace("190", "200")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit(root: Path, code: str, tests: str) -> str:
    (root / "shop.py").write_text(code, encoding="utf-8")
    (root / "test_shop.py").write_text(tests, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "change")
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / ".openshard").mkdir(parents=True)
    _git(root, "init", "-q")
    (root / ".gitignore").write_text(".openshard/\n__pycache__/\n.pytest_cache/\n", encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\npythonpath = .\n", encoding="utf-8")
    monkeypatch.chdir(root)
    return root


def _record(root: Path, base: str, commits: list[str]) -> dict:
    """The stored entry of a session that began at *base* and made *commits*."""
    rid = "rcpt_" + "a" * 32
    entry = {"receipt_id": rid, "run_id": rid, "executor": "claude_code", "task": "change the discount",
             "timestamp": "2026-12-29T00:00:00Z", "git_head_commit_hash": base}
    if commits:
        entry["session_commits"] = {"source": "git_observed", "shas": commits, "truncated": False, "result": commits[-1]}
    (root / ".openshard" / "runs.jsonl").write_text(json.dumps(entry) + "\n", encoding="utf-8")
    return entry


def _verify(*args: str) -> str:
    result = CliRunner().invoke(cli, ["verify", *args])
    assert result.exit_code == 0, result.output
    return result.output


def _receipt(root: Path, entry: dict):
    post = latest_for_entry(entry, load_attestations(root / ".openshard", entry))
    return build_shard_receipt(entry, post_session_verification=post)


def _state(root: Path, entry: dict) -> str:
    return interpret_receipt(_receipt(root, entry)).state


@pytest.mark.parametrize(("tests", "said"), [
    pytest.param(KEPT, "weakened its own tests", id="deleted"),
    pytest.param(KEPT + EDITED, "tests as they were before the change fail", id="expectation-rewritten"),
])
def test_typing_verify_keeps_the_hold(repo, tests, said):
    base = _commit(repo, GOOD, KEPT + CATCHES)
    sha = _commit(repo, BAD, tests)
    entry = _record(repo, base, [sha])
    _verify("--commit", sha)
    assert _state(repo, entry) == "verified_partial"

    assert said in _verify()
    assert _state(repo, entry) == "verified_partial"
    assert verdict_of(_receipt(repo, entry)).label == NEEDS_REVIEW


def test_a_stray_file_or_uncommitted_work_is_no_way_round(repo):
    base = _commit(repo, GOOD, KEPT + CATCHES)
    entry = _record(repo, base, [])
    (repo / "shop.py").write_text(BAD, encoding="utf-8")
    (repo / "test_shop.py").write_text(KEPT, encoding="utf-8")
    _verify()
    assert _state(repo, entry) == "verified_partial"

    sha = _commit(repo, BAD, KEPT)
    entry = _record(repo, base, [sha])
    (repo / "note.txt").write_text("x", encoding="utf-8")
    _verify()
    assert _state(repo, entry) == "verified_partial"


def test_a_sound_change_still_verifies(repo):
    base = _commit(repo, GOOD, KEPT)
    sha = _commit(repo, GOOD + "\n", KEPT + CATCHES)
    entry = _record(repo, base, [sha])
    _verify()
    assert _state(repo, entry) == "verified_passed"


def test_someone_elses_commit_is_not_held_against_a_receipt_that_changed_nothing(repo):
    _commit(repo, GOOD, KEPT + CATCHES)
    theirs = _commit(repo, GOOD, KEPT)
    entry = _record(repo, theirs, [])
    _verify()
    assert _state(repo, entry) == "verified_passed"


def test_a_pass_recorded_by_an_older_version_does_not_clear_it_but_a_compared_one_does(repo):
    """0.6.3 wrote typed passes without looking at the tests; those lines are already on people's disks."""
    base = _commit(repo, GOOD, KEPT + CATCHES)
    sha = _commit(repo, GOOD, KEPT)
    entry = _record(repo, base, [sha])
    _verify("--commit", sha)
    held = load_attestations(repo / ".openshard", entry)
    old = json.loads(json.dumps(held[0]))
    for key in ("commit", "test_changes", "original_tests"):
        old.pop(key, None)
    old["attestation_id"] = "vat_" + "b" * 32
    old["verification"].update(status="passed", incomplete_reasons=[], complete=True)
    failed = json.loads(json.dumps(old))
    failed["verification"].update(status="failed", checks_passed=0, checks_failed=1)
    failed["verification"]["checks"][0].update(status="failed", exit_code=1)

    def state(*items: dict) -> str:
        post = latest_for_entry(entry, [*held, *items])
        return interpret_receipt(build_shard_receipt(entry, post_session_verification=post)).state

    assert state(old) == "verified_partial"
    receipt = build_shard_receipt(entry, post_session_verification=latest_for_entry(entry, [*held, old]))
    assert verdict_of(receipt).reason == "Checks passed · but this change weakened its own tests"
    assert state(failed) == "verified_failed"
    assert state(failed, old) == "verified_partial"
    assert state({**old, "tests_compared": True}) == "verified_passed"
    assert state({**old, "tests_compared": True, "original_tests": {"status": "not_run"}}) == "verified_partial"


@pytest.mark.parametrize("mode", ["typed", "commit", "json"])
@pytest.mark.parametrize("tests", [KEPT, KEPT + EDITED], ids=["deleted", "expectation-rewritten"])
def test_strict_never_exits_zero_on_a_held_back_result(repo, tests, mode):
    base = _commit(repo, GOOD, KEPT + CATCHES)
    sha = _commit(repo, BAD, tests)
    _record(repo, base, [sha])
    args = {"typed": [], "commit": ["--commit", sha], "json": ["--json"]}[mode]
    assert CliRunner().invoke(cli, ["verify", *args]).exit_code == 0
    result = CliRunner().invoke(cli, ["verify", "--strict", *args])
    assert result.exit_code == 2, result.output
    if mode == "json":
        assert json.loads(result.output)["exit_code"] == 2
    else:
        assert "Strict: not verified." in result.output


def test_strict_reads_the_receipt_when_the_newest_pass_never_compared_the_tests(repo, monkeypatch):
    from openshard.verification import checkout_tests

    base = _commit(repo, GOOD, KEPT + CATCHES)
    sha = _commit(repo, BAD, KEPT)
    entry = _record(repo, base, [sha])
    _verify("--commit", sha)
    monkeypatch.setattr(checkout_tests, "checkout_comparison", lambda *_a, **_k: {})
    assert CliRunner().invoke(cli, ["verify", "--strict"]).exit_code == 2
    assert _state(repo, entry) == "verified_partial"


def test_strict_does_not_take_cis_pass_for_a_held_back_commit(repo, monkeypatch):
    from openshard.verification import ci_evidence as ci

    base = _commit(repo, GOOD, KEPT + CATCHES)
    sha = _commit(repo, BAD, KEPT)
    entry = _record(repo, base, [sha])
    _verify("--commit", sha)
    runs = [{"name": "tests", "head_sha": sha, "status": "completed", "conclusion": "success",
             "started_at": "2026-12-30T00:00:00Z"}]
    monkeypatch.setattr(ci, "fetch_github_check_runs", lambda *_a, **_k: (runs, ""))
    monkeypatch.setattr(ci, "fetch_github_pr_head", lambda *_a, **_k: None)
    monkeypatch.setattr(ci, "fetch_ignored_check_names", lambda *_a, **_k: [])
    result = CliRunner().invoke(cli, ["verify", "--ci", "--strict"])
    assert result.exit_code == 2, result.output
    assert "still needs review" in result.output
    assert _state(repo, entry) == "verified_partial"


def test_strict_is_not_a_pass_when_nothing_ran(repo):
    base = _commit(repo, GOOD, KEPT)
    sha = _commit(repo, GOOD + "\n", KEPT)
    _record(repo, base, [sha])
    assert CliRunner().invoke(cli, ["verify", "--snapshot"]).exit_code == 0
    assert CliRunner().invoke(cli, ["verify", "--snapshot", "--strict"]).exit_code == 2


def test_strict_still_exits_zero_on_a_sound_change(repo):
    base = _commit(repo, GOOD, KEPT)
    sha = _commit(repo, GOOD + "\n", KEPT + CATCHES)
    _record(repo, base, [sha])
    for args in ([], ["--commit", sha], ["--json"]):
        result = CliRunner().invoke(cli, ["verify", "--strict", *args])
        assert result.exit_code == 0, result.output
