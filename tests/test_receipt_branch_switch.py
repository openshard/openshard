"""Changed files on a hook-captured Receipt when the agent switches branch mid-session.

Only work on the branch the session ended on, since the session moved onto
it, counts. Files that differ only between the start branch and the final
branch are not this session's changes. When git cannot place the switch,
the git-observed file set is unknown, never a guess.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from openshard.adapters.claude_git_outcome import FILES_BRANCH_SWITCH_UNKNOWN
from openshard.adapters.claude_hooks import _buffer_from_entry, handle_claude_hook
from openshard.history.receipt_render import (
    changed_display,
    render_compact_shard_receipt,
    render_full_shard_receipt,
)
from openshard.history.shard_contract import build_shard_receipt
from openshard.sync.envelope import receipt_payload
from tests.capture_fixtures import SID


def _run(repo: Path, event: str, **fields) -> None:
    payload = {"session_id": SID, "cwd": str(repo), "hook_event_name": event, **fields}
    assert handle_claude_hook(payload, env={"CLAUDE_PROJECT_DIR": str(repo)}).action != "error"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args], cwd=repo, check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ).stdout.strip()


def _bash(repo: Path, command: str, *git_args: str) -> None:
    _git(repo, *git_args)
    _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": command})


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.write_text(text, encoding="utf-8")
    _run(repo, "PostToolUse", tool_name="Write", tool_input={"file_path": str(path), "content": "x"})


def _commit(repo: Path) -> None:
    _git(repo, "add", "-A", "--", ":!.openshard", ":!.claude")
    _bash(repo, "git commit -m work", "commit", "-q", "-m", "work")


def _finish(repo: Path) -> dict:
    _run(repo, "Stop")
    _run(repo, "SessionEnd", reason="prompt_input_exit")
    path = repo / ".openshard" / "runs.jsonl"
    entries = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    matches = [e for e in entries if e.get("capture", {}).get("session_id") == SID]
    assert len(matches) == 1
    return matches[0]


def _two_branches(repo: Path) -> str:
    """Start branch ``work-a`` carries 5 files ``main`` lacks; returns ``main``'s tip."""
    _git(repo, "branch", "-M", "work-a")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "shared.py").write_text("v = 1\n", encoding="utf-8")
    _git(repo, "add", "shared.py")
    _git(repo, "commit", "-q", "-m", "shared")
    _git(repo, "branch", "main")  # main: README + shared.py, no only_a files
    for i in range(5):
        (repo / f"only_a_{i}.py").write_text(f"a = {i}\n", encoding="utf-8")
    (repo / "shared.py").write_text("v = 'a'\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "a work")
    assert base
    return _git(repo, "rev-parse", "main")


def _paths(entry: dict) -> list[str]:
    return sorted(f["path"] for f in entry["files_detail"])


class TestBranchSwitch:
    def test_rename_keeps_work_committed_before_and_edited_after(self, repo):
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="Do the work")
        (repo / "before.py").write_text("x = 1\n", encoding="utf-8")
        _commit(repo)
        _bash(repo, "git branch -m renamed", "branch", "-m", "renamed")
        (repo / "after.py").write_text("y = 2\n", encoding="utf-8")
        entry = _finish(repo)
        assert _paths(entry) == ["after.py", "before.py"]
        assert entry["git_branch"] == "renamed"
        assert "git_files_unknown_reason" not in entry["capture"]

    def test_rename_after_checkout_keeps_the_checkout_base(self, repo):
        tip = _two_branches(repo)
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="Do the work")
        _bash(repo, "git checkout main", "checkout", "-q", "main")
        (repo / "shared.py").write_text("v = 2\n", encoding="utf-8")
        _commit(repo)
        _bash(repo, "git branch -m renamed", "branch", "-m", "renamed")
        entry = _finish(repo)
        assert _paths(entry) == ["shared.py"]
        assert entry["capture"]["files_base_commit"] == tip
        assert entry["git_branch"] == "renamed"

    def test_gitbutler_workspace_move_without_checkout_keeps_only_reported_files(self, repo):
        for i in range(50):
            (repo / f"workspace_{i}.py").write_text("x = 1\n", encoding="utf-8")
        _git(repo, "add", "workspace_*.py")
        tree = _git(repo, "write-tree")
        workspace = _git(repo, "commit-tree", tree, "-p", "HEAD", "-m", "workspace")
        _git(repo, "read-tree", "--reset", "-u", "HEAD")
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="Update README")
        ref = "refs/heads/gitbutler/workspace"
        _git(repo, "update-ref", ref, workspace)
        _git(repo, "symbolic-ref", "-m", "GitButler setup", "HEAD", ref)
        _git(repo, "read-tree", "--reset", "-u", "HEAD")
        log = _git(repo, "reflog", "show", "--format=%gs", "HEAD")
        assert log and "checkout: moving from" not in log
        _write(repo, "README.md", "Updated\n")
        entry = _finish(repo)
        assert _paths(entry) == ["README.md"]
        assert entry["files_detail"][0]["attribution"] == "agent_reported"
        assert entry["capture"]["git_files_unknown_reason"] == FILES_BRANCH_SWITCH_UNKNOWN
        assert entry["git_branch"] == "gitbutler/workspace"

    def test_only_files_changed_on_the_final_branch_count(self, repo):
        main_tip = _two_branches(repo)
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="Do the work")
        _bash(repo, "git checkout main", "checkout", "-q", "main")
        _bash(repo, "git checkout -b demo/receipt-check", "checkout", "-q", "-b", "demo/receipt-check")
        _write(repo, "shared.py", "v = 2\nw = 3\n")
        _write(repo, "new.py", "x = 1\n")
        _commit(repo)
        entry = _finish(repo)
        assert _paths(entry) == ["new.py", "shared.py"]
        assert entry["files_deleted"] == 0
        assert (entry["files_created"], entry["files_updated"]) == (1, 1)
        assert entry["capture"]["files_base_commit"] == main_tip
        assert "git_files_unknown_reason" not in entry["capture"]
        # Lines count from the same base: shared.py "v = 1" -> 2 lines, new.py 1 line.
        assert (entry["lines_added"], entry["lines_removed"]) == (3, 1)

    def test_uncommitted_work_after_switch_counts_only_that_work(self, repo):
        _two_branches(repo)
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="Do the work")
        _bash(repo, "git checkout main", "checkout", "-q", "main")
        _write(repo, "note.txt", "hi\n")
        entry = _finish(repo)
        assert _paths(entry) == ["note.txt"]
        assert entry["files_deleted"] == 0

    def test_round_trip_back_to_the_start_branch_keeps_the_start_base(self, repo):
        _two_branches(repo)
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="Do the work")
        _write(repo, "only_a_0.py", "a = 'edited'\n")
        _commit(repo)
        _bash(repo, "git checkout main", "checkout", "-q", "main")
        _bash(repo, "git checkout work-a", "checkout", "-q", "work-a")
        _write(repo, "only_a_1.py", "a = 'edited too'\n")
        entry = _finish(repo)
        assert _paths(entry) == ["only_a_0.py", "only_a_1.py"]
        assert "files_base_commit" not in entry["capture"]

    def test_switch_git_cannot_place_leaves_git_files_unknown(self, repo):
        _two_branches(repo)
        _git(repo, "config", "core.logAllRefUpdates", "false")
        for log in (repo / ".git" / "logs").rglob("*"):
            if log.is_file():
                log.unlink()  # no reflog: where the final branch's work began is unknown
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="Do the work")
        _bash(repo, "git checkout main", "checkout", "-q", "main")
        _write(repo, "new.py", "x = 1\n")
        entry = _finish(repo)
        assert entry["capture"]["git_files_unknown_reason"] == FILES_BRANCH_SWITCH_UNKNOWN
        # Only what the agent itself reported; nothing from the branch diff.
        assert _paths(entry) == ["new.py"]
        assert all(f["attribution"] == "agent_reported" for f in entry["files_detail"])
        assert entry["files_deleted"] == 0


class TestFinalBranch:
    """After a switch the Receipt's branch is the one the session ended on (where its files were counted)."""

    def _switched(self, repo: Path) -> dict:
        _two_branches(repo)
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="Do the work")
        _bash(repo, "git checkout main", "checkout", "-q", "main")
        _bash(repo, "git checkout -b demo/receipt-check", "checkout", "-q", "-b", "demo/receipt-check")
        _write(repo, "new.py", "x = 1\n")
        return _finish(repo)

    def test_receipt_branch_is_the_final_branch_and_start_branch_stays_local(self, repo):
        entry = self._switched(repo)
        assert entry["git_branch"] == "demo/receipt-check"
        assert entry["capture"]["start_branch"] == "work-a"
        assert build_shard_receipt(entry).branch == "demo/receipt-check"

    def test_sync_sends_the_final_branch_and_no_start_branch(self, repo):
        payload = receipt_payload(self._switched(repo), 0)
        assert payload["branch"] == "demo/receipt-check"
        assert "start_branch" not in json.dumps(payload) and "work-a" not in json.dumps(payload)

    def test_a_rebuilt_buffer_keeps_the_start_branch(self, repo):
        entry = self._switched(repo)
        assert _buffer_from_entry(entry, SID)["git_branch"] == "work-a"

    def test_no_switch_keeps_branch_and_adds_nothing(self, repo):
        _two_branches(repo)
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="Do the work")
        _write(repo, "new.py", "x = 1\n")
        entry = _finish(repo)
        assert entry["git_branch"] == "work-a"
        assert "start_branch" not in entry["capture"]

    def test_round_trip_keeps_the_start_branch(self, repo):
        _two_branches(repo)
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="Do the work")
        _bash(repo, "git checkout main", "checkout", "-q", "main")
        _bash(repo, "git checkout work-a", "checkout", "-q", "work-a")
        entry = _finish(repo)
        assert entry["git_branch"] == "work-a"
        assert "start_branch" not in entry["capture"]


class TestUnknownFileListWording:
    def test_changed_row_says_the_final_branch_files_are_unknown(self, repo):
        _two_branches(repo)
        _git(repo, "config", "core.logAllRefUpdates", "false")
        for log in (repo / ".git" / "logs").rglob("*"):
            if log.is_file():
                log.unlink()
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="Do the work")
        _bash(repo, "git checkout main", "checkout", "-q", "main")
        _write(repo, "new.py", "x = 1\n")
        entry = _finish(repo)
        assert entry["git_branch"] == "main"  # where the session ended, even though its files are unknown
        receipt = build_shard_receipt(entry)
        expected = ("files changed on the final branch unknown (branch switch could not be placed); "
                    "agent-reported files only: 1 file")
        assert changed_display(receipt) == expected
        assert f"Changed     {expected}" in render_compact_shard_receipt(receipt)
        assert expected in render_full_shard_receipt(receipt)
        # Platform sync is unchanged: the reason is local only.
        assert "branch_switch_base_unknown" not in json.dumps(receipt_payload(entry, 0))

    def test_known_file_list_keeps_the_usual_row(self, repo):
        entry = TestFinalBranch()._switched(repo)
        assert changed_display(build_shard_receipt(entry)).startswith("1 file")


def _commit_on_new_branch(repo: Path, branch: str) -> str:
    _bash(repo, f"git switch -c {branch}", "switch", "-q", "-c", branch)
    _write(repo, f"{branch}.py", f"b = '{branch}'\n")
    _commit(repo)
    return _git(repo, "rev-parse", "HEAD")


def test_a_commit_left_on_another_branch_is_the_sessions_too(repo):
    start = _git(repo, "rev-parse", "HEAD")
    _run(repo, "SessionStart", source="startup")
    _run(repo, "UserPromptSubmit", prompt="two branches")
    first = _commit_on_new_branch(repo, "one")
    _bash(repo, "git switch -", "switch", "-q", "--detach", start)
    second = _commit_on_new_branch(repo, "two")
    entry = _finish(repo)
    assert entry["session_commits"]["shas"] == [second, first]
    # What the checks ran on is still the final branch's commit alone.
    assert receipt_payload(entry, 0)["commit"] == second
    assert receipt_payload(entry, 0)["session_commits"] == [second, first]


def test_ending_back_on_the_start_branch_keeps_the_commit_but_names_no_result(repo):
    branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    _run(repo, "SessionStart", source="startup")
    _run(repo, "UserPromptSubmit", prompt="one branch")
    first = _commit_on_new_branch(repo, "one")
    _bash(repo, f"git switch {branch}", "switch", "-q", branch)
    entry = _finish(repo)
    assert entry["session_commits"]["shas"] == [first]
    assert not receipt_payload(entry, 0).get("commit")


def test_an_amended_or_abandoned_commit_is_not_counted(repo):
    branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    _run(repo, "SessionStart", source="startup")
    _run(repo, "UserPromptSubmit", prompt="throw some away")
    _commit_on_new_branch(repo, "one")
    _bash(repo, "git commit --amend -m better", "commit", "-q", "--amend", "-m", "better")
    amended = _git(repo, "rev-parse", "HEAD")
    _bash(repo, f"git switch {branch}", "switch", "-q", branch)
    _commit_on_new_branch(repo, "gone")
    _bash(repo, f"git switch {branch}", "switch", "-q", branch)
    _bash(repo, "git branch -D gone", "branch", "-q", "-D", "gone")
    assert _finish(repo)["session_commits"]["shas"] == [amended]
