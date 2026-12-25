"""Cases where a Receipt, or a command that reads one, said something the evidence did not support."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from openshard.adapters.claude_code_import import _parse_git_changed_files
from openshard.adapters.claude_git_outcome import LINES_GIT_UNAVAILABLE, _session_numstat
from openshard.adapters.commit_capture import read_commit
from openshard.adapters.steering import _note_prompt
from openshard.adapters.wrap_exec import build_wrap_entry, capture_pre_run_state
from openshard.cli.main import cli
from openshard.cli.visibility import status_label
from openshard.history import receipt_card as rc
from openshard.history.capture_completeness import derive_capture_completeness
from openshard.history.shard_contract import build_shard_receipt
from openshard.history.verification_truth import interpret_evidence
from openshard.ingest.model import HistoricalCommand, HistoricalSession
from openshard.ingest.receipt_builder import verification_block
from openshard.verification.check_command import runner_summary_outcome
from openshard.verification.ci_evidence import classify_check_runs, fetch_github_check_runs

SHA = "a" * 40


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
                          cwd=root, check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "café.py").write_text("a = 1\n", encoding="utf-8")
    (root / "app.py").write_text("a = 1\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _history(root: Path, *entries: dict) -> None:
    (root / ".openshard").mkdir(exist_ok=True)
    (root / ".openshard" / "runs.jsonl").write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")


class TestNamesThatAreNotAscii:
    def test_changed_files_keep_their_real_names(self, repo):
        (repo / "café.py").write_text("a = 2\n", encoding="utf-8")
        (repo / "naïve.py").write_text("b = 1\n", encoding="utf-8")
        files, _ = _parse_git_changed_files(repo, include_untracked=True)
        assert {f["path"]: f["change_type"] for f in files} == {"café.py": "update", "naïve.py": "create"}

    def test_a_commit_keeps_the_real_name_and_its_line_count(self, repo):
        (repo / "café.py").write_text("a = 2\nb = 3\n", encoding="utf-8")
        _git(repo, "commit", "-qam", "edit")
        assert "café.py" in repr(read_commit(repo)) and "\\303" not in repr(read_commit(repo))

    def test_a_path_git_did_not_count_has_unknown_lines_not_zero(self, repo):
        base = _git(repo, "rev-parse", "HEAD")
        (repo / "app.py").write_text("a = 2\n", encoding="utf-8")
        _git(repo, "commit", "-qam", "edit")
        head = _git(repo, "rev-parse", "HEAD")
        added, removed, _files, reason = _session_numstat(repo, base, head, ["app.py", "no-such-name.py"])
        assert (added, removed, reason) == (None, None, LINES_GIT_UNAVAILABLE)


class TestWrapSeesTheAgentsWork:
    def _paths(self, repo: Path, pre: dict) -> dict:
        entry = build_wrap_entry(task="t", exit_code=0, pre_state=pre, repo_path=repo)
        return {f["path"]: f["change_type"] for f in entry["files_detail"]}

    def test_a_new_file_and_a_commit_are_listed_and_older_untracked_files_are_not(self, repo):
        (repo / "mine.txt").write_text("already here", encoding="utf-8")
        pre = capture_pre_run_state(repo)
        (repo / "new.py").write_text("x = 1\n", encoding="utf-8")
        (repo / "app.py").write_text("a = 5\n", encoding="utf-8")
        _git(repo, "commit", "-qm", "agent work", "app.py")
        assert self._paths(repo, pre) == {"new.py": "create", "app.py": "update"}


def test_a_refused_permission_is_not_answered_by_a_later_run_of_the_same_tool(tmp_path):
    buf = {"steering": {"pending_permission": {"tool": "Bash"}, "events": []}}
    _note_prompt(buf, None, tmp_path, "2026-12-25T00:00:00Z", None)
    assert "pending_permission" not in buf["steering"]


class TestCommandsThatReadHistory:
    ENTRY = {"timestamp": "2026-12-21T12:29:09Z", "task": "do X", "summary": "done", "executor": "claude_code",
             "receipt_id": "rcpt_" + "c1" * 16}

    def test_last_full_shows_a_note_instead_of_crashing(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _history(tmp_path, {**self.ENTRY, "notes": ["from the run", {"text": "from me", "created_at": "2026-12-21"}]})
        result = CliRunner().invoke(cli, ["last", "--full"])
        assert result.exit_code == 0, result.output

    @pytest.mark.parametrize("command", [["pr", "comment"], ["reflect", "last"]])
    def test_a_later_verification_reaches_the_pr_comment_and_the_reflection(self, tmp_path, monkeypatch, command):
        monkeypatch.chdir(tmp_path)
        _history(tmp_path, self.ENTRY)
        later = {"kind": "post_session_verification"}
        with (patch("openshard.cli.main._post_session_verification_for", return_value=later),
              patch("openshard.history.shard_contract.build_shard_receipt", wraps=build_shard_receipt) as build,
              patch("openshard.cli.main.build_shard_receipt", build, create=True)):
            CliRunner().invoke(cli, command)
        assert build.call_args.kwargs["post_session_verification"] is later

    def test_a_note_keeps_an_earlier_rejection(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _history(tmp_path, self.ENTRY)
        CliRunner().invoke(cli, ["feedback", "reject", "--reason", "wrong file"])
        result = CliRunner().invoke(cli, ["feedback", "note", "asked for a redo"])
        assert result.exit_code == 0, result.output
        stored = json.loads((tmp_path / ".openshard" / "runs.jsonl").read_text().splitlines()[-1])["developer_feedback"]
        assert (stored["outcome"], stored["reason"], stored["note"]) == ("rejected", "wrong file", "asked for a redo")


class TestSkippedChecksAreNotAPass:
    def test_history_says_skipped(self):
        entry = {"timestamp": "2026-12-21T12:29:09Z", "task": "review", "executor": "native",
                 "review_checks": [{"name": "pytest", "status": "skipped"}]}
        receipt = build_shard_receipt(entry, index=0)
        receipt.status = "Checks: 1 skipped"
        assert status_label(receipt) != "Passed"

    @pytest.mark.parametrize(("text", "effective"), [
        ("Checks: 2 skipped", "unknown"), ("Checks: 2 passed", "passed"), ("Checks: 1 passed, 1 failed", "failed"),
    ])
    def test_old_wording(self, text, effective):
        assert interpret_evidence(None, legacy_status=text).effective_status == effective


def test_a_receipt_whose_signature_does_not_hold_is_failed_not_verified():
    receipt = build_shard_receipt({"timestamp": "2026-12-21T12:29:09Z", "task": "t", "executor": "claude_code"}, index=0)
    assert rc.verdict_of(receipt, signature="Invalid: content changed").label == rc.FAILED
    assert rc.verdict_of(receipt, signature="Valid").label != rc.FAILED
    assert "FAILED" in rc.plain_text(rc.build_card(receipt, signature="Invalid: content changed"))


def test_a_gap_stored_as_plain_words_still_counts_as_a_gap():
    derived = derive_capture_completeness({"capture": {"completeness": {
        "status": "partial", "reasons": ["git_state_not_observed"]}}})
    assert derived["status"] == "incomplete"
    assert "git state not observed" in repr(derived["reasons"])


class TestImportedChecks:
    def _block(self, *checks: tuple[str, str]) -> dict:
        commands = [HistoricalCommand(f"Bash: {k} {i}", k, "Bash", None, str(i), o) for i, (k, o) in enumerate(checks)]
        return verification_block(HistoricalSession("p", "claude_code", "s", "k", "0" * 64, "/r", commands=commands))

    def test_a_failure_after_the_twentieth_check_is_a_failure(self):
        block = self._block(*[("test", "passed")] * 20, ("test", "failed"))
        assert (block["status"], block["checks_attempted"], block["checks_failed"]) == ("failed", 21, 1)
        assert any(c["status"] == "failed" for c in block["checks"]) and len(block["checks"]) == 20

    @pytest.mark.parametrize("kind", ["typecheck", "build"])
    def test_a_failed_typecheck_or_build_is_recorded(self, kind):
        assert self._block((kind, "failed"))["status"] == "failed"


@pytest.mark.parametrize("command", ["(pytest -q | tail -5)", "{ pytest -q | tail -5; }", "pytest -q | tail -5; X=1"])
def test_a_wrapped_test_run_is_still_read(command):
    assert runner_summary_outcome(command, "== 1 failed, 2 passed in 0.12s ==") == "failed"


class TestCiEvidence:
    def _run(self, name: str, conclusion: str, suite: int, stamp: str = "2026-12-25T00:00:00Z") -> dict:
        return {"name": name, "head_sha": SHA, "status": "completed", "conclusion": conclusion, "started_at": stamp,
                "check_suite": {"id": suite}}

    def _fetch(self, repo: Path, pages: list[list[dict]], total: int, workflows: dict[int, int] | None = None):
        def gh(argv, **_kw):
            path = argv[-1]
            if "actions/runs" in path:
                body = {"workflow_runs": [{"check_suite_id": s, "workflow_id": w} for s, w in (workflows or {}).items()]}
            else:
                page = int(path.rsplit("page=", 1)[1])
                body = {"total_count": total, "check_runs": pages[page - 1] if page <= len(pages) else []}
            return SimpleNamespace(returncode=0, stdout=json.dumps(body))
        with patch("shutil.which", return_value="gh"):
            return fetch_github_check_runs(repo, SHA, runner=gh)

    def test_the_second_page_counts(self, tmp_path):
        first = [self._run(f"job {i}", "success", 1) for i in range(100)]
        runs, reason = self._fetch(tmp_path, [first, [self._run("late", "failure", 1)]], 101)
        assert reason == "" and classify_check_runs(runs, SHA).outcome == "failed"

    def test_a_list_that_could_not_be_read_in_full_is_no_evidence(self, tmp_path):
        runs, reason = self._fetch(tmp_path, [[self._run("a", "success", 1)]], 5)
        assert runs is None and "1 of 5" in reason

    def test_two_workflows_with_one_job_name_both_count(self, tmp_path):
        page = [self._run("test", "failure", 1), self._run("test", "success", 2, "2026-12-25T01:00:00Z")]
        runs, _ = self._fetch(tmp_path, [page], 2, {1: 10, 2: 20})
        assert classify_check_runs(runs, SHA).outcome == "failed"

    def test_one_workflow_run_again_counts_once(self, tmp_path):
        page = [self._run("test", "failure", 1), self._run("test", "success", 2, "2026-12-25T01:00:00Z")]
        runs, _ = self._fetch(tmp_path, [page], 2, {1: 10, 2: 10})
        assert classify_check_runs(runs, SHA).outcome == "passed"


def test_strict_snapshot_verification_runs_again_after_a_failure(tmp_path):
    from openshard.cli.verify_snapshot import run_verify_snapshot

    loc = MagicMock(root=tmp_path, runs_path=tmp_path / "runs.jsonl")
    with patch("openshard.verification.snapshot_run.verify_snapshot", side_effect=KeyboardInterrupt) as run:
        with pytest.raises(KeyboardInterrupt):
            run_verify_snapshot({}, loc, "r", unattended=False, dry_run=False, strict=True, as_json=True, timeout=1.0)
    assert run.call_args.kwargs["skip_attested"] is False
