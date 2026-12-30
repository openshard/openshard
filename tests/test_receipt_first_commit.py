"""Changed files on a Receipt from a repository that had no commits when the session began.

There is no start commit to compare with, but what was committed then is known: nothing. So git
still lists the session's files. When git really cannot list them, the count is unknown, never 0.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import jsonschema
import pytest

from openshard.adapters import claude_code_import
from openshard.adapters.claude_git_outcome import FILES_GIT_UNAVAILABLE
from openshard.history.receipt_render import changed_display
from openshard.history.shard_contract import build_shard_receipt
from openshard.history.views import receipt_to_dict
from openshard.sync.envelope import receipt_payload
from tests.test_receipt_branch_switch import _bash, _finish, _git, _paths, _run


@pytest.fixture
def new_repo(tmp_path: Path) -> Path:
    path = tmp_path / "new repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    return path


def _start(repo: Path) -> None:
    _run(repo, "SessionStart", source="startup")
    _run(repo, "UserPromptSubmit", prompt="Make hello.txt")


def _make_hello(repo: Path, *, commit: bool) -> None:
    (repo / "hello.txt").write_text("hello\nworld\n", encoding="utf-8")
    _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "printf hello > hello.txt"})
    if commit:
        _git(repo, "add", "hello.txt")
        _bash(repo, "git commit -m first", "commit", "-q", "-m", "first")


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("commit", [False, True])
def test_the_file_the_agent_made_is_counted(new_repo, commit, existing):
    if existing:
        (new_repo / "old.txt").write_text("mine\n", encoding="utf-8")
    _start(new_repo)
    _make_hello(new_repo, commit=commit)
    entry = _finish(new_repo)
    receipt = build_shard_receipt(entry)
    assert receipt.files_changed == 1
    assert "hello.txt" in _paths(entry)
    # What was there before the session is listed as such, never counted.
    assert [f["path"] for f in receipt.files_excluded] == (["old.txt"] if existing else [])
    assert "git_files_unknown_reason" not in entry["capture"]
    assert receipt_payload(entry, 0)["files_changed"] == 1


def test_the_first_commit_and_its_lines_belong_to_the_session(new_repo):
    _start(new_repo)
    _make_hello(new_repo, commit=True)
    entry = _finish(new_repo)
    assert entry["session_commits"]["shas"] == [_git(new_repo, "rev-parse", "HEAD")]
    assert (entry["lines_added"], entry["lines_removed"]) == (2, 0)


def test_a_repository_that_uses_sha256(tmp_path):
    repo = tmp_path / "sha256"
    repo.mkdir()
    try:
        _git(repo, "init", "-q", "-b", "main", "--object-format=sha256")
    except subprocess.CalledProcessError:
        pytest.skip("this git cannot make a sha256 repository")
    _start(repo)
    _make_hello(repo, commit=True)
    assert build_shard_receipt(_finish(repo)).files_changed == 1


def test_a_start_git_cannot_prove_is_not_treated_as_empty(new_repo):
    _start(new_repo)
    _git(new_repo, "config", "core.logAllRefUpdates", "false")
    _make_hello(new_repo, commit=True)
    log = new_repo / ".git" / "logs" / "HEAD"
    if log.exists():
        log.unlink()  # nothing says the first commit was made during the session
    entry = _finish(new_repo)
    assert entry["lines_added"] is None
    assert not (entry.get("session_commits") or {}).get("shas")


def test_files_git_cannot_list_are_unknown_not_zero(new_repo, monkeypatch):
    _start(new_repo)
    monkeypatch.setattr(claude_code_import, "_parse_git_changed_files", lambda *a, **k: ([], "not_available"))
    _make_hello(new_repo, commit=False)
    entry = _finish(new_repo)
    assert entry["capture"]["git_files_unknown_reason"] == FILES_GIT_UNAVAILABLE
    assert "0 file" not in json.dumps(entry["summary"])
    receipt = build_shard_receipt(entry)
    assert changed_display(receipt).startswith("files changed unknown (git could not be read)")
    assert receipt_to_dict(receipt)["files_changed"] is None
    payload = receipt_payload(entry, 0)
    assert payload["files_changed"] is None
    assert payload["changes"]["git_observed"] is None
    # The Platform refuses a Receipt it does not accept, so check the unknown count against its contract.
    schema = json.loads((Path(__file__).parent / "fixtures/platform/receipt-sync-envelope.v1.json").read_text("utf-8"))
    jsonschema.validate(payload, schema["properties"]["receipt"])
