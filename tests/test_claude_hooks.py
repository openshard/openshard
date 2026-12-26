"""Tests for openshard.adapters.claude_hooks (Demo v1 PR5: Claude Code auto capture).

Every test drives the adapter with synthetic Claude Code hook payloads in a
throw-away git repository. The developer's real Claude Code configuration,
``CLAUDE_PROJECT_DIR`` and history are never read: the environment is
always passed explicitly.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from openshard.adapters import claude_hooks as ch
from openshard.adapters import claude_transcript_usage as ctu
from openshard.adapters.claude_hooks import (
    EXECUTOR,
    HookOutcome,
    buffer_path,
    build_hook_entry,
    extract_hook_payload,
    extract_status_payload,
    handle_claude_hook,
    handle_claude_status,
    parse_hook_payload,
    resolve_repo_root,
    run_hook_from_stream,
    run_status_from_stream,
    sanitize_task_excerpt,
    summarize_command,
    sweep_stale_buffers,
)
from openshard.history.event import (
    EVENT_FILE_CHANGED,
    EVENT_RUN_COMPLETED,
    EVENT_SESSION_ACTIVITY,
    EVENT_SESSION_STARTED,
    EVENT_TOOL_INVOKED,
    EVENT_VERIFICATION_FAILED,
    EVENT_VERIFICATION_PASSED,
    EVIDENCE_AGENT_REPORTED,
    EVIDENCE_DIRECTLY_OBSERVED,
    EVIDENCE_GIT_OBSERVED,
    SOURCE_CLAUDE_CODE_HOOKS,
    STATUS_FAILED,
    STATUS_PASSED,
    STATUS_UNKNOWN,
    events_from_entry,
)
from openshard.history.query import (
    get_receipt,
    get_shard,
    list_shards,
    relevant_context,
    search_history,
)
from openshard.history.shard import CAPTURE_PARTIAL, ORIGIN_EXTERNAL_OBSERVED
from openshard.history.shard_contract import (
    build_shard_receipt,
    checks_label,
    render_compact_shard_receipt,
    render_full_shard_receipt,
)
from openshard.history.views import receipt_to_dict

SID ="0f1e2d3c-4b5a-4697-8877-665544332211"
SID2 = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
SECRET = "sk-ant-api03-SECRETSECRET12345678901234567890"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
        cwd=repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A real git repository with one commit, in a directory containing a space."""
    root = tmp_path / "my repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _payload(event: str, repo: Path, session_id: str = SID, **fields) -> dict:
    base = {
        "session_id": session_id,
        "transcript_path": "/home/user/.claude/projects/x/transcript.jsonl",
        "cwd": str(repo),
        "permission_mode": "default",
        "hook_event_name": event,
    }
    base.update(fields)
    return base


def _run(repo: Path, event: str, session_id: str = SID, **fields) -> HookOutcome:
    return handle_claude_hook(_payload(event, repo, session_id, **fields), env={"CLAUDE_PROJECT_DIR": str(repo)})


def _status_payload(
    repo: Path,
    session_id: str = SID,
    *,
    model_id: str | None = "claude-sonnet-5",
    model_display: str | None = "Claude Sonnet 5",
    cost_total: float | None = 0.0,
    tokens_input: int | None = None,
    tokens_output: int | None = None,
    cache_read: int | None = None,
    cache_creation: int | None = None,
) -> dict:
    data: dict = {"session_id": session_id, "cwd": str(repo)}
    if model_id is not None:
        data["model"] = {"id": model_id, "display_name": model_display}
    if cost_total is not None:
        data["cost"] = {"total_cost_usd": cost_total}
    if tokens_input is not None or tokens_output is not None:
        usage = {"input_tokens": tokens_input, "output_tokens": tokens_output}
        if cache_read is not None:
            usage["cache_read_input_tokens"] = cache_read
        if cache_creation is not None:
            usage["cache_creation_input_tokens"] = cache_creation
        data["context_window"] = {"current_usage": usage}
    return data


def _status(repo: Path, session_id: str = SID, **kwargs) -> str:
    return handle_claude_status(_status_payload(repo, session_id, **kwargs), env={"CLAUDE_PROJECT_DIR": str(repo)})


def _assistant_line(
    message_id: str, *, input_tokens: int = 0, output_tokens: int = 0, cache_read: int = 0,
    cache_creation: int = 0, model: str = "claude-opus-5-5", at: str = "2099-01-01T00:00:00.000Z",
    cache_5m: int | None = None, cache_1h: int | None = None,
) -> dict:
    """One assistant transcript record, shaped like Claude Code 2.x writes it.

    With *cache_5m* / *cache_1h* the usage carries the ``cache_creation`` TTL
    split Claude Code writes (and ``cache_creation_input_tokens`` is their sum).
    """
    usage: dict = {"input_tokens": input_tokens, "output_tokens": output_tokens,
                   "cache_read_input_tokens": cache_read, "cache_creation_input_tokens": cache_creation}
    if cache_5m is not None or cache_1h is not None:
        usage["cache_creation"] = {"ephemeral_5m_input_tokens": cache_5m or 0,
                                   "ephemeral_1h_input_tokens": cache_1h or 0}
        usage["cache_creation_input_tokens"] = (cache_5m or 0) + (cache_1h or 0)
    return {
        "type": "assistant", "sessionId": SID, "timestamp": at,
        "message": {
            "id": message_id, "model": model, "role": "assistant",
            "content": [{"type": "text", "text": "RAW ASSISTANT TEXT"}],
            "usage": usage,
        },
    }


@pytest.fixture(autouse=True)
def _claude_config_dir(tmp_path: Path, monkeypatch) -> Path:
    """Claude Code's config dir for this test: transcripts are only read under ``<it>/projects``."""
    config = tmp_path / "claude-config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    return config


def _transcript(repo: Path, records: list[dict], session_id: str = SID) -> Path:
    """A transcript file where Claude Code writes it (``$CLAUDE_CONFIG_DIR/projects/<slug>/<sid>.jsonl``)."""
    directory = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "c--work-my-repo"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{session_id}.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def _runs_lines(repo: Path) -> list[dict]:
    path = repo / ".openshard" / "runs.jsonl"
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _io_floor(directory: Path, samples: int = 10) -> float:
    """Median seconds for the raw file I/O a status ping performs on *directory*.

    Mirrors ``apply_status_payload``: touch a sidecar lock file, write a small
    JSON blob to a temp file with fsync, rename it into place and read it
    back. No OpenShard code runs, so this is the machine's floor for that
    work and the only honest unit for a latency budget on a shared runner.
    """
    directory.mkdir(parents=True, exist_ok=True)
    probe = directory / "io-floor.json"
    tmp = probe.with_name(probe.name + ".tmp")
    lock = directory / "io-floor.lock"
    blob = json.dumps({"probe": "x" * 2048})
    timings = []
    for _ in range(samples):
        t0 = time.perf_counter()  # monotonic() is 15.6ms-grained on Windows before 3.13
        with lock.open("a+"):
            pass
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(blob)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, probe)
        probe.read_text(encoding="utf-8")
        timings.append(time.perf_counter() - t0)
    timings.sort()
    return timings[len(timings) // 2]


def _raw(repo: Path) -> str:
    path = repo / ".openshard" / "runs.jsonl"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _session(repo: Path, *, with_tools: bool = True, end: bool = True) -> dict:
    """Drive a typical session: start, prompt, edits, bash, stop, end."""
    _run(repo, "SessionStart", source="startup")
    _run(repo, "UserPromptSubmit", prompt="Add a calculator module with unit tests")
    if with_tools:
        (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (repo / "README.md").write_text("hello\ncalc\n", encoding="utf-8")
        _run(repo, "PostToolUse", tool_name="Write",
             tool_input={"file_path": str(repo / "calc.py"), "content": "RAW FILE CONTENT"},
             tool_response={"filePath": str(repo / "calc.py"), "content": "RAW FILE CONTENT"})
        _run(repo, "PostToolUse", tool_name="Edit",
             tool_input={"file_path": str(repo / "README.md"), "old_string": "a", "new_string": "b"})
        _run(repo, "PostToolUse", tool_name="Bash",
             tool_input={"command": "python -m pytest -q", "description": "run tests"},
             tool_response={"stdout": "3 passed RAW STDOUT", "stderr": ""})
    _run(repo, "Stop", last_assistant_message="All done. RAW ASSISTANT TEXT", stop_hook_active=False)
    if end:
        _run(repo, "SessionEnd", reason="prompt_input_exit")
    lines = _runs_lines(repo)
    assert len(lines) == 1
    return lines[0]


def _events(entry: dict, event_type: str) -> list[dict]:
    return [e for e in entry["events"] if e["event_type"] == event_type]


# ---------------------------------------------------------------------------
# Payload parsing
# ---------------------------------------------------------------------------


class TestParsing:
    def test_empty_and_malformed_payloads_return_none(self):
        assert parse_hook_payload(None) is None
        assert parse_hook_payload(b"") is None
        assert parse_hook_payload("   \n") is None
        assert parse_hook_payload("{not json") is None
        assert parse_hook_payload(b"\xff\xfe{") is None

    def test_non_object_json_returns_none(self):
        assert parse_hook_payload("[1, 2]") is None
        assert parse_hook_payload('"string"') is None

    def test_bytes_and_str_both_parse(self):
        assert parse_hook_payload(b'{"a": 1}') == {"a": 1}
        assert parse_hook_payload('{"a": 1}') == {"a": 1}

    def test_unknown_fields_are_ignored(self, repo: Path):
        data = _payload("PostToolUse", repo, tool_name="Edit",
                        tool_input={"file_path": "x.py", "surprise": {"deep": [1]}},
                        brand_new_field={"nested": True}, tool_response={"big": "blob"})
        p = extract_hook_payload(data)
        assert p is not None
        assert p.tool_name == "Edit"
        assert p.file_path == "x.py"
        assert not hasattr(p, "brand_new_field")
        assert not hasattr(p, "tool_response")
        # Kept only as this session's own transcript path (never content); this one is not.
        assert p.transcript_path is None

    def test_unsupported_event_is_rejected(self, repo: Path):
        assert extract_hook_payload(_payload("PreCompact", repo)) is None
        assert extract_hook_payload({"session_id": SID}) is None

    def test_event_override_used_only_when_payload_lacks_event(self, repo: Path):
        data = _payload("Stop", repo)
        del data["hook_event_name"]
        assert extract_hook_payload(data) is None
        p = extract_hook_payload(data, event_override="Stop")
        assert p is not None and p.event == "Stop"
        p2 = extract_hook_payload(_payload("SessionEnd", repo), event_override="Stop")
        assert p2 is not None and p2.event == "SessionEnd"

    def test_invalid_session_id_is_dropped(self, repo: Path):
        bad = extract_hook_payload(_payload("Stop", repo, session_id="../../etc/passwd"))
        assert bad is not None and bad.session_id is None
        missing = extract_hook_payload(_payload("Stop", repo, session_id=123))
        assert missing is not None and missing.session_id is None

    def test_alternate_prompt_and_reason_field_names(self, repo: Path):
        p = extract_hook_payload(_payload("UserPromptSubmit", repo, user_message="hello"))
        assert p is not None and p.prompt == "hello"
        p2 = extract_hook_payload(_payload("SessionEnd", repo, end_reason="other"))
        assert p2 is not None and p2.reason == "other"


# ---------------------------------------------------------------------------
# Repository resolution
# ---------------------------------------------------------------------------


class TestRepoResolution:
    def test_project_dir_env_wins_over_cwd(self, repo: Path, tmp_path: Path):
        other = tmp_path / "elsewhere"
        other.mkdir()
        p = extract_hook_payload(_payload("Stop", repo, cwd=str(other)))
        assert p is not None
        assert resolve_repo_root(p, {"CLAUDE_PROJECT_DIR": str(repo)}) == repo.resolve()

    def test_cwd_subdirectory_resolves_to_git_root(self, repo: Path):
        sub = repo / "src" / "pkg"
        sub.mkdir(parents=True)
        p = extract_hook_payload(_payload("Stop", repo, cwd=str(sub)))
        assert p is not None
        assert resolve_repo_root(p, {}) == repo.resolve()

    def test_unresolvable_directory_is_ignored(self, repo: Path):
        p = extract_hook_payload(_payload("Stop", repo, cwd=str(repo / "does-not-exist")))
        assert p is not None
        assert resolve_repo_root(p, {"CLAUDE_PROJECT_DIR": str(repo / "nope")}) is None
        outcome = handle_claude_hook(
            _payload("Stop", repo, cwd=str(repo / "does-not-exist")), env={},
        )
        assert outcome.action == "ignored"
        assert not (repo / ".openshard").exists()


class TestRepoBoundarySafety:
    """A payload must never walk upward into the user's home directory or
    beyond (see openshard.adapters.claude_hooks._is_forbidden_capture_root).

    Regression coverage for a real incident: on at least one development
    machine the home directory is itself a git repository, so a cwd with no
    project git repo of its own would otherwise resolve "the repository" to
    home and run git diff / git ls-files across the user's entire home tree.
    """

    def test_home_directory_itself_is_never_the_repo(self, tmp_path: Path, monkeypatch):
        fake_home = tmp_path / "home-is-a-repo"
        fake_home.mkdir()
        _git(fake_home, "init", "-q")
        (fake_home / "README.md").write_text("hi\n", encoding="utf-8")
        _git(fake_home, "add", ".")
        _git(fake_home, "commit", "-q", "-m", "init")
        monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))

        p = extract_hook_payload(_payload("Stop", fake_home, cwd=str(fake_home)))
        assert p is not None
        assert resolve_repo_root(p, {}) is None

        outcome = handle_claude_hook(_payload("Stop", fake_home, cwd=str(fake_home)), env={})
        assert outcome.action == "ignored"
        assert not (fake_home / ".openshard").exists()

    def test_subdirectory_of_home_with_no_project_git_is_never_captured(self, tmp_path: Path, monkeypatch):
        fake_home = tmp_path / "home-is-a-repo"
        fake_home.mkdir()
        _git(fake_home, "init", "-q")
        (fake_home / "README.md").write_text("hi\n", encoding="utf-8")
        _git(fake_home, "add", ".")
        _git(fake_home, "commit", "-q", "-m", "init")
        monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))
        # A fresh subfolder under home with no .git of its own -- e.g. the
        # user ran `claude` directly in a brand-new, not-yet-initialized
        # project directory that happens to live under their home directory.
        scratch = fake_home / "scratch"
        scratch.mkdir()

        p = extract_hook_payload(_payload("Stop", scratch, cwd=str(scratch)))
        assert p is not None
        assert resolve_repo_root(p, {}) is None
        outcome = handle_claude_hook(_payload("Stop", scratch, cwd=str(scratch)), env={})
        assert outcome.action == "ignored"
        assert not (scratch / ".openshard").exists()
        assert not (fake_home / ".openshard").exists()

    def test_project_dir_header_pointing_at_home_falls_back_or_fails_closed(self, tmp_path: Path, monkeypatch):
        fake_home = tmp_path / "home-is-a-repo"
        fake_home.mkdir()
        _git(fake_home, "init", "-q")
        (fake_home / "README.md").write_text("hi\n", encoding="utf-8")
        _git(fake_home, "add", ".")
        _git(fake_home, "commit", "-q", "-m", "init")
        monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))
        # CLAUDE_PROJECT_DIR resolves to home (forbidden); cwd resolves to a
        # real, legitimate nested project repo -- the legitimate candidate
        # must still be used rather than giving up entirely.
        real_project = fake_home / "projects" / "real-project"
        real_project.mkdir(parents=True)
        _git(real_project, "init", "-q")
        (real_project / "a.txt").write_text("x\n", encoding="utf-8")
        _git(real_project, "add", ".")
        _git(real_project, "commit", "-q", "-m", "init")

        p = extract_hook_payload(_payload("Stop", real_project, cwd=str(real_project)))
        assert p is not None
        assert resolve_repo_root(p, {"CLAUDE_PROJECT_DIR": str(fake_home)}) == real_project.resolve()

    def test_nested_repo_under_home_still_resolves_normally(self, tmp_path: Path, monkeypatch):
        # The common, legitimate case: home happens to be a git repo, but the
        # real project has its own nearer .git -- must be unaffected.
        fake_home = tmp_path / "home-is-a-repo"
        fake_home.mkdir()
        _git(fake_home, "init", "-q")
        (fake_home / "README.md").write_text("hi\n", encoding="utf-8")
        _git(fake_home, "add", ".")
        _git(fake_home, "commit", "-q", "-m", "init")
        monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))
        project = fake_home / "openshard"
        project.mkdir()
        _git(project, "init", "-q")
        (project / "a.txt").write_text("x\n", encoding="utf-8")
        _git(project, "add", ".")
        _git(project, "commit", "-q", "-m", "init")
        sub = project / "src"
        sub.mkdir()

        p = extract_hook_payload(_payload("Stop", project, cwd=str(sub)))
        assert p is not None
        assert resolve_repo_root(p, {}) == project.resolve()

        entry = _session(project)
        assert entry["capture"]["session_id"] == SID
        assert not (fake_home / ".openshard").exists()

    def test_ancestor_of_home_is_also_forbidden(self, tmp_path: Path, monkeypatch):
        # Defensive belt-and-braces: even if find_repo_root somehow returned
        # something *above* home (e.g. a .git at the drive/volume root),
        # refuse it too -- not just an exact match on home.
        grandparent = tmp_path
        fake_home = grandparent / "Users" / "someone"
        fake_home.mkdir(parents=True)
        monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))
        from openshard.adapters.claude_hooks import _is_forbidden_capture_root

        assert _is_forbidden_capture_root(grandparent) is True
        assert _is_forbidden_capture_root(fake_home) is True
        assert _is_forbidden_capture_root(fake_home / "project") is False


# ---------------------------------------------------------------------------
# Session lifecycle -> canonical Events -> runs.jsonl
# ---------------------------------------------------------------------------


class TestLifecycle:
    def test_session_start_alone_writes_no_record(self, repo: Path):
        out = _run(repo, "SessionStart", source="startup")
        assert out.action == "buffered"
        assert out.shard_id is None
        assert _runs_lines(repo) == []
        assert buffer_path(repo.resolve(), SID).exists()

    def test_first_prompt_creates_new_shard_attempt_one(self, repo: Path):
        _run(repo, "SessionStart", source="startup")
        out = _run(repo, "UserPromptSubmit", prompt="Fix the login bug")
        assert out.action == "record_created"
        lines = _runs_lines(repo)
        assert len(lines) == 1
        entry = lines[0]
        assert entry["shard_id"].startswith("shard-")
        assert entry["attempt_number"] == 1
        assert entry["run_id"].endswith(SID[:8])
        assert entry["executor"] == EXECUTOR
        assert entry["import_source"] == "claude_code"
        assert entry["import_method"] == "openshard_claude_hooks_v0"
        assert entry["task"] == "Fix the login bug"
        assert entry["capture"]["session_id"] == SID
        assert entry["capture"]["status"] == "in_progress"
        assert entry["capture"]["session_end_observed"] is False

    def test_shard_id_is_not_the_claude_session_id(self, repo: Path):
        entry = _session(repo)
        assert entry["shard_id"] != SID
        assert SID not in entry["shard_id"]
        assert entry["capture"]["session_id"] == SID

    def test_full_session_yields_one_record_with_expected_events(self, repo: Path, receipt_scope: str):
        entry = _session(repo)
        assert "events" in entry
        types = [e["event_type"] for e in entry["events"]]
        assert types.count(EVENT_SESSION_STARTED) == 1
        # A turn Receipt is sealed at its Stop and never claims the later session end.
        assert types.count(EVENT_RUN_COMPLETED) == (1 if receipt_scope == "session" else 0)
        assert len(_events(entry, EVENT_TOOL_INVOKED)) == 3
        assert len(_events(entry, EVENT_FILE_CHANGED)) == 2
        assert all(e["source"] == SOURCE_CLAUDE_CODE_HOOKS for e in entry["events"])
        assert all(e["actor"] == "claude_code" for e in entry["events"])
        assert all(e["raw_content_stored"] is False for e in entry["events"])

    def test_events_are_linked_to_run_shard_attempt(self, repo: Path):
        entry = _session(repo)
        for e in entry["events"]:
            assert e["run_id"] == entry["run_id"]
            assert e["shard_id"] == entry["shard_id"]
            assert e["attempt_number"] == 1
            assert e["occurred_at"]

    @pytest.mark.session_receipts("SessionEnd finalising the Receipt is session-scope only")
    def test_session_end_finalizes_and_removes_buffer(self, repo: Path):
        entry = _session(repo)
        assert entry["capture"]["status"] == "ended"
        assert entry["capture"]["session_end_observed"] is True
        assert entry["capture"]["session_end_reason"] == "prompt_input_exit"
        assert not buffer_path(repo.resolve(), SID).exists()
        done = _events(entry, EVENT_RUN_COMPLETED)[0]
        assert done["status"] == STATUS_UNKNOWN  # no verification -> never "passed"
        assert done["evidence"] == EVIDENCE_DIRECTLY_OBSERVED

    def test_counts_and_summary_are_derived_not_model_text(self, repo: Path):
        entry = _session(repo)
        cap = entry["capture"]
        assert cap["prompt_count"] == 1
        assert cap["tool_call_count"] == 3
        assert cap["turn_count"] == 1
        assert cap["task_source"] == "first_user_prompt_excerpt"
        assert "3 tool call(s)" in entry["summary"]
        assert "RAW ASSISTANT TEXT" not in entry["summary"]

    def test_verification_never_fabricated(self, repo: Path):
        entry = _session(repo)
        # _session() runs "python -m pytest -q" (command_kind "test"), which
        # is honestly reported as *attempted* -- but its outcome is never
        # fabricated: OpenShard did not read the command's stdout/exit code.
        assert entry["verification_attempted"] is True
        assert entry["verification_passed"] is None
        assert _events(entry, EVENT_VERIFICATION_PASSED) == []
        assert _events(entry, EVENT_VERIFICATION_FAILED) == []
        for blocked in ("estimated_cost", "prompt_tokens", "completion_tokens", "total_tokens"):
            assert blocked not in entry

    def test_compaction_start_is_ignored(self, repo: Path):
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="task")
        before = _runs_lines(repo)[0]
        out = _run(repo, "SessionStart", source="compact")
        assert out.action == "buffered"
        assert "ignored" in out.detail
        assert _runs_lines(repo)[0]["events"] == before["events"]

    @pytest.mark.session_receipts("a resume inside one open session Receipt; with turns the Stop already sealed it")
    def test_resume_before_end_adds_activity_event_and_stays_buffered(self, repo: Path):
        _session(repo, end=False)
        out = _run(repo, "SessionStart", source="resume")
        assert out.action == "buffered"
        _run(repo, "Stop")
        lines = _runs_lines(repo)
        assert len(lines) == 1
        acts = [e["action"] for e in _events(lines[0], EVENT_SESSION_ACTIVITY)]
        assert "Claude Code session resumed" in acts
        assert lines[0]["capture"]["session_end_observed"] is False

    def test_resume_within_the_same_second_still_gets_its_own_run_id(self, repo: Path):
        at = "2030-01-01T00:00:00Z"  # end and resume observed in the same second
        root = repo.resolve()
        for event, extra in (("UserPromptSubmit", {"task_excerpt": "one"}), ("Stop", {}),
                             ("SessionEnd", {"reason": "prompt_input_exit"}),
                             ("SessionStart", {"source": "resume"}),
                             ("UserPromptSubmit", {"task_excerpt": "two"}), ("Stop", {})):
            ch.apply_reduced_hook(ch.ReducedHookPayload(event=event, session_id=SID, **extra), root, at=at)
        first, second = _runs_lines(repo)
        assert first["timestamp"] == second["timestamp"] == at
        assert second["run_id"] != first["run_id"]
        assert second["receipt_id"] != first["receipt_id"]

    def test_resume_after_end_opens_a_new_receipt_and_leaves_the_ended_one_unchanged(
        self, repo: Path, receipt_scope: str,
    ):
        ended = _session(repo)
        before = _raw(repo)
        out = _run(repo, "SessionStart", source="resume")
        assert out.action == "buffered"
        assert _raw(repo) == before  # nothing written until the resumed segment shows work
        _run(repo, "UserPromptSubmit", prompt="Now add subtraction")
        _run(repo, "Stop")
        _run(repo, "SessionEnd", reason="prompt_input_exit")
        first, second = _runs_lines(repo)
        # The ended (possibly already synced) receipt is byte-for-byte what it was.
        assert json.dumps(first) == json.dumps(ended)
        assert second["receipt_id"] != ended["receipt_id"]
        assert second["run_id"] != ended["run_id"]
        assert second["capture"]["session_id"] == SID
        assert second["capture"]["start_source"] == "resume"
        assert second["capture"]["resumed_from_receipt_id"] == ended["receipt_id"]
        # A turn Receipt is sealed at its Stop; the SessionEnd after it is not recorded on it.
        assert second["capture"]["session_end_observed"] is (receipt_scope == "session")
        if receipt_scope == "turn":
            assert second["capture"]["turn_index"] == 2
            assert second["task_id"] == ended["task_id"]
        assert second["capture"]["prompt_count"] == 1
        # The resumed session continues the task: its title and turn, never the resuming prompt's words.
        assert second["task"] == f"{ended['task_title']} · turn 2"
        assert second["capture"]["task_source"] == "task_title_and_turn"
        acts =[e["action"] for e in _events(second, EVENT_SESSION_ACTIVITY)]
        assert "Claude Code session resumed" in acts

    def test_resumed_segment_baseline_excludes_the_ended_segments_changes(self, repo: Path):
        _session(repo)  # leaves calc.py / README.md changed in the working tree
        _run(repo, "SessionStart", source="resume")
        _run(repo, "UserPromptSubmit", prompt="tweak")
        (repo / "new.py").write_text("x = 1\n", encoding="utf-8")
        _run(repo, "Stop")
        second = _runs_lines(repo)[1]
        counted = {f["path"] for f in second["files_detail"] if f.get("attribution") == "git_observed"}
        assert counted == {"new.py"}

    def test_status_ping_after_end_never_touches_the_ended_receipt(self, repo: Path):
        _session(repo)
        before = _raw(repo)
        _status(repo, cost_total=9.0)
        assert _raw(repo) == before
        assert not buffer_path(repo.resolve(), SID).exists()

    def test_session_end_without_any_work_records_nothing(self, repo: Path):
        _run(repo, "SessionStart", source="startup")
        out = _run(repo, "SessionEnd", reason="other")
        assert out.action == "ignored"
        assert _runs_lines(repo) == []
        assert not buffer_path(repo.resolve(), SID).exists()

    def test_stop_without_work_records_nothing(self, repo: Path):
        _run(repo, "SessionStart", source="startup")
        _run(repo, "Stop")
        assert _runs_lines(repo) == []

    def test_two_sessions_two_shards(self, repo: Path):
        _session(repo)
        _run(repo, "UserPromptSubmit", session_id=SID2, prompt="second task")
        _run(repo, "SessionEnd", session_id=SID2, reason="clear")
        lines = _runs_lines(repo)
        assert len(lines) == 2
        assert lines[0]["shard_id"] != lines[1]["shard_id"]
        assert lines[0]["capture"]["session_id"] == SID
        assert lines[1]["capture"]["session_id"] == SID2

    def test_stop_hook_active_still_snapshots_without_error(self, repo: Path, receipt_scope: str):
        _run(repo, "UserPromptSubmit", prompt="task")
        out = _run(repo, "Stop", stop_hook_active=True)
        assert out.action == ("record_updated" if receipt_scope == "session" else "record_finalized")


# ---------------------------------------------------------------------------
# Evidence levels
# ---------------------------------------------------------------------------


class TestEvidence:
    def test_lifecycle_events_are_directly_observed(self, repo: Path):
        entry = _session(repo)
        for t in (EVENT_SESSION_STARTED, EVENT_SESSION_ACTIVITY, EVENT_RUN_COMPLETED):
            for e in _events(entry, t):
                assert e["evidence"] == EVIDENCE_DIRECTLY_OBSERVED, t
        assert all(e["evidence"] != "independently_verified" for e in entry["events"])

    def test_tool_events_are_agent_reported(self, repo: Path):
        entry = _session(repo)
        for e in _events(entry, EVENT_TOOL_INVOKED):
            assert e["evidence"] == EVIDENCE_AGENT_REPORTED

    def test_git_file_events_are_git_observed(self, repo: Path):
        entry = _session(repo)
        files = _events(entry, EVENT_FILE_CHANGED)
        assert {e["target"] for e in files} == {"calc.py", "README.md"}
        for e in files:
            assert e["evidence"] == EVIDENCE_GIT_OBSERVED
            assert e["status"] == STATUS_UNKNOWN
        assert entry["files_source"] == "git_diff_inferred"

    def test_edit_tool_passed_bash_unknown(self, repo: Path):
        entry = _session(repo)
        tools = _events(entry, EVENT_TOOL_INVOKED)
        by_target = {e["target"]: e for e in tools}
        assert by_target["calc.py"]["status"] == STATUS_PASSED
        assert by_target["README.md"]["status"] == STATUS_PASSED
        bash = next(e for e in tools if e["action"].startswith("Bash:"))
        # Verification v2: a foreground Bash call reaching PostToolUse is Claude
        # Code's documented report that it succeeded -- agent_reported, not observed.
        assert bash["status"] == STATUS_PASSED
        assert bash["evidence"] == EVIDENCE_AGENT_REPORTED
        assert bash["metadata"]["outcome_source"] == "agent_reported"
        assert bash["metadata"]["command_kind"] == "test"
        assert bash["target"] == "python"

    def test_powershell_tool_is_recorded_as_a_command(self, repo: Path):
        # Claude Code's Windows shell tool has the same hook contract as Bash.
        _run(repo, "UserPromptSubmit", prompt="task")
        _run(repo, "PostToolUse", tool_name="PowerShell",
             tool_input={"command": "python -m pytest -q"}, tool_response={})
        _run(repo, "PostToolUseFailure", tool_name="PowerShell",
             tool_input={"command": "git status"}, error="Exit code 1")
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        ok, failed = _events(entry, EVENT_TOOL_INVOKED)
        assert ok["action"].startswith("PowerShell:") and ok["status"] == STATUS_PASSED
        assert ok["metadata"]["command_kind"] == "test"
        assert failed["status"] == STATUS_FAILED and failed["metadata"]["exit_code"] == 1
        assert entry["capture"]["tool_call_count"] == 2
        assert entry["capture"]["command_failure_count"] == 1

    def test_tool_failure_is_failed_without_error_text(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        _run(repo, "PostToolUseFailure", tool_name="Bash",
             tool_input={"command": "npm test"}, error="Command timed out RAW ERROR", error_code=None)
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        ev = _events(entry, EVENT_TOOL_INVOKED)[0]
        assert ev["status"] == STATUS_FAILED
        assert "RAW ERROR" not in _raw(repo)
        assert entry["capture"]["tool_failure_count"] == 1

    def test_shard_identity_is_external_partial(self, repo: Path):
        entry = _session(repo)
        receipt = build_shard_receipt(entry)
        assert receipt.agent == "Claude Code (external)"
        assert receipt.shard is not None
        assert receipt.shard.origin == ORIGIN_EXTERNAL_OBSERVED
        assert receipt.shard.capture_depth == CAPTURE_PARTIAL
        # _session() runs a "python -m pytest -q" Bash call (command_kind
        # "test") that reaches PostToolUse: Claude Code reports it succeeded.
        # That is the agent's report -- OpenShard never ran it or read stdout.
        assert receipt.status == "Passed"
        assert receipt.verification["source"] == "agent_reported"
        assert receipt.verification["observation_mode"] == "hook_tool_event"


# ---------------------------------------------------------------------------
# Files and paths
# ---------------------------------------------------------------------------


class TestFiles:
    def test_new_untracked_file_recorded_as_create(self, repo: Path):
        entry = _session(repo)
        detail = {f["path"]: f["change_type"] for f in entry["files_detail"]}
        assert detail == {"calc.py": "create", "README.md": "update"}
        assert entry["files_created"] == 1 and entry["files_updated"] == 1

    def test_commit_during_session_still_seen_via_start_head(self, repo: Path):
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="task")
        (repo / "new.py").write_text("x = 1\n", encoding="utf-8")
        _git(repo, "add", "new.py")
        _git(repo, "commit", "-q", "-m", "work")
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        assert [f["path"] for f in entry["files_detail"]] == ["new.py"]

    def test_openshard_store_never_counts_as_changed_file(self, repo: Path):
        # A repository that does not ignore .openshard/ must not see the
        # history store (or Claude's local settings) as the task's work.
        (repo / ".claude").mkdir()
        (repo / ".claude" / "settings.local.json").write_text("{}", encoding="utf-8")
        _run(repo, "UserPromptSubmit", prompt="task")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", "tracks local state")
        (repo / ".openshard" / "note.txt").write_text("x", encoding="utf-8")
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        assert entry["files_detail"] == []

    def test_paths_are_repo_relative_posix(self, repo: Path):
        sub = repo / "pkg" / "mod"
        sub.mkdir(parents=True)
        (sub / "a.py").write_text("", encoding="utf-8")
        _run(repo, "UserPromptSubmit", prompt="task")
        _run(repo, "PostToolUse", tool_name="Write", tool_input={"file_path": str(sub / "a.py")})
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        tool = _events(entry, EVENT_TOOL_INVOKED)[0]
        assert tool["target"] == "pkg/mod/a.py"
        assert "\\" not in tool["target"]

    def test_outside_repo_path_is_dropped_entirely(self, repo: Path, tmp_path: Path):
        outside = tmp_path / "secret-notes.txt"
        outside.write_text("x", encoding="utf-8")
        _run(repo, "UserPromptSubmit", prompt="task")
        _run(repo, "PostToolUse", tool_name="Edit", tool_input={"file_path": str(outside)})
        _run(repo, "Stop")
        raw = _raw(repo)
        assert "secret-notes" not in raw
        entry = _runs_lines(repo)[0]
        tool = _events(entry, EVENT_TOOL_INVOKED)[0]
        assert tool["target"] is None
        assert tool["metadata"].get("path_dropped") == "outside repository"

    def test_foreign_style_absolute_paths_are_dropped(self, repo: Path):
        assert ch._to_repo_relative("C:\\Users\\someone\\proj\\a.py", repo) is None
        assert ch._to_repo_relative("/home/someone/proj/a.py", repo) is None
        assert ch._to_repo_relative("", repo) is None
        assert ch._to_repo_relative(None, repo) is None

    def test_relative_path_is_anchored_at_repo_root(self, repo: Path):
        assert ch._to_repo_relative("src/x.py", repo) == "src/x.py"

    def test_nested_repo_relative_path_not_treated_as_opaque_secret(self, repo: Path):
        # Regression: sanitize_text's generic long-opaque-run pattern
        # (`[A-Za-z0-9_\-+/]{32,}`) counts "/" as part of the run, so any
        # ordinarily nested relative path with >= 32 non-dot characters
        # used to be dropped entirely by _to_repo_relative -> sanitize_text.
        long_nested = "evals/basic/bug_fix/fixtures/word_utils.py"
        assert len("evals/basic/bug_fix/fixtures/word_utils") >= 32  # would have tripped the old pattern
        assert ch._to_repo_relative(long_nested, repo) == long_nested

    def test_sanitize_path_still_rejects_real_secrets_and_absolute_paths(self):
        from openshard.safety.sanitize import sanitize_path

        assert sanitize_path("sk-ant-api03-abcdefgh12345678", 200) is None
        assert sanitize_path("AKIAABCDEFGHIJKLMNOP", 200) is None
        assert sanitize_path("api_key=abcdef123456", 200) is None
        assert sanitize_path("/etc/passwd", 200) is None
        assert sanitize_path("C:\\Users\\x\\secret.txt", 200) is None
        assert sanitize_path("src/pkg/mod/component.py", 200) == "src/pkg/mod/component.py"

    def test_hook_reported_files_used_when_git_unavailable(self, tmp_path: Path):
        root = tmp_path / "plain"
        root.mkdir()
        env = {"CLAUDE_PROJECT_DIR": str(root)}
        # A temp dir can sit under a real git checkout (a developer's home
        # directory, say); pin "no enclosing repository" so the write can
        # never escape *root*, and make every git call fail.
        with patch("openshard.adapters.claude_mcp_install.find_repo_root", return_value=None), \
             patch("openshard.adapters.claude_code_import.subprocess.run",
                   side_effect=FileNotFoundError("no git")):
            handle_claude_hook(_payload("UserPromptSubmit", root, prompt="task"), env=env)
            handle_claude_hook(_payload("PostToolUse", root, tool_name="Write",
                                        tool_input={"file_path": str(root / "made.py")}), env=env)
            handle_claude_hook(_payload("Stop", root), env=env)
        entry = _runs_lines(root)[0]
        assert entry["files_source"] == "claude_hook_reported"
        assert entry["files_detail"] == [
            {"path": "made.py", "change_type": "create", "summary": "reported by Claude Code hook",
             "attribution": "agent_reported", "pre_existing": False}
        ]
        fe = _events(entry, EVENT_FILE_CHANGED)[0]
        assert fe["evidence"] == EVIDENCE_AGENT_REPORTED

    def test_deeply_nested_edited_file_is_not_dropped_as_secret_like(self, repo: Path):
        """Regression: a real Edit under several nested directories used to
        vanish from the receipt entirely ("Changed 0 files").

        The repo-relative path (no dot, several "/"-joined segments) was
        long enough to match sanitize_text's generic "long opaque key-like
        run" secret pattern and get silently dropped -- both from the git
        diff and from the hook-reported fallback. See sanitize_path.
        """
        nested = repo / "evals" / "basic" / "bug_fix" / "fixtures"
        nested.mkdir(parents=True)
        (nested / "word_utils.py").write_text("def count_words(s):\n    return 0\n", encoding="utf-8")
        _git(repo, "add", "evals")
        _git(repo, "commit", "-q", "-m", "add fixture")
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="Fix the empty-string bug in word_utils.py and run its tests")
        (nested / "word_utils.py").write_text("def count_words(s):\n    return 1\n", encoding="utf-8")
        _run(repo, "PostToolUse", tool_name="Edit",
             tool_input={"file_path": str(nested / "word_utils.py"), "old_string": "0", "new_string": "1"})
        _run(repo, "PostToolUse", tool_name="Bash",
             tool_input={"command": "python -m pytest tests/test_bug_fix.py -q"},
             tool_response={"stdout": "3 passed", "stderr": ""})
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        assert entry["files_detail"] == [
            {
                "path": "evals/basic/bug_fix/fixtures/word_utils.py",
                "change_type": "update",
                # v0.4.4: the Edit hook (PostToolUse fires only on success) is the
                # positive signal, so git's diff row is attributed to the agent.
                "summary": "reported by Claude Code hook",
                "attribution": "agent_reported",
                "pre_existing": False,
            }
        ]
        assert entry["files_updated"] == 1
        edit_ev = next(e for e in _events(entry, EVENT_TOOL_INVOKED) if e["action"] == "tool Edit")
        assert edit_ev["target"] == "evals/basic/bug_fix/fixtures/word_utils.py"
        assert "path_dropped" not in edit_ev["metadata"]
        # The pytest command's outcome is only what Claude Code reported (a
        # foreground PostToolUse = succeeded): agent_reported, and the legacy
        # verification_passed boolean (OpenShard-run semantics) stays None.
        assert entry["verification_attempted"] is True
        assert entry["verification_passed"] is None
        receipt = build_shard_receipt(entry)
        assert receipt.checks_display == "1/1 passed"
        assert checks_label(receipt) == "1/1 passed (agent-reported)"
        assert set(receipt.files_touched) == {"evals/basic/bug_fix/fixtures/word_utils.py"}

    def test_deeply_nested_hook_reported_path_survives_git_unavailable(self, tmp_path: Path):
        """Same regression as above, but via the hook-reported fallback path
        (git unavailable) rather than git diff."""
        root = tmp_path / "plain"
        root.mkdir()
        env = {"CLAUDE_PROJECT_DIR": str(root)}
        nested_rel = "evals/basic/bug_fix/fixtures/word_utils.py"
        with patch("openshard.adapters.claude_mcp_install.find_repo_root", return_value=None), \
             patch("openshard.adapters.claude_code_import.subprocess.run",
                   side_effect=FileNotFoundError("no git")):
            handle_claude_hook(_payload("UserPromptSubmit", root, prompt="task"), env=env)
            handle_claude_hook(_payload("PostToolUse", root, tool_name="Write",
                                        tool_input={"file_path": str(root / nested_rel)}), env=env)
            handle_claude_hook(_payload("Stop", root), env=env)
        entry = _runs_lines(root)[0]
        assert entry["files_source"] == "claude_hook_reported"
        assert entry["files_detail"] == [
            {"path": nested_rel, "change_type": "create", "summary": "reported by Claude Code hook",
             "attribution": "agent_reported", "pre_existing": False}
        ]

    def test_no_absolute_paths_anywhere_in_record(self, repo: Path):
        _session(repo)
        raw = _raw(repo)
        assert str(repo) not in raw
        assert str(repo.resolve()) not in raw
        assert repo.resolve().as_posix() not in raw
        assert "transcript.jsonl" not in raw


# ---------------------------------------------------------------------------
# Privacy / secrets
# ---------------------------------------------------------------------------


class TestPrivacy:
    def test_secret_in_prompt_is_scrubbed(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt=f"Use {SECRET} to call the API and fix auth")
        raw = _raw(repo)
        assert SECRET not in raw
        assert "fix auth" in _runs_lines(repo)[0]["task"]

    def test_prompt_excerpt_is_bounded_and_only_first_prompt_kept(self, repo: Path):
        long_prompt = "refactor " * 200 + "UNIQUE_TAIL_MARKER"
        _run(repo, "UserPromptSubmit", prompt=long_prompt)
        _run(repo, "UserPromptSubmit", prompt="SECOND_PROMPT_MARKER please continue")
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        assert len(entry["task"]) <= 300
        raw = _raw(repo)
        assert "UNIQUE_TAIL_MARKER" not in raw
        assert "SECOND_PROMPT_MARKER" not in raw
        assert entry["capture"]["prompt_count"] == 2

    def test_no_transcript_file_content_or_assistant_text_stored(self, repo: Path):
        _session(repo)
        raw = _raw(repo)
        # The transcript's path is transient (staging buffer only), never on the record.
        for needle in ("RAW FILE CONTENT", "RAW STDOUT", "RAW ASSISTANT TEXT", "transcript_path",
                       "transcript.jsonl", ".claude/projects"):
            assert needle not in raw, needle
        entry = _runs_lines(repo)[0]
        for blocked in ("raw_prompt", "prompt_text", "transcript", "raw_transcript", "model_output",
                        "raw_file_content", "file_content", "raw_diff"):
            assert blocked not in entry

    def test_secret_in_bash_command_is_redacted(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        _run(repo, "PostToolUse", tool_name="Bash",
             tool_input={"command": f'curl -H "Authorization: Bearer {SECRET}" https://api.example.com'})
        _run(repo, "Stop")
        raw = _raw(repo)
        assert SECRET not in raw
        assert "Bearer" not in raw

    def test_summarize_command_shapes(self):
        action, target, kind = summarize_command("python -m pytest tests/ -q")
        assert action == "Bash: python -m pytest tests/ -q" and target == "python" and kind == "test"
        _, _, lint = summarize_command("ruff check .")
        assert lint == "lint"
        _, _, other = summarize_command("ls -la")
        assert other == "other"
        assert summarize_command(None) == ("Bash command", None, "other")
        long_action, _, _ = summarize_command("echo " + "x" * 500)
        assert len(long_action) <= len("Bash: ") + 100

    def test_no_environment_variables_stored(self, repo: Path):
        env = {"CLAUDE_PROJECT_DIR": str(repo), "MY_API_KEY": "topsecretvalue123", "HOME": "/home/x"}
        handle_claude_hook(_payload("UserPromptSubmit", repo, prompt="task"), env=env)
        raw = _raw(repo)
        assert "topsecretvalue123" not in raw
        assert "MY_API_KEY" not in raw

    def test_pasted_content_wrapper_is_not_part_of_the_task(self, repo: Path):
        prompt = '<pasted_content id="7ef4"> Act as an independent reviewer.\nDo not modify files.</pasted_content>'
        assert sanitize_task_excerpt(prompt) == "Act as an independent reviewer. Do not modify files."
        # Only a *leading* wrapper is transport; a tag quoted mid-prompt is text.
        assert sanitize_task_excerpt("explain <pasted_content> tags") == "explain <pasted_content> tags"
        _run(repo, "UserPromptSubmit", prompt=prompt)
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        assert entry["task"].startswith("Act as an independent reviewer.")
        assert "pasted_content" not in entry["task"] and "pasted_content" not in entry["task_title"]

    def test_task_excerpt_helper(self):
        assert sanitize_task_excerpt(None) is None

    def test_task_excerpt_skips_the_apps_own_notes_before_what_the_person_typed(self):
        """Seen live in a Claude chat: long <system-reminder> notes come first, so a cut landed inside one."""
        note = ("<system-reminder>This session can reach the connected device via device_list_dir / "
                "device_stage_files / device_commit_files, but no folder is connected yet. " + "You can ask. " * 40
                + "</system-reminder>")
        typed = "Add one blank line to the end of README.md and push."
        prompt = note + "<system-reminder>Context the user's app attached to this message:</system-reminder>\n" + typed
        assert sanitize_task_excerpt(prompt) == typed
        assert sanitize_task_excerpt(note) is None
        assert sanitize_task_excerpt("   ") is None
        assert sanitize_task_excerpt("a\x00b\n\tc") == "a b c"
        assert sanitize_task_excerpt("Fix\nthe   bug") == "Fix the bug"


# ---------------------------------------------------------------------------
# Interrupted / duplicated / concurrent-ish hook delivery
# ---------------------------------------------------------------------------


class TestRobustness:
    def test_interrupted_session_keeps_last_snapshot_honestly(self, repo: Path, receipt_scope: str):
        entry = _session(repo, end=False)
        assert entry["capture"]["session_end_observed"] is False
        assert _events(entry, EVENT_RUN_COMPLETED) == []
        assert len(_events(entry, EVENT_TOOL_INVOKED)) == 3  # folded at Stop
        if receipt_scope == "session":
            assert entry["capture"]["status"] == "in_progress"
            assert buffer_path(repo.resolve(), SID).exists()
        else:  # the turn completed and is sealed; the session end is still not claimed
            assert entry["capture"]["status"] == "turn_completed"
            assert entry["capture"]["turn_sealed_at"]
            assert not buffer_path(repo.resolve(), SID).exists()

    def test_tool_hooks_snapshot_periodically_without_stop(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")  # snapshots at record creation
        (repo / "a.py").write_text("", encoding="utf-8")
        # Within the interval a tool hook only stages...
        out1 = _run(repo, "PostToolUse", tool_name="Write", tool_input={"file_path": str(repo / "a.py")})
        assert out1.action == "buffered"
        assert _events(_runs_lines(repo)[0], EVENT_TOOL_INVOKED) == []
        # ...once the interval has elapsed since the last snapshot, it folds.
        path = buffer_path(repo.resolve(), SID)
        buf = json.loads(path.read_text(encoding="utf-8"))
        buf["last_fold_at"] = "2000-01-01T00:00:00Z"
        path.write_text(json.dumps(buf), encoding="utf-8")
        out2 = _run(repo, "PostToolUse", tool_name="Write", tool_input={"file_path": str(repo / "a.py")})
        assert out2.action == "record_updated"
        entry = _runs_lines(repo)[0]
        assert len(_events(entry, EVENT_TOOL_INVOKED)) == 2
        assert [f["path"] for f in entry["files_detail"]] == ["a.py"]
        # And the very next one stages again.
        out3 = _run(repo, "PostToolUse", tool_name="Write", tool_input={"file_path": str(repo / "a.py")})
        assert out3.action == "buffered"

    def test_repeated_session_end_does_not_duplicate_record(self, repo: Path):
        _session(repo)
        _run(repo, "SessionEnd", reason="prompt_input_exit")
        _run(repo, "SessionEnd", reason="prompt_input_exit")
        assert len(_runs_lines(repo)) == 1

    def test_late_stop_after_session_end_never_mutates_the_ended_receipt(self, repo: Path, receipt_scope: str):
        entry = _session(repo)
        before = _raw(repo)
        out = _run(repo, "Stop")  # a background Stop finishing after SessionEnd
        # The ended receipt is immutable (it may already be synced); a hook
        # with no work right after the end is ignored: no segment is opened.
        assert out.action == "ignored" and "ended" in out.detail
        assert _raw(repo) == before
        assert not buffer_path(repo.resolve(), SID).exists()  # no spurious segment opened
        assert len(_runs_lines(repo)) == 1
        assert _runs_lines(repo)[0]["receipt_id"] == entry["receipt_id"]

    def test_a_tool_hook_long_after_the_end_opens_a_resumed_segment(self, repo: Path):
        entry = _session(repo)
        ended_at = datetime.fromisoformat(entry["capture"]["last_activity_at"].replace("Z", "+00:00"))
        later = (ended_at + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        tool = ch.ReducedHookPayload(event="PostToolUse", session_id=SID, tool_name="Bash", tool_kind="command",
                                     command_action="Bash: ls", command_kind="other")
        out = ch.apply_reduced_hook(tool, repo.resolve(), at=later)  # resumed without a SessionStart seen
        assert out.action == "buffered"  # a new segment, not the ended receipt
        assert buffer_path(repo.resolve(), SID).exists()

    def test_duplicate_tool_payload_counts_twice_but_one_record(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        payload = _payload("PostToolUse", repo, tool_name="Bash", tool_input={"command": "ls"})
        env = {"CLAUDE_PROJECT_DIR": str(repo)}
        handle_claude_hook(payload, env=env)
        handle_claude_hook(payload, env=env)
        _run(repo, "Stop")
        lines = _runs_lines(repo)
        assert len(lines) == 1
        assert lines[0]["capture"]["tool_call_count"] == 2

    def test_event_buffer_is_bounded(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        for _ in range(ch._MAX_BUFFERED_EVENTS + 25):
            _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "ls"})
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        # Staged hook events are capped; git file events (max 20) are added on top.
        assert len(entry["events"]) <= ch._MAX_BUFFERED_EVENTS + 20
        assert entry["capture"]["tool_call_count"] == ch._MAX_BUFFERED_EVENTS + 25
        # Nothing past the cap is lost: the oldest events after the opening
        # window move to the local event log, and the newest stay on the record.
        capture = entry["capture"]
        assert capture["hook_events_dropped"] == 0
        assert "dropped_hook_events" not in [r["kind"] for r in capture["completeness"]["reasons"]]
        log = repo / capture["event_log"]
        archived = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        assert len(archived) == capture["hook_events_archived"] > 0
        kept = [e for e in entry["events"] if e["event_type"] == "tool.invoked"]
        assert len(kept) + len([e for e in archived if e["event_type"] == "tool.invoked"]) == ch._MAX_BUFFERED_EVENTS + 25
        assert entry["events"][0]["event_type"] == "session.started"  # the opening window is kept
        assert len({e["event_id"] for e in archived} & {e["event_id"] for e in entry["events"]}) == 0

    def test_corrupt_buffer_is_replaced_not_fatal(self, repo: Path):
        _run(repo, "SessionStart", source="startup")
        buffer_path(repo.resolve(), SID).write_text("{not json", encoding="utf-8")
        out = _run(repo, "UserPromptSubmit", prompt="task")
        assert out.action == "record_created"

    def test_malformed_runs_line_is_preserved(self, repo: Path):
        store = repo / ".openshard"
        store.mkdir()
        (store / "runs.jsonl").write_text('{"legacy": true}\nnot json at all\n', encoding="utf-8")
        _run(repo, "UserPromptSubmit", prompt="task")
        _run(repo, "Stop")
        _run(repo, "SessionEnd", reason="other")
        raw = _raw(repo).splitlines()
        assert raw[0] == '{"legacy": true}'
        assert raw[1] == "not json at all"
        assert len(raw) == 3
        assert json.loads(raw[2])["capture"]["session_id"] == SID

    def test_stale_buffer_swept_on_next_session_start(self, repo: Path, receipt_scope: str):
        if receipt_scope == "session":
            _session(repo, end=False)
        else:  # a sealed turn leaves no buffer: the turn still open (no Stop) is what goes stale
            _run(repo, "SessionStart", source="startup")
            _run(repo, "UserPromptSubmit", prompt="Add a calculator module with unit tests")
            _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={})
            _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={})
        path = buffer_path(repo.resolve(), SID)
        buf = json.loads(path.read_text(encoding="utf-8"))
        buf["last_activity_at"] = "2000-01-01T00:00:00Z"
        # Add an unflushed tool event so the sweep visibly recovers evidence.
        buf["events"].append(dict(buf["events"][-1], event_id="recovered-evt", event_type="tool.invoked"))
        path.write_text(json.dumps(buf), encoding="utf-8")
        _run(repo, "SessionStart", session_id=SID2, source="startup")
        assert not path.exists()
        lines = _runs_lines(repo)
        assert len(lines) == 1
        assert lines[0]["capture"]["session_end_observed"] is False
        assert any(e["event_id"] == "recovered-evt" for e in lines[0]["events"])

    def test_an_idle_sealed_receipt_says_so_and_resumed_work_is_not_idle(self, repo: Path, receipt_scope: str):
        # Seen live: a checkout left for an hour read "in progress (no turn completed yet)".
        _run(repo, "UserPromptSubmit", prompt="task")
        _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={})
        path = buffer_path(repo.resolve(), SID)
        buf = json.loads(path.read_text(encoding="utf-8"))
        buf["last_activity_at"] = "2000-01-01T00:00:00Z"
        path.write_text(json.dumps(buf), encoding="utf-8")
        assert sweep_stale_buffers(repo.resolve()) == [SID]
        sealed = _runs_lines(repo)[0]
        assert sealed["capture"]["status"] == "idle"
        assert sealed["capture"]["idle_sealed_at"]
        kinds = [r["kind"] for r in sealed["capture"]["completeness"]["reasons"]]
        assert kinds == ["session_end_not_observed", "session_idle_sealed"]
        assert "Sealed after 60 min without activity" in sealed["summary"]
        # The session comes back: the sealed Receipt stays sealed, and the work
        # continues in a new segment that names it and is not idle.
        _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={})
        _run(repo, "Stop")
        first, resumed = _runs_lines(repo)
        assert first["receipt_id"] == sealed["receipt_id"] and first["capture"]["status"] == "idle"
        assert resumed["capture"]["resumed_from_receipt_id"] == sealed["receipt_id"]
        # Its own Stop seals a turn Receipt; a session Receipt stays open.
        assert resumed["capture"]["status"] == ("in_progress" if receipt_scope == "session" else "turn_completed")
        assert "idle_sealed_at" not in resumed["capture"]
        assert "session_idle_sealed" not in [r["kind"] for r in resumed["capture"]["completeness"]["reasons"]]

    def test_an_idle_seal_alone_does_not_make_no_checks_unknown(self, repo: Path):
        # Seen live: most "unknown" Receipts were idle-sealed sessions that simply ran
        # no check. Every hook up to the seal arrived, so "no check" is a real "not run".
        _run(repo, "UserPromptSubmit", prompt="task")
        _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={})
        path = buffer_path(repo.resolve(), SID)
        buf = json.loads(path.read_text(encoding="utf-8"))
        buf["last_activity_at"] = "2000-01-01T00:00:00Z"
        path.write_text(json.dumps(buf), encoding="utf-8")
        assert sweep_stale_buffers(repo.resolve()) == [SID]
        sealed = _runs_lines(repo)[0]
        assert sealed["capture"]["completeness"]["status"] == "incomplete"
        assert sealed["verification"]["status"] == "not_run"
        assert "capture_events_lost" not in sealed["verification"]["incomplete_reasons"]

    def test_dropped_events_in_an_idle_sealed_session_still_make_no_checks_unknown(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={})
        path = buffer_path(repo.resolve(), SID)
        buf = json.loads(path.read_text(encoding="utf-8"))
        buf["last_activity_at"] = "2000-01-01T00:00:00Z"
        buf["dropped_events"] = 3
        path.write_text(json.dumps(buf), encoding="utf-8")
        assert sweep_stale_buffers(repo.resolve()) == [SID]
        sealed = _runs_lines(repo)[0]
        assert sealed["verification"]["status"] == "unknown"
        assert "capture_events_lost" in sealed["verification"]["incomplete_reasons"]

    def test_harness_notifications_are_not_prompts(self, repo: Path):
        # Seen live: a sub-agent's report arrived as UserPromptSubmit and counted as a second prompt.
        _run(repo, "UserPromptSubmit", prompt="Fix the parser")
        _run(repo, "UserPromptSubmit", prompt="<task-notification>\n<task-id>b4zork0k9</task-id>\n</task-notification>")
        _run(repo, "UserPromptSubmit", prompt='<agent-message from="af615c336031ce29a">\n[Subagent hand-back] report')
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        capture = entry["capture"]
        assert capture["prompt_count"] == 1
        assert capture["agent_notification_count"] == 2
        assert entry["task"].startswith("Fix the parser")
        assert "2 agent notification(s) delivered (not counted as prompts)" in entry["summary"]
        assert "b4zork0k9" not in json.dumps(entry) and "Subagent hand-back" not in json.dumps(entry)
        actions = [e["action"] for e in entry["events"] if e["event_type"] == "session.activity"]
        assert actions.count("agent notification delivered") == 2

    def test_a_notification_first_never_becomes_the_task(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="<task-notification><task-id>x</task-id></task-notification>")
        _run(repo, "UserPromptSubmit", prompt="The real request")
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        assert entry["task"] == "The real request" and entry["capture"]["prompt_count"] == 1

    def test_sweep_leaves_fresh_and_ended_buffers_alone(self, repo: Path):
        _run(repo, "SessionStart", source="startup")
        assert sweep_stale_buffers(repo.resolve()) == []
        assert buffer_path(repo.resolve(), SID).exists()

    def test_handler_never_raises(self, repo: Path):
        with patch.object(ch, "_load_or_create_buffer", side_effect=RuntimeError("boom")):
            out = _run(repo, "Stop")
        assert out.action == "error"
        assert "boom" not in out.detail  # only the exception class name

    def test_stream_runner_handles_empty_and_bad_input(self, repo: Path):
        import io
        assert run_hook_from_stream(io.BytesIO(b""), env={}).action == "ignored"
        assert run_hook_from_stream(io.StringIO("nope"), env={}).action == "ignored"

        class Broken:
            def read(self):
                raise OSError("closed")

        assert run_hook_from_stream(Broken(), env={}).action == "ignored"


# ---------------------------------------------------------------------------
# Visible through the existing history / receipt / retrieval layer
# ---------------------------------------------------------------------------


class TestHistoryIntegration:
    def test_visible_via_list_and_get(self, repo: Path):
        entry = _session(repo)
        shards = list_shards(repo_path=repo)
        assert [s.shard_id for s in shards] == [entry["shard_id"]]
        shard = get_shard(entry["shard_id"], repo_path=repo)
        assert shard.agent == "Claude Code (external)"
        assert shard.task_short.startswith("Add a calculator")

    def test_receipt_is_the_normal_receipt(self, repo: Path):
        entry = _session(repo)
        receipt = get_receipt(entry["shard_id"], repo_path=repo)
        assert receipt.run_id == entry["run_id"]
        assert receipt.attempt_number == 1
        assert set(receipt.files_touched) == {"calc.py", "README.md"}
        assert {e.event_id for e in receipt.events} == {e["event_id"] for e in entry["events"]}
        assert receipt.checks_display == "1/1 passed"
        assert receipt.verification["source"] == "agent_reported"
        assert receipt.cost_display == "Not recorded"
        by_run = get_receipt(run_id=entry["run_id"], repo_path=repo)
        assert by_run.shard_id == entry["shard_id"]

    def test_events_from_entry_uses_embedded_events_verbatim(self, repo: Path):
        entry = _session(repo)
        derived = events_from_entry(entry)
        assert {e.event_id for e in derived} == {e["event_id"] for e in entry["events"]}

    def test_search_history_finds_it(self, repo: Path):
        entry = _session(repo)
        hits = search_history("calculator", repo_path=repo)
        assert [h.shard.shard_id for h in hits] == [entry["shard_id"]]

    def test_relevant_context_finds_it_for_related_task(self, repo: Path):
        entry = _session(repo)
        ctx = relevant_context("add subtraction to the calculator module", repo_path=repo)
        assert [m.shard.shard_id for m in ctx.matches] == [entry["shard_id"]]
        assert "calc.py" in ctx.context_text
        assert "RAW" not in ctx.context_text
        unrelated = relevant_context("rotate kubernetes certificates", repo_path=repo)
        assert unrelated.matches == []

    def test_load_runs_coercion_keeps_capture_block(self, repo: Path):
        from openshard.history.metrics import load_runs

        _session(repo)
        runs = load_runs(repo)
        assert runs[0]["capture"]["session_id"] == SID
        assert runs[0]["content_hash"].startswith("sha256:")

    def test_build_hook_entry_direct_is_coerced(self, repo: Path):
        buf = ch._new_buffer(SID, repo, "SessionStart")
        buf["task"] = "x"
        entry = build_hook_entry(buf, repo)
        assert entry["content_hash"].startswith("sha256:")
        assert entry["schema_version"] == "1.2"


class TestCwdIndependence:
    def test_does_not_depend_on_process_cwd(self, repo: Path, tmp_path: Path):
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        orig = os.getcwd()
        os.chdir(elsewhere)
        try:
            _session(repo)
        finally:
            os.chdir(orig)
        assert (repo / ".openshard" / "runs.jsonl").exists()
        assert not (elsewhere / ".openshard").exists()


# ---------------------------------------------------------------------------
# PR6: task completion independent of SessionEnd
# ---------------------------------------------------------------------------


class TestTaskCompletion:
    def test_stop_makes_task_completed_without_session_end(self, repo: Path):
        entry = _session(repo, end=False)
        assert entry["capture"]["session_end_observed"] is False
        assert entry["capture"]["task_status"] == "turn_completed"
        receipt = build_shard_receipt(entry)
        assert receipt.task_completion == "Turn completed (unverified)"
        out = render_compact_shard_receipt(receipt)
        assert "Turn completed (unverified)" in out

    def test_in_progress_before_any_stop(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        entry = _runs_lines(repo)[0]
        assert entry["capture"]["task_status"] == "in_progress"
        receipt = build_shard_receipt(entry)
        assert receipt.task_completion == "In progress"

    @pytest.mark.session_receipts("SessionEnd updating an open session Receipt; a turn Receipt is sealed at Stop")
    def test_session_end_metadata_arrives_later_without_changing_task_status(self, repo: Path):
        entry = _session(repo, end=False)
        assert entry["capture"]["task_status"] == "turn_completed"
        _run(repo, "SessionEnd", reason="other")
        after = _runs_lines(repo)[0]
        assert after["capture"]["task_status"] == "turn_completed"
        assert after["capture"]["session_end_observed"] is True

    def test_repeated_stop_is_idempotent_on_task_status(self, repo: Path, receipt_scope: str):
        _run(repo, "UserPromptSubmit", prompt="task")
        _run(repo, "Stop")
        _run(repo, "Stop")
        lines = _runs_lines(repo)
        assert len(lines) == 1  # a repeated Stop with no work opens no turn Receipt
        entry = lines[0]
        assert entry["capture"]["task_status"] == "turn_completed"
        assert entry["capture"]["turn_count"] == (2 if receipt_scope == "session" else 1)

    def test_checks_still_not_run_when_turn_completed(self, repo: Path):
        entry = _session(repo, with_tools=False, end=False)
        receipt = build_shard_receipt(entry)
        assert receipt.checks_display == "Not run"
        assert receipt.task_completion == "Turn completed (unverified)"  # completion != verification

    def test_agent_reported_check_when_turn_completed(self, repo: Path):
        # with_tools=True (default) drives a "python -m pytest -q" Bash call
        # that Claude Code reports as succeeded (foreground PostToolUse).
        entry = _session(repo, end=False)
        receipt = build_shard_receipt(entry)
        assert checks_label(receipt) == "1/1 passed (agent-reported)"
        assert receipt.task_completion == "Turn completed (unverified)"  # completion != verification


# ---------------------------------------------------------------------------
# PR6: task-boundary duration (first prompt -> most recent Stop)
# ---------------------------------------------------------------------------


class TestDuration:
    def test_duration_absent_before_any_stop(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        entry = _runs_lines(repo)[0]
        assert "duration_seconds" not in entry

    def test_duration_present_and_non_negative_after_stop(self, repo: Path):
        entry = _session(repo, end=False)
        assert entry["duration_seconds"] is not None
        assert entry["duration_seconds"] >= 0
        receipt = build_shard_receipt(entry)
        assert receipt.duration_seconds is not None
        out = render_compact_shard_receipt(receipt)
        assert "Duration" in out


# ---------------------------------------------------------------------------
# PR6: status-line payload parsing
# ---------------------------------------------------------------------------


class TestStatusPayloadParsing:
    def test_extracts_model_cost_tokens(self):
        data = {
            "session_id": SID,
            "cwd": "/repo",
            "model": {"id": "claude-sonnet-5", "display_name": "Claude Sonnet 5"},
            "cost": {"total_cost_usd": 0.42},
            "context_window": {
                "current_usage": {
                    "input_tokens": 100,
                    "output_tokens": 20,
                    "cache_creation_input_tokens": 5,
                    "cache_read_input_tokens": 3,
                }
            },
        }
        p = extract_status_payload(data)
        assert p is not None
        assert p.model_id == "claude-sonnet-5"
        assert p.cost_total_usd == 0.42
        assert p.tokens_input == 100
        assert p.tokens_output == 20
        assert p.tokens_cache_creation == 5
        assert p.tokens_cache_read == 3

    def test_missing_or_invalid_session_id_returns_none(self):
        assert extract_status_payload({"cwd": "/repo"}) is None
        assert extract_status_payload({"session_id": 123}) is None
        assert extract_status_payload({"session_id": "../../etc/passwd"}) is None

    def test_malformed_nested_objects_are_ignored_not_fatal(self):
        p = extract_status_payload({
            "session_id": SID, "model": "not-a-dict", "cost": "nope",
            "context_window": {"current_usage": "nope"},
        })
        assert p is not None
        assert p.model_id is None
        assert p.cost_total_usd is None
        assert p.tokens_input is None

    def test_bool_values_never_treated_as_numbers(self):
        p = extract_status_payload({"session_id": SID, "cost": {"total_cost_usd": True}})
        assert p is not None
        assert p.cost_total_usd is None

    def test_status_line_text_prefers_folder_and_model(self):
        text = ch._status_line_text({"cwd": "/home/dev/myrepo", "model": {"display_name": "Claude Sonnet 5"}})
        assert text == "myrepo · Claude Sonnet 5"

    def test_status_line_text_handles_windows_path(self):
        text = ch._status_line_text({"cwd": "C:\\Users\\dev\\myrepo", "model": {"display_name": "Claude Sonnet 5"}})
        assert text == "myrepo · Claude Sonnet 5"

    def test_status_line_text_never_raises_on_garbage(self):
        assert ch._status_line_text({}) == ""
        assert ch._status_line_text({"cwd": 123, "model": []}) == ""


# ---------------------------------------------------------------------------
# Session git outcome: end HEAD, session-created commits, their PR
# ---------------------------------------------------------------------------


def _head(repo: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()


def _projected(entry: dict) -> dict:
    return receipt_to_dict(build_shard_receipt(entry), extended=True)


class TestSessionGitOutcome:
    def _commit_mid_session(self, repo: Path, *, corroborate: bool = True, amend: bool = False) -> str:
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="add feature and commit")
        (repo / "feature.py").write_text("x = 1\n", encoding="utf-8")
        _git(repo, "add", "feature.py")
        _git(repo, "commit", "-q", "-m", "feature")
        if amend:
            _git(repo, "commit", "-q", "--amend", "-m", "feature (amended)")
        if corroborate:  # the agent's own Bash tool call that made the commit
            _run(repo, "PostToolUse", tool_name="Bash",
                 tool_input={"command": "git add feature.py && git commit -m feature"})
        _run(repo, "Stop")
        return _head(repo)

    def _shift_buffer_back(self, repo: Path, seconds: int) -> None:
        """Pretend the session's hooks all happened *seconds* earlier (it then went idle)."""
        path = buffer_path(repo.resolve(), SID)
        buf = json.loads(path.read_text(encoding="utf-8"))

        def back(stamp: str) -> str:
            t = datetime.fromisoformat(stamp.replace("Z", "+00:00")) - timedelta(seconds=seconds)
            return t.strftime("%Y-%m-%dT%H:%M:%SZ")

        for key in ("started_at", "last_activity_at"):
            buf[key] = back(buf[key])
        buf["git_write_at"] = [back(s) for s in buf.get("git_write_at") or []]
        path.write_text(json.dumps(buf), encoding="utf-8")

    def test_an_uncorroborated_commit_is_not_the_sessions(self, repo: Path):
        # Committed during the window, but no git command in the agent's own
        # tool calls: another session or a person may have made it.
        self._commit_mid_session(repo, corroborate=False)
        _run(repo, "SessionEnd", reason="prompt_input_exit")
        entry = _runs_lines(repo)[0]
        assert entry["session_commits"]["shas"] == [] and _projected(entry)["commit"] is None

    def test_no_reflog_means_session_commits_are_unknown(self, repo: Path):
        _git(repo, "config", "core.logAllRefUpdates", "false")
        for log in (repo / ".git" / "logs").rglob("*"):
            if log.is_file():
                log.unlink()
        self._commit_mid_session(repo)
        _run(repo, "SessionEnd", reason="prompt_input_exit")
        entry = _runs_lines(repo)[0]
        assert entry["git_end_head"] == _head(repo)
        assert "session_commits" not in entry  # unknown, never an empty "no commits" list
        assert _projected(entry)["commit"] is None

    def test_a_rebase_pick_of_an_earlier_commit_is_not_claimed(self, repo: Path):
        _git(repo, "checkout", "-q", "-b", "mine")
        (repo / "mine.py").write_text("x\n", encoding="utf-8")
        _git(repo, "add", "mine.py")
        _git(repo, "commit", "-q", "-m", "made by a person before the session")
        _git(repo, "checkout", "-q", "-")
        (repo / "base.py").write_text("x\n", encoding="utf-8")
        _git(repo, "add", "base.py")
        _git(repo, "commit", "-q", "-m", "base moved on")
        _git(repo, "checkout", "-q", "mine")
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="rebase my branch")
        _git(repo, "rebase", "-q", "master" if (repo / ".git" / "refs" / "heads" / "master").exists() else "main")
        _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "git rebase main"})
        _run(repo, "Stop")
        _run(repo, "SessionEnd", reason="other")
        entry = _runs_lines(repo)[0]
        assert entry["session_commits"]["shas"] == []  # under-counted, never fabricated
        assert _projected(entry)["commit"] is None

    def test_a_corroborated_true_merge_is_the_result(self, repo: Path):
        _git(repo, "checkout", "-q", "-b", "side")
        (repo / "side.py").write_text("x\n", encoding="utf-8")
        _git(repo, "add", "side.py")
        subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "-m",
                        "side work"], cwd=repo, check=True, capture_output=True,
                       env={**os.environ, "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"})
        _git(repo, "checkout", "-q", "-")
        (repo / "main.py").write_text("x\n", encoding="utf-8")
        _git(repo, "add", "main.py")
        # Made long before the session, so only the merge is the session's.
        subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "-m",
                        "main work"], cwd=repo, check=True, capture_output=True,
                       env={**os.environ, "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"})
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="merge side")
        _git(repo, "merge", "-q", "--no-ff", "--no-edit", "side")  # reflog: "merge side: Merge made by ..."
        _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "git merge --no-ff side"})
        _run(repo, "Stop")
        _run(repo, "SessionEnd", reason="other")
        entry = _runs_lines(repo)[0]
        assert entry["session_commits"]["shas"] == [_head(repo)]
        assert _projected(entry)["commit"] == _head(repo)

    def test_an_amended_commit_is_the_result(self, repo: Path):
        head = self._commit_mid_session(repo, amend=True)
        _run(repo, "SessionEnd", reason="prompt_input_exit")
        entry = _runs_lines(repo)[0]
        assert entry["session_commits"]["shas"] == [head] and _projected(entry)["commit"] == head

    def test_a_fast_forward_pull_of_someone_elses_commit_is_never_the_result(self, repo: Path, tmp_path: Path):
        teammate = tmp_path / "teammate"
        subprocess.run(["git", "clone", "-q", str(repo), str(teammate)], check=True, capture_output=True)
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="sync with upstream")
        (teammate / "theirs.py").write_text("x\n", encoding="utf-8")
        _git(teammate, "add", "theirs.py")
        _git(teammate, "commit", "-q", "-m", "a teammate's work")  # during the session, elsewhere
        theirs = _head(teammate)
        _git(repo, "fetch", "-q", str(teammate), "HEAD")
        _git(repo, "merge", "-q", "--ff-only", "FETCH_HEAD")  # reflog: "merge FETCH_HEAD: Fast-forward"
        # Even with the agent's own git command as corroboration, a fast-forward creates nothing.
        _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "git merge --ff-only FETCH_HEAD"})
        _run(repo, "Stop")
        _run(repo, "SessionEnd", reason="other")
        entry = _runs_lines(repo)[0]
        assert entry["git_end_head"] == theirs
        assert entry["session_commits"]["shas"] == []
        assert _projected(entry)["commit"] is None

    @pytest.mark.session_receipts("idle-sweeps a session Receipt left open after its Stop")
    def test_a_manual_commit_after_the_session_went_idle_is_not_the_sessions(self, repo: Path):
        self._commit_mid_session(repo)
        self._shift_buffer_back(repo, 3 * 3600)  # the session's activity was hours ago
        (repo / "later.py").write_text("x\n", encoding="utf-8")
        _git(repo, "add", "later.py")
        _git(repo, "commit", "-q", "-m", "made by hand later")
        assert sweep_stale_buffers(repo, max_age_seconds=60)  # the idle sweep finalises now
        entry = _runs_lines(repo)[0]
        assert entry["git_end_head"] == _head(repo)
        assert _head(repo) not in entry["session_commits"]["shas"]
        assert _projected(entry)["commit"] is None

    def test_session_created_commit_is_the_projected_commit(self, repo: Path, receipt_scope: str):
        start = _head(repo)
        head = self._commit_mid_session(repo)
        stopped = _runs_lines(repo)[0]
        if receipt_scope == "session":
            # Not on an ordinary turn: the git outcome is a finalisation step only.
            assert "git_end_head" not in stopped and _projected(stopped)["commit"] is None
        _run(repo, "SessionEnd", reason="prompt_input_exit")
        entry = _runs_lines(repo)[0]
        if receipt_scope == "turn":  # the turn's Stop is its finalisation; the SessionEnd changes nothing
            assert entry == stopped
        assert entry["git_head_commit_hash"] == start
        assert entry["git_end_head"] == head
        assert entry["session_commits"] == {"source": "git_observed", "shas": [head], "truncated": False}
        projected = _projected(entry)
        assert projected["commit"] == head and projected["base_commit"] == start
        assert projected["pr_url"] is None  # no PR lookup in the test suite (OPENSHARD_PR_LOOKUP=off)

    def test_no_commit_means_no_projected_commit(self, repo: Path):
        entry = _session(repo)
        assert entry["git_end_head"] == entry["git_head_commit_hash"]
        assert entry["session_commits"]["shas"] == []
        assert _projected(entry)["commit"] is None

    def test_a_head_that_only_moved_is_never_the_result(self, repo: Path):
        start = _head(repo)
        _git(repo, "checkout", "-q", "-b", "other")
        (repo / "old.py").write_text("x\n", encoding="utf-8")
        _git(repo, "add", "old.py")
        _git(repo, "commit", "-q", "-m", "pre-existing work", "--date=2000-01-01T00:00:00Z")
        subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "--amend",
                        "--no-edit"], cwd=repo, check=True, capture_output=True,
                       env={**os.environ, "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"})
        old = _head(repo)
        _git(repo, "checkout", "-q", "-")
        assert _head(repo) == start
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="look at the other branch")
        _git(repo, "checkout", "-q", "other")  # HEAD moves to a commit older than the session
        _run(repo, "Stop")
        _run(repo, "SessionEnd", reason="other")
        entry = _runs_lines(repo)[0]
        assert entry["git_end_head"] == old
        assert entry["session_commits"]["shas"] == []
        assert _projected(entry)["commit"] is None

    def test_inline_hooks_never_look_up_a_pr(self, repo: Path, monkeypatch):
        monkeypatch.setenv("OPENSHARD_PR_LOOKUP", "on")
        monkeypatch.setattr(ch, "_PR_LOOKUP_ENABLED", False)  # an in-process hook, not the service
        monkeypatch.setattr(ch, "_gh_pull_request", lambda *a: pytest.fail("gh called on the hook path"))
        self._commit_mid_session(repo)
        _run(repo, "SessionEnd", reason="prompt_input_exit")
        assert "pull_request" not in _runs_lines(repo)[0]

    def test_pr_url_only_when_its_head_is_a_session_commit(self, repo: Path, monkeypatch):
        monkeypatch.setenv("OPENSHARD_PR_LOOKUP", "on")
        monkeypatch.setattr(ch, "_PR_LOOKUP_ENABLED", True)  # as in the capture service worker
        calls: list[tuple] = []

        def fake_pr(root, branch, commits):
            calls.append((branch, set(commits)))
            head = next(iter(commits))
            return {"url": "https://github.com/acme/widget/pull/7", "number": 7, "head": head, "source": "gh_observed"}

        monkeypatch.setattr(ch, "_gh_pull_request", fake_pr)
        head = self._commit_mid_session(repo)
        _run(repo, "SessionEnd", reason="prompt_input_exit")
        entry = _runs_lines(repo)[0]
        assert calls and calls[0][1] == {head}
        assert entry["pull_request"]["head"] == head and entry["pull_request"]["source"] == "gh_observed"
        assert _projected(entry)["pr_url"] == "https://github.com/acme/widget/pull/7"

    def test_gh_lookup_matches_head_ref_oid_and_fails_closed(self, repo: Path, monkeypatch):
        import shutil

        head = "a" * 40
        rows = [{"number": 3, "url": "https://github.com/acme/widget/pull/3", "headRefOid": "b" * 40},
                {"number": 4, "url": "https://github.com/acme/widget/pull/4", "headRefOid": head}]

        class _Proc:
            def __init__(self, code: int, out: str):
                self.returncode, self.stdout = code, out

        monkeypatch.setattr(shutil, "which", lambda name: "gh")
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Proc(0, json.dumps(rows)))
        pr = ch._gh_pull_request(repo, "feature", {head})
        assert pr == {"url": "https://github.com/acme/widget/pull/4", "number": 4, "head": head,
                      "source": "gh_observed"}
        assert ch._gh_pull_request(repo, "feature", {"c" * 40}) is None
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Proc(1, ""))
        assert ch._gh_pull_request(repo, "feature", {head}) is None
        monkeypatch.setattr(shutil, "which", lambda name: None)
        assert ch._gh_pull_request(repo, "feature", {head}) is None

    # -- headless robustness: SessionEnd may never arrive, or arrive while git/gh cannot run --

    def _service_mode(self, monkeypatch, prs: list) -> list:
        """Run as the capture service worker; ``gh`` answers from *prs* in turn (last one repeats)."""
        monkeypatch.setenv("OPENSHARD_PR_LOOKUP", "on")
        monkeypatch.setattr(ch, "_PR_LOOKUP_ENABLED", True)
        calls: list[set] = []

        def fake_pr(root, branch, commits):
            calls.append(set(commits))
            number = prs[min(len(calls), len(prs)) - 1]
            if number is None:
                return None
            return {"url": f"https://github.com/acme/widget/pull/{number}", "number": number,
                    "head": next(iter(commits)), "source": "gh_observed"}

        monkeypatch.setattr(ch, "_gh_pull_request", fake_pr)
        return calls

    def test_service_stop_stamps_commit_and_pr_without_session_end(self, repo: Path, monkeypatch):
        calls = self._service_mode(monkeypatch, [401])
        head = self._commit_mid_session(repo)  # ends with a Stop; no SessionEnd ever arrives
        entry = _runs_lines(repo)[0]
        assert entry["capture"]["session_end_observed"] is False
        assert entry["git_end_head"] == head and entry["session_commits"]["shas"] == [head]
        assert entry["pull_request"]["number"] == 401 and entry["pull_request"]["head"] == head
        assert _projected(entry)["commit"] == head
        _run(repo, "UserPromptSubmit", prompt="anything else?")
        _run(repo, "Stop")  # HEAD unchanged and the PR already found: no git outcome, no gh call
        assert len(calls) == 1
        assert _runs_lines(repo)[0]["pull_request"]["number"] == 401

    @pytest.mark.session_receipts("retries the PR lookup on later Stops of one open Receipt; a sealed turn is immutable")
    def test_service_stop_retries_the_pr_lookup_until_found(self, repo: Path, monkeypatch):
        calls = self._service_mode(monkeypatch, [None, 402])
        head = self._commit_mid_session(repo)
        assert "pull_request" not in _runs_lines(repo)[0]
        _run(repo, "UserPromptSubmit", prompt="open a PR")
        _run(repo, "Stop")  # PR opened in a later turn (HEAD did not move)
        assert len(calls) == 2
        entry = _runs_lines(repo)[0]
        assert entry["pull_request"]["number"] == 402 and entry["pull_request"]["head"] == head

    @pytest.mark.session_receipts("SessionEnd re-finalising an outcome stored at an earlier Stop")
    def test_finalize_with_git_failing_keeps_the_stored_outcome(self, repo: Path, monkeypatch):
        self._service_mode(monkeypatch, [401])
        head = self._commit_mid_session(repo)
        monkeypatch.setattr(ch, "run_git", lambda *a, **k: None)  # Claude Code tearing the session down
        _run(repo, "SessionEnd", reason="prompt_input_exit")
        entry = _runs_lines(repo)[0]
        assert entry["capture"]["session_end_observed"] is True
        assert entry["git_end_head"] == head and entry["session_commits"]["shas"] == [head]
        assert entry["pull_request"]["number"] == 401
        kinds = [r["kind"] for r in entry["capture"]["completeness"]["reasons"]]
        assert "git_outcome_unavailable" not in kinds

    def test_merge_keeps_an_earlier_pr_for_a_still_present_commit(self):
        a, b, c = "a" * 40, "b" * 40, "c" * 40
        pr = {"url": "https://github.com/acme/widget/pull/9", "number": 9, "head": a, "source": "gh_observed"}
        stored = {"source": "git_observed", "end_head": a, "commits": [a], "truncated": False, "pull_request": pr}
        fresh = {"source": "git_observed", "end_head": b, "commits": [a, b], "truncated": False}
        assert ch._merge_git_outcome(fresh, stored)["pull_request"] == pr  # gh failed this time
        gone = {"source": "git_observed", "end_head": c, "commits": [c], "truncated": False}
        assert "pull_request" not in ch._merge_git_outcome(gone, stored)  # its commit is no longer the session's
        unknown = {"source": "git_observed", "end_head": a, "commits": None, "truncated": False}
        assert ch._merge_git_outcome(unknown, stored)["commits"] == [a]
        assert ch._merge_git_outcome(None, stored) == stored
        assert ch._merge_git_outcome(None, None) is None

    @pytest.mark.session_receipts("an ordinary Stop; a turn's Stop is its finalisation and takes the git outcome by design")
    def test_inline_stop_runs_no_git_outcome(self, repo: Path, monkeypatch):
        monkeypatch.setattr(ch, "_PR_LOOKUP_ENABLED", False)  # an in-process hook, not the service
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="work")
        _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "git commit -m x"})
        monkeypatch.setattr(ch, "_session_git_outcome", lambda *a, **k: pytest.fail("git outcome on inline Stop"))
        _run(repo, "Stop")
        assert "git_end_head" not in _runs_lines(repo)[0]

    def test_unavailable_git_outcome_is_a_recorded_reason(self, repo: Path, monkeypatch, receipt_scope: str):
        if receipt_scope == "session":
            self._commit_mid_session(repo)  # inline: nothing stored before the end
            monkeypatch.setattr(ch, "run_git", lambda *a, **k: None)
            _run(repo, "SessionEnd", reason="prompt_input_exit")
        else:  # the turn's Stop is its finalisation: git fails as it seals
            _run(repo, "SessionStart", source="startup")
            _run(repo, "UserPromptSubmit", prompt="add feature and commit")
            (repo / "feature.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", "feature.py")
            _git(repo, "commit", "-q", "-m", "feature")
            _run(repo, "PostToolUse", tool_name="Bash",
                 tool_input={"command": "git add feature.py && git commit -m feature"})
            monkeypatch.setattr(ch, "run_git", lambda *a, **k: None)
            _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        assert "git_end_head" not in entry and "session_commits" not in entry
        completeness = entry["capture"]["completeness"]
        assert completeness["status"] == "incomplete"
        assert [r["kind"] for r in completeness["reasons"]] == ["git_outcome_unavailable"]
        assert _projected(entry)["commit"] is None


# ---------------------------------------------------------------------------
# PR6: model / token / cost capture via the status line
# ---------------------------------------------------------------------------


class TestModelTokenCostCapture:
    def test_no_status_line_model_stays_unknown(self, repo: Path):
        entry = _session(repo)
        assert entry["execution_model"] == "unknown"
        receipt = build_shard_receipt(entry)
        assert receipt.model_display == "Unknown"
        assert "prompt_tokens" not in entry
        assert "estimated_cost" not in entry

    def test_a_chat_that_names_its_model_only_on_stop_and_tool_hooks_is_recorded(self, repo: Path):
        """Seen live in a Claude chat that writes code: SessionStart carries no model; Stop and tool hooks do."""
        _run(repo, "SessionStart", source="startup")
        _run(repo, "UserPromptSubmit", prompt="task")
        _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "true"}, model="claude-fable-5-2")
        _run(repo, "Stop", model="claude-fable-5-2")
        entry = _runs_lines(repo)[0]
        assert entry["execution_model"] == "claude-fable-5-2"
        assert entry["capture"]["model_source"] == "claude_hook"

    def test_a_sub_agents_model_is_not_taken_for_the_sessions(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "true"},
             model="claude-haiku-5-5", agent_id="agent-1")
        _run(repo, "SubagentStop", model="claude-haiku-5-5", agent_id="agent-1", agent_type="Explore")
        _run(repo, "Stop")
        assert _runs_lines(repo)[0]["execution_model"] == "unknown"

    def test_a_model_that_is_not_text_on_a_hook_is_ignored(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        _run(repo, "Stop", model={"id": "claude-fable-5-2"})
        assert _runs_lines(repo)[0]["execution_model"] == "unknown"

    def test_model_captured_from_status_line_and_fed_into_next_fold(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        _status(repo)
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        assert entry["execution_model"] == "claude-sonnet-5"
        assert entry["capture"]["model_source"] == "status_line"
        receipt = build_shard_receipt(entry)
        assert receipt.model_display == "Claude Sonnet 5"

    def test_headless_model_comes_from_the_transcript(self, repo: Path):
        transcript = _transcript(repo, [
            _assistant_line("msg_1", output_tokens=900),
            _assistant_line("msg_2", output_tokens=40, model="claude-haiku-5"),
            _assistant_line("msg_3", output_tokens=50, model="claude-haiku-5"),
            _assistant_line("msg_4", model="<synthetic>"),
        ])
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _run(repo, "Stop", transcript_path=str(transcript))  # no status line (claude -p)
        entry = _runs_lines(repo)[0]
        assert entry["execution_model"] == "claude-opus-5-5"  # most output tokens, not most messages
        assert entry["capture"]["model_source"] == "transcript"
        assert entry["capture"]["models_seen"] == ["claude-opus-5-5", "claude-haiku-5"]
        assert build_shard_receipt(entry).model_display == "Claude Opus 5.5"
        assert _projected(entry)["model"] == "Claude Opus 5.5"
        _run(repo, "SessionEnd", reason="other")  # rebuilt/finalised: still the transcript's model
        assert _runs_lines(repo)[0]["execution_model"] == "claude-opus-5-5"

    def test_transcript_model_never_overrides_the_status_line(self, repo: Path):
        transcript = _transcript(repo, [_assistant_line("msg_1", output_tokens=900)])
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _status(repo, model_id="claude-sonnet-5")
        _run(repo, "Stop", transcript_path=str(transcript))
        entry = _runs_lines(repo)[0]
        assert entry["execution_model"] == "claude-sonnet-5"
        assert entry["capture"]["model_source"] == "status_line"

    @pytest.mark.session_receipts("a model switch between two Stops of one Receipt; with turns each Stop seals its own")
    def test_model_switch_is_not_flattened_to_one_model(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        _status(repo, model_id="claude-sonnet-5")
        _run(repo, "Stop")
        _status(repo, model_id="claude-opus-5")
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        assert entry["capture"]["models_seen"] == ["claude-sonnet-5", "claude-opus-5"]
        assert entry["execution_model"] == "claude-opus-5"
        receipt = build_shard_receipt(entry)
        assert len(receipt.model_stages) == 2
        out = render_compact_shard_receipt(receipt)
        assert "Models" in out
        assert "→" in out

    def test_status_line_last_call_tokens_are_never_recorded_as_session_totals(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        _status(repo, tokens_input=14000, tokens_output=2000, cache_read=500)
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        # ``context_window.current_usage`` is the last API call only: unknown
        # (with the reason) rather than an undercount labelled as the session.
        for key in ("prompt_tokens", "completion_tokens", "total_tokens", "tokens_provenance"):
            assert key not in entry
        assert entry["capture"]["tokens_not_recorded_reason"] == "transcript_unavailable"

    def test_token_usage_captured_with_provenance(self, repo: Path):
        transcript = _transcript(repo, [
            _assistant_line("msg_1", input_tokens=10000, output_tokens=1500, cache_read=500),
            _assistant_line("msg_2", input_tokens=4000, output_tokens=500),
        ])
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _status(repo, tokens_input=1, tokens_output=1, cache_read=1)  # last call only: ignored
        _run(repo, "Stop", transcript_path=str(transcript))
        entry = _runs_lines(repo)[0]
        assert entry["prompt_tokens"] == 14000
        assert entry["completion_tokens"] == 2000
        assert entry["total_tokens"] == 16000
        assert entry["cache_read_tokens"] == 500
        assert entry["tokens_provenance"] == "provider_reported"
        receipt = build_shard_receipt(entry)
        out = render_compact_shard_receipt(receipt)
        assert "Tokens" in out
        assert "14k input" in out
        assert "2k output" in out

    def test_transcript_usage_counts_each_message_id_once_and_breaks_down_by_model(self, repo: Path):
        # Claude Code writes one streamed API message over several lines that
        # all repeat the same message id and usage: counted once.
        streamed = _assistant_line("msg_a", input_tokens=3, output_tokens=700, cache_read=90_000,
                                   cache_creation=4_000)
        transcript = _transcript(repo, [
            streamed, streamed, streamed,
            {"type": "user", "timestamp": "2099-01-01T00:00:01.000Z", "message": {"content": "hi"}},
            _assistant_line("msg_b", input_tokens=2, output_tokens=300, cache_read=10_000,
                            model="claude-sonnet-5-5"),
            _assistant_line("msg_c", model="<synthetic>"),
        ])
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _run(repo, "Stop", transcript_path=str(transcript))
        entry = _runs_lines(repo)[0]
        assert (entry["prompt_tokens"], entry["completion_tokens"]) == (5, 1_000)
        assert (entry["cache_read_tokens"], entry["cache_creation_tokens"]) == (100_000, 4_000)
        assert entry["total_tokens"] == 1_005  # input + output (existing convention)
        capture = entry["capture"]
        assert capture["tokens_source"] == "transcript"
        assert capture["usage_messages"] == 3
        assert capture["usage_by_model"]["claude-opus-5-5"]["output"] == 700
        assert capture["usage_by_model"]["claude-sonnet-5-5"]["messages"] == 1
        raw = _raw(repo)
        assert str(transcript.parent) not in raw.replace("\\\\", "\\")
        assert "RAW ASSISTANT TEXT" not in raw

    def test_transcript_usage_before_the_receipt_window_is_excluded(self, repo: Path):
        transcript = _transcript(repo, [
            _assistant_line("old", output_tokens=999_999, at="2000-01-01T00:00:00.000Z"),
            _assistant_line("new", output_tokens=42),
        ])
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _run(repo, "Stop", transcript_path=str(transcript))
        assert _runs_lines(repo)[0]["completion_tokens"] == 42

    def test_a_message_id_in_two_transcript_files_counts_once(self, repo: Path):
        transcript = _transcript(repo, [_assistant_line("shared", output_tokens=10),
                                        _assistant_line("main-only", output_tokens=1)])
        sub = transcript.with_suffix("") / "subagents"
        sub.mkdir(parents=True)
        (sub / "agent-1.jsonl").write_text(
            json.dumps(_assistant_line("shared", output_tokens=10)) + "\n"
            + json.dumps(_assistant_line("child", output_tokens=5)) + "\n", encoding="utf-8")
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _run(repo, "Stop", transcript_path=str(transcript))
        assert _runs_lines(repo)[0]["completion_tokens"] == 16

    @pytest.mark.session_receipts("transcript offsets carried across Stops of one Receipt")
    def test_a_message_split_across_two_reads_counts_once_even_after_eviction(self, repo: Path, monkeypatch):
        monkeypatch.setattr(ctu, "_TRANSCRIPT_RECENT_IDS", 1)
        transcript = _transcript(repo, [_assistant_line("m1", output_tokens=4)])  # m1's first line
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _run(repo, "Stop", transcript_path=str(transcript))
        assert _runs_lines(repo)[0]["completion_tokens"] == 4
        with transcript.open("a", encoding="utf-8") as fh:  # m1 continues, then m2 evicts it, then m1 again
            for line in (_assistant_line("m1", output_tokens=6), _assistant_line("m2", output_tokens=1),
                         _assistant_line("m1", output_tokens=6)):
                fh.write(json.dumps(line) + "\n")
        _run(repo, "Stop", transcript_path=str(transcript))
        assert _runs_lines(repo)[0]["completion_tokens"] == 7  # m1 once (latest usage) + m2

    @pytest.mark.session_receipts("transcript offsets carried across Stops of one Receipt")
    def test_a_replaced_longer_transcript_is_read_from_the_start(self, repo: Path):
        transcript = _transcript(repo, [_assistant_line("a", output_tokens=3)])
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _run(repo, "Stop", transcript_path=str(transcript))
        transcript.write_text("".join(json.dumps(_assistant_line(f"b{n}", output_tokens=1)) + "\n"
                                      for n in range(5)), encoding="utf-8")
        _run(repo, "Stop", transcript_path=str(transcript))
        assert _runs_lines(repo)[0]["completion_tokens"] == 5

    def test_subagent_transcripts_are_included(self, repo: Path):
        transcript = _transcript(repo, [_assistant_line("main", output_tokens=10)])
        sub = transcript.with_suffix("") / "subagents"
        sub.mkdir(parents=True)
        (sub / "agent-1.jsonl").write_text(
            json.dumps(_assistant_line("child", output_tokens=5, model="claude-haiku-5")) + "\n", encoding="utf-8")
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _run(repo, "Stop", transcript_path=str(transcript))
        assert _runs_lines(repo)[0]["completion_tokens"] == 15

    @pytest.mark.skipif(not hasattr(os, "getuid"), reason="Claude Code has no per-user hook-transcript folder on Windows")
    def test_a_chats_own_hook_transcript_folder_is_read(self, repo: Path, tmp_path: Path, monkeypatch):
        """Seen live: a Claude chat that writes code keeps its transcript in /dev/shm/claude-<uid>-hook-transcripts."""
        monkeypatch.setattr(ctu, "_HOOK_TRANSCRIPT_BASE", tmp_path)
        folder = tmp_path / f"claude-{os.getuid()}-hook-transcripts"
        folder.mkdir(mode=0o700)
        transcript = folder / f"{SID}.jsonl"
        transcript.write_text(json.dumps(_assistant_line("m1", input_tokens=100, output_tokens=40)) + "\n", encoding="utf-8")
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _run(repo, "Stop", transcript_path=str(transcript))
        entry = _runs_lines(repo)[0]
        assert (entry["prompt_tokens"], entry["completion_tokens"]) == (100, 40)

    @pytest.mark.skipif(not hasattr(os, "getuid"), reason="Claude Code has no per-user hook-transcript folder on Windows")
    def test_a_hook_transcript_folder_others_can_reach_is_never_read(self, repo: Path, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(ctu, "_HOOK_TRANSCRIPT_BASE", tmp_path)
        uid = os.getuid()
        shared = tmp_path / f"claude-{uid}-hook-transcripts"
        shared.mkdir(mode=0o700)
        shared.chmod(0o755)
        other = tmp_path / f"claude-{uid + 1}-hook-transcripts"
        other.mkdir(mode=0o700)
        for folder in (shared, other):
            rogue = folder / f"{SID}.jsonl"
            rogue.write_text(json.dumps(_assistant_line("x", output_tokens=7)) + "\n", encoding="utf-8")
            assert ch._valid_transcript_path(str(rogue), SID) is None
        link = tmp_path / "elsewhere"
        link.mkdir()
        assert ch._valid_transcript_path(str(link / f"claude-{uid}-hook-transcripts" / f"{SID}.jsonl"), SID) is None

    def test_a_transcript_outside_claudes_projects_dir_is_never_read(self, repo: Path, tmp_path: Path):
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        rogue = elsewhere / f"{SID}.jsonl"
        rogue.write_text(json.dumps(_assistant_line("x", output_tokens=7)) + "\n", encoding="utf-8")
        assert ch._valid_transcript_path(str(rogue), SID) is None
        assert ch._valid_transcript_path(f"\\\\server\\share\\{SID}.jsonl", SID) is None
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(rogue))
        _run(repo, "Stop", transcript_path=str(rogue))
        assert "completion_tokens" not in _runs_lines(repo)[0]

    @pytest.mark.session_receipts("reads the open buffer after a Stop; a sealed turn drops it")
    def test_transcript_is_read_incrementally_across_folds(self, repo: Path):
        transcript = _transcript(repo, [_assistant_line("m1", output_tokens=10)])
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _run(repo, "Stop", transcript_path=str(transcript))
        buf = json.loads(buffer_path(repo.resolve(), SID).read_text(encoding="utf-8"))
        offset = buf["transcript_state"]["files"]["main"]["offset"]
        assert offset == transcript.stat().st_size
        with transcript.open("a", encoding="utf-8") as fh:  # m1 re-reported while streaming, then m2
            fh.write(json.dumps(_assistant_line("m1", output_tokens=10)) + "\n")
            fh.write(json.dumps(_assistant_line("m2", output_tokens=5)) + "\n")
        _run(repo, "Stop", transcript_path=str(transcript))
        assert _runs_lines(repo)[0]["completion_tokens"] == 15
        transcript.write_text(json.dumps(_assistant_line("m9", output_tokens=1)) + "\n", encoding="utf-8")
        _run(repo, "Stop", transcript_path=str(transcript))  # rewritten (shorter): read again from the start
        assert _runs_lines(repo)[0]["completion_tokens"] == 1

    def test_capped_subagent_transcripts_mark_tokens_incomplete_and_leave_cost_unknown(self, repo: Path,
                                                                                         monkeypatch):
        monkeypatch.setattr(ctu, "_TRANSCRIPT_MAX_FILES", 2)
        transcript = _transcript(repo, [_assistant_line("main", output_tokens=10)])
        sub = transcript.with_suffix("") / "subagents"
        sub.mkdir(parents=True)
        for n in range(3):
            (sub / f"agent-{n}.jsonl").write_text(
                json.dumps(_assistant_line(f"c{n}", output_tokens=1)) + "\n", encoding="utf-8")
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _run(repo, "Stop", transcript_path=str(transcript))
        entry = _runs_lines(repo)[0]
        assert entry["completion_tokens"] == 11  # a lower bound, flagged
        assert entry["capture"]["tokens_incomplete_reason"] == "transcript_files_capped"
        assert "incomplete" in entry["summary"]
        assert "estimated_cost" not in entry

    def _headless(self, repo: Path, records: list[dict]) -> dict:
        """A ``claude -p`` style session: transcript usage, no status line (no agent-reported cost)."""
        transcript = _transcript(repo, records)
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _run(repo, "Stop", transcript_path=str(transcript))
        return _runs_lines(repo)[0]

    def test_headless_cost_is_priced_per_model_with_1h_cache_writes(self, repo: Path):
        entry = self._headless(repo, [
            _assistant_line("o1", input_tokens=1_000, output_tokens=2_000, cache_read=100_000,
                            cache_5m=4_000, cache_1h=10_000, model="claude-opus-5-5"),
            _assistant_line("s1", input_tokens=500, output_tokens=1_000, cache_1h=20_000,
                            model="claude-sonnet-5-5"),
        ])
        # Opus 5.5: 1k*$4 + 2k*$20 + 100k*$0.20 + 4k*$5 (5m) + 10k*$8 (1h) per MTok = $0.164
        # Sonnet 5.5: 0.5k*$2 + 1k*$10 + 20k*$4 (1h) per MTok = $0.091
        assert entry["estimated_cost"] == pytest.approx(0.255)
        assert entry["cost_provenance"] == "official_rate_estimate"
        by_model = entry["capture"]["usage_by_model"]
        assert by_model["claude-opus-5-5"]["cache_creation_1h"] == 10_000
        assert by_model["claude-opus-5-5"]["cache_creation_5m"] == 4_000
        assert by_model["claude-sonnet-5-5"]["cache_creation_1h"] == 20_000
        projected = _projected(entry)
        assert projected["cost_usd"] == pytest.approx(0.255) and projected["cost_is_estimate"] is True
        assert projected["cost_provenance"] == "official_rate_estimate"

    @pytest.mark.parametrize("records", [
        # A model with no official rate: unknown, never the priced part alone.
        [_assistant_line("o1", output_tokens=1_000), _assistant_line("x1", output_tokens=1, model="claude-new-9")],
        # Cache writes with no 5m/1h split: their rate is unknown.
        [_assistant_line("o1", output_tokens=1_000, cache_creation=5_000)],
    ])
    def test_headless_cost_is_unknown_rather_than_a_partial_sum(self, repo: Path, records):
        entry = self._headless(repo, records)
        assert "estimated_cost" not in entry
        assert entry["capture"]["cost_not_recorded_reason"] == "no_official_rate_for_usage"
        assert build_shard_receipt(entry).cost_raw is None  # no aggregate-rate fallback either

    def test_transcript_price_wins_over_the_status_line_window(self, repo: Path):
        # Live interactive sessions: the status line's first ping came after real
        # work and its last ping before the final turn, so its windowed total
        # undercounted; per-message transcript pricing covers every turn.
        transcript = _transcript(repo, [_assistant_line("o1", output_tokens=1_000)])
        _run(repo, "SessionStart", source="startup")
        _status(repo, cost_total=0.004)
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _status(repo, cost_total=0.010)
        _run(repo, "Stop", transcript_path=str(transcript))
        entry = _runs_lines(repo)[0]
        # Opus 5.5 output: 1k tokens * $20 per MTok.
        assert entry["estimated_cost"] == pytest.approx(0.02)
        assert entry["cost_provenance"] == "official_rate_estimate"

    @pytest.mark.parametrize("surcharge", [{"speed": "fast"}, {"inference_geo": "us"}, {"service_tier": "priority"},
                                           {"server_tool_use": {"web_search_requests": 2}}])
    def test_surcharged_requests_fall_back_to_claude_codes_own_cost(self, repo: Path, surcharge):
        line = _assistant_line("o1", output_tokens=1_000)
        line["message"]["usage"].update(surcharge)
        transcript = _transcript(repo, [line])
        _run(repo, "SessionStart", source="startup")
        _status(repo, cost_total=0.0)
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
        _status(repo, cost_total=0.5)
        _run(repo, "Stop", transcript_path=str(transcript))
        entry = _runs_lines(repo)[0]
        assert entry["estimated_cost"] == pytest.approx(0.5) and entry["cost_provenance"] == "agent_reported"

    def test_surcharged_requests_without_a_status_line_leave_cost_unknown(self, repo: Path):
        line = _assistant_line("o1", output_tokens=1_000)
        line["message"]["usage"]["speed"] = "fast"
        entry = self._headless(repo, [line])
        assert "estimated_cost" not in entry
        assert entry["capture"]["cost_not_recorded_reason"] == "no_official_rate_for_usage"

    def test_a_transcript_path_for_another_session_is_never_read(self, repo: Path):
        other = _transcript(repo, [_assistant_line("x", output_tokens=7)], session_id=SID2)
        _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(other))
        _run(repo, "Stop", transcript_path=str(other))
        assert "completion_tokens" not in _runs_lines(repo)[0]

    def test_cost_is_delta_from_baseline_not_raw_cumulative_total(self, repo: Path):
        _run(repo, "SessionStart", source="startup")
        _status(repo, cost_total=0.10)  # baseline observed before any real work
        _run(repo, "UserPromptSubmit", prompt="task")
        _status(repo, cost_total=0.37)
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        assert entry["estimated_cost"] == pytest.approx(0.27)
        # Claude Code's own estimate: agent_reported, never provider_reported.
        assert entry["cost_provenance"] == "agent_reported"
        assert "tokens_provenance" not in entry  # no transcript here: tokens unknown, not last-call
        projected = receipt_to_dict(build_shard_receipt(entry), extended=True)
        assert projected["cost_provenance"] == "agent_reported"
        assert projected["cost_is_estimate"] is True

    def test_cost_display_is_clearly_labelled_estimate(self, repo: Path):
        _run(repo, "SessionStart", source="startup")
        _status(repo, cost_total=0.0)  # baseline before any work
        _run(repo, "UserPromptSubmit", prompt="task")
        _status(repo, cost_total=0.18)
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        receipt = build_shard_receipt(entry)
        assert receipt.cost_display == "$0.18 est."

    def test_no_status_line_cost_stays_not_recorded(self, repo: Path):
        entry = _session(repo)
        receipt = build_shard_receipt(entry)
        assert receipt.cost_display == "Not recorded"

    def test_status_ping_never_leaks_absolute_repo_path(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        _status(repo)
        _run(repo, "Stop")
        raw = _raw(repo)
        assert str(repo) not in raw
        assert str(repo.resolve()) not in raw

    def test_status_handler_never_raises_and_still_returns_text(self, repo: Path):
        with patch.object(ch, "_load_buffer_light", side_effect=RuntimeError("boom")):
            text = _status(repo)
        assert isinstance(text, str)

    def test_run_status_from_stream_handles_bad_input(self):
        import io

        assert run_status_from_stream(io.BytesIO(b""), env={}) == ""
        assert run_status_from_stream(io.StringIO("nope"), env={}) == ""

        class Broken:
            def read(self):
                raise OSError("closed")

        assert run_status_from_stream(Broken(), env={}) == ""

    def test_status_line_ignored_for_unresolvable_repo(self, tmp_path: Path):
        outcome = handle_claude_status(
            _status_payload(tmp_path / "does-not-exist"), env={"CLAUDE_PROJECT_DIR": str(tmp_path / "nope")},
        )
        assert isinstance(outcome, str)
        assert not (tmp_path / ".openshard").exists()


# ---------------------------------------------------------------------------
# PR6: richer receipt presentation (files, tool activity, evidence)
# ---------------------------------------------------------------------------


class TestRicherReceiptPresentation:
    def test_files_block_shows_change_type_letters(self, repo: Path):
        entry = _session(repo)
        receipt = build_shard_receipt(entry)
        out = render_compact_shard_receipt(receipt)
        assert "A calc.py" in out
        assert "M README.md" in out
        assert "Activity" in out
        assert "Write × 1" in out
        assert "Edit × 1" in out
        assert "Bash × 1" in out
        assert "Evidence" in out
        assert "Directly observed" in out
        assert "Agent reported" in out
        assert "Git observed" in out
        assert "Independently verified" not in out  # never fabricated

    def test_no_activity_or_files_block_for_empty_receipt(self):
        from openshard.history.shard_contract import ShardReceipt

        receipt = ShardReceipt(
            shard_id="shard-x", created_at="", task_short="t", task_full="t", agent="a",
            strategy="Not recorded", model_display="Unknown", risk="-", sandbox="-",
            files_changed=0, checks_display="Not run", approval="-", cost_display="Not recorded",
            result="-", status="-", duration_seconds=None,
        )
        out = render_compact_shard_receipt(receipt)
        assert "Files" not in out
        assert "Activity" not in out
        assert "Evidence" not in out


# ---------------------------------------------------------------------------
# PR6: backward compatibility with pre-PR6 records
# ---------------------------------------------------------------------------


class TestBackwardCompatibility:
    def test_old_claude_hook_record_without_new_fields_loads_safely(self):
        legacy_entry = {
            "schema_version": "1.1",
            "timestamp": "2026-01-01T00:00:00Z",
            "task": "legacy task",
            "execution_model": "unknown",
            "executor": EXECUTOR,
            "import_source": "claude_code",
            "capture": {
                "source": "claude_code_hooks",
                "session_id": SID,
                "status": "ended",
                "session_end_observed": True,
                "prompt_count": 1,
                "turn_count": 1,
                "tool_call_count": 0,
            },
            "files_detail": [],
            "run_id": "r1",
            "shard_id": "shard-20260101-0001",
            "attempt_number": 1,
        }
        receipt = build_shard_receipt(legacy_entry)
        assert receipt.task_completion is None
        assert receipt.tokens_input is None
        assert receipt.tokens_output is None
        assert receipt.cost_display == "Not recorded"
        assert receipt.model_display == "Unknown"
        out = render_compact_shard_receipt(receipt)
        assert "RECEIPT" in out
        full = render_full_shard_receipt(receipt)
        assert "SHARD" in full


# ---------------------------------------------------------------------------
# PR7: capture performance and latency hardening
# ---------------------------------------------------------------------------


class TestStatusLineFastPath:
    """Requirement 7: the status line must never touch git or fold to runs.jsonl."""

    def test_status_line_never_folds(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")  # first prompt already folds once
        before = _raw(repo)
        with patch.object(ch, "_fold", wraps=ch._fold) as fold_spy:
            for i in range(5):
                _status(repo, tokens_input=1000 + i * 100, tokens_output=50 + i)
            assert fold_spy.call_count == 0
        # Status pings never touch runs.jsonl at all -- byte-identical to before.
        assert _raw(repo) == before

    def test_status_line_never_spawns_a_subprocess_in_steady_state(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        with patch("subprocess.run") as run_spy:
            _status(repo, tokens_input=1234, cost_total=0.05)
        run_spy.assert_not_called()

    def test_first_ever_status_ping_creates_no_buffer_and_spawns_no_git(self, repo: Path):
        """A status ping arriving before any lifecycle hook must not create
        a buffer via git-collecting `_new_buffer` -- see `_load_buffer_light`."""
        with patch("subprocess.run") as run_spy:
            text = _status(repo)
        run_spy.assert_not_called()
        assert isinstance(text, str)
        assert not (repo / ".openshard" / "runs.jsonl").exists()
        assert not buffer_path(repo.resolve(), SID).exists()

    def test_status_line_steady_state_stays_well_under_budget(self, repo: Path):
        """Requirement 2: a coarse, generously-bounded regression tripwire.

        Not a claim about absolute performance (see docs/capture-performance.md
        for real numbers). It exists to catch a regression back to doing real
        fold work on the status line: git subprocesses plus a ``runs.jsonl``
        rewrite, previously ~150-700ms on a developer machine.

        The budget is relative to the machine. The status path is one small
        JSON read-modify-write under a sidecar file lock, so it is allowed a
        fixed multiple of what that raw I/O costs *here* (about 4x on a
        developer laptop, measured; a fold is about 60x). A shared CI runner
        with a slow, scanned disk raises the floor and the status ping
        together, which is what made a fixed 150ms budget fail on the Windows
        release runner at 219ms with nothing regressed. The absolute minimum
        keeps the budget from collapsing on a very fast disk.
        """
        _run(repo, "UserPromptSubmit", prompt="task")
        floor = _io_floor(repo / ".openshard")
        samples = []
        for i in range(10):
            t0 = time.perf_counter()
            _status(repo, tokens_input=1000 + i, cost_total=0.01 * i)
            samples.append(time.perf_counter() - t0)
        samples.sort()
        median = samples[len(samples) // 2]
        budget = max(0.15, 12 * floor)
        assert median < budget, (
            f"status-line steady-state median {median * 1000:.1f}ms exceeded budget "
            f"{budget * 1000:.1f}ms (raw file I/O floor {floor * 1000:.1f}ms)"
        )

    def test_repeated_status_pings_do_not_grow_runs_jsonl_until_real_fold(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")  # first prompt already folds once
        before = _raw(repo)
        for i in range(10):
            _status(repo, tokens_input=1000 + i, cost_total=0.01 * (i + 1))
        assert _raw(repo) == before  # status pings alone never rewrite runs.jsonl
        _run(repo, "Stop")
        assert len(_runs_lines(repo)) == 1
        entry = _runs_lines(repo)[0]
        assert entry["estimated_cost"] == pytest.approx(0.09)  # last-observed value still reaches the fold


class TestStartHeadAtArrival:
    """The capture service records HEAD when the session-opening hook arrives
    (beside the working-tree baseline), so a commit the agent makes before the
    queue replay catches up is still inside the session's ``start..end`` range
    instead of being read as pre-existing work."""

    @staticmethod
    def _head(repo: Path) -> str:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repo, check=True, stdout=subprocess.PIPE, text=True,
        ).stdout.strip()

    @staticmethod
    def _commit_before_replay(repo: Path) -> None:
        (repo / "new.py").write_text("x = 1\n", encoding="utf-8")
        _git(repo, "add", "new.py")
        _git(repo, "commit", "-q", "-m", "work")

    def test_reduced_payload_round_trips_the_arrival_head(self):
        sha = "a" * 40
        data = ch.ReducedHookPayload(event="SessionStart", session_id=SID, source="startup", start_head=sha).to_dict()
        assert data["start_head"] == sha
        assert ch.ReducedHookPayload.from_dict(data).start_head == sha
        # Older queue lines have no key; a malformed value is dropped, never guessed.
        del data["start_head"]
        assert ch.ReducedHookPayload.from_dict(data).start_head is None
        assert "start_head" not in ch.ReducedHookPayload(event="Stop", session_id=SID).to_dict()
        assert ch.ReducedHookPayload.from_dict({**data, "start_head": "not a sha"}).start_head is None

    def test_commit_before_the_queue_replays_is_still_the_sessions(self, repo: Path):
        head0 = self._head(repo)
        start = ch.ReducedHookPayload(event="SessionStart", session_id=SID, source="startup", start_head=head0)
        self._commit_before_replay(repo)  # the agent is faster than the replay
        assert ch.apply_reduced_hook(start, repo).action != "error"
        ch.apply_reduced_hook(ch.ReducedHookPayload(event="UserPromptSubmit", session_id=SID, task_excerpt="task"), repo)
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        assert entry["git_head_commit_hash"] == head0
        assert [f["path"] for f in entry["files_detail"]] == ["new.py"]

    def test_without_an_arrival_head_the_fold_reads_head_at_replay(self, repo: Path):
        """The gap the arrival HEAD closes; a queue written by an older service still behaves this way."""
        start = ch.ReducedHookPayload(event="SessionStart", session_id=SID, source="startup")
        self._commit_before_replay(repo)
        assert ch.apply_reduced_hook(start, repo).action != "error"
        ch.apply_reduced_hook(ch.ReducedHookPayload(event="UserPromptSubmit", session_id=SID, task_excerpt="task"), repo)
        _run(repo, "Stop")
        entry = _runs_lines(repo)[0]
        assert entry["git_head_commit_hash"] == self._head(repo)
        assert entry["files_detail"] == []

    def test_resumed_segment_takes_the_arrival_head_too(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="first task")
        _run(repo, "SessionEnd", reason="other")
        head1 = self._head(repo)
        self._commit_before_replay(repo)
        resumed = ch.ReducedHookPayload(event="SessionStart", session_id=SID, source="resume", start_head=head1)
        assert ch.apply_reduced_hook(resumed, repo).action != "error"
        buf = ch._read_buffer(buffer_path(repo.resolve(), SID))
        assert buf["start_source"] == "resume"
        assert buf["git_head_commit_hash"] == head1


class TestRepoIdentityCaching:
    """Requirement 3/6: `git config --get remote.origin.url` is not re-run per fold."""

    def test_repo_identity_git_call_happens_at_most_once_per_session(self, repo: Path):
        from openshard.history import repo_identity as ri

        with patch.object(ri, "_origin_remote_url", wraps=ri._origin_remote_url) as spy:
            _run(repo, "UserPromptSubmit", prompt="task")
            (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
            _run(repo, "PostToolUse", tool_name="Write", tool_input={"file_path": str(repo / "a.py")})
            path = buffer_path(repo.resolve(), SID)
            buf = json.loads(path.read_text(encoding="utf-8"))
            buf["last_fold_at"] = "2000-01-01T00:00:00Z"
            path.write_text(json.dumps(buf), encoding="utf-8")
            _run(repo, "PostToolUse", tool_name="Write", tool_input={"file_path": str(repo / "a.py")})
            _run(repo, "Stop")
        # Two real folds happened (the throttled tool snapshot and Stop),
        # but the git-identity subprocess only ran once for the session.
        assert spy.call_count == 1


class TestBoundedLockWaitsAndFailOpen:
    """Requirements 4 and 5: bounded lock waits, and Claude Code keeps running."""

    def test_hook_fails_open_when_lock_acquisition_times_out(self, repo: Path):
        from openshard.history.jsonl_store import LockTimeoutError

        with patch("openshard.history.jsonl_store.history_file_lock", side_effect=LockTimeoutError("stuck")):
            out = _run(repo, "UserPromptSubmit", prompt="task")
        assert out.action == "error"
        # Never blocked: the patched lock raised immediately, so this whole
        # call returns fast rather than hanging Claude Code.

    def test_status_line_fails_open_when_lock_acquisition_times_out(self, repo: Path):
        from openshard.history.jsonl_store import LockTimeoutError

        with patch("openshard.history.jsonl_store.history_file_lock", side_effect=LockTimeoutError("stuck")):
            text = _status(repo)
        assert isinstance(text, str)  # status line still renders something

    def test_hook_does_not_hang_on_a_genuinely_held_lock(self, repo: Path):
        """End-to-end: a real contended lock still returns within a bounded time."""
        _run(repo, "UserPromptSubmit", prompt="task")
        path = buffer_path(repo.resolve(), SID)
        release = threading.Event()
        acquired = threading.Event()

        def hold():
            from openshard.history.jsonl_store import _file_lock, _lock_path_for
            with _file_lock(_lock_path_for(path)):
                acquired.set()
                release.wait(timeout=10)

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        try:
            assert acquired.wait(timeout=5)
            with patch.object(ch, "_LOCK_TIMEOUT_SECONDS", 0.3):
                t0 = time.monotonic()
                out = _run(repo, "Stop")
                elapsed = time.monotonic() - t0
        finally:
            release.set()
            holder.join(timeout=5)
        assert out.action == "error"
        assert elapsed < 5.0  # bounded, not hung


class TestConcurrentHookActivity:
    """Requirement 11: concurrent/contended hook activity must not corrupt history."""

    def test_concurrent_tool_hooks_same_session_no_corruption_no_loss(self, repo: Path):
        _run(repo, "UserPromptSubmit", prompt="task")
        n = 25

        def fire(i: int) -> None:
            handle_claude_hook(
                _payload("PostToolUse", repo, SID, tool_name="Bash", tool_input={"command": f"echo {i}"}),
                env={"CLAUDE_PROJECT_DIR": str(repo)},
            )

        with ThreadPoolExecutor(max_workers=n) as ex:
            list(ex.map(fire, range(n)))
        _run(repo, "Stop")

        raw = _raw(repo).splitlines()
        assert len(raw) == 1  # exactly one record, no torn/duplicate lines
        entry = json.loads(raw[0])
        assert entry["capture"]["tool_call_count"] == n  # every call counted, none lost

    def test_rapid_repeated_stop_does_not_explode_record_count(self, repo: Path, receipt_scope: str):
        _run(repo, "UserPromptSubmit", prompt="task")
        for _ in range(15):
            _run(repo, "Stop")
        assert len(_runs_lines(repo)) == 1
        # Turns: the first Stop seals the turn; the later ones have no work and record nothing.
        assert _runs_lines(repo)[0]["capture"]["turn_count"] == (15 if receipt_scope == "session" else 1)


def test_subagent_usage_models_reach_receipt_stages_once(repo):
    main = _assistant_line("main", model="claude-opus-5-5", input_tokens=1_000, output_tokens=200)
    haiku = _assistant_line("sub", model="claude-haiku-5.5", input_tokens=100_002, output_tokens=100)
    transcript = _transcript(repo, [main])
    subdir = transcript.with_suffix("") / "subagents"
    subdir.mkdir(parents=True)
    (subdir / "agent.jsonl").write_text(
        json.dumps(main) + "\n" + json.dumps(haiku) + "\n" + json.dumps(haiku) + "\n", encoding="utf-8")
    _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
    _status(repo, model_id="anthropic/claude-opus-5.5", cost_total=None)
    _run(repo, "Stop", transcript_path=str(transcript))
    entry = _runs_lines(repo)[0]
    assert entry["execution_model"] == "anthropic/claude-opus-5.5"
    assert entry["capture"]["models_seen"] == ["anthropic/claude-opus-5.5", "claude-haiku-5.5"]
    assert entry["capture"]["usage_messages"] == 2
    assert entry["prompt_tokens"] == 101_002
    assert entry["completion_tokens"] == 300
    assert entry["estimated_cost"] == pytest.approx(round((1_000 * 4 + 200 * 20 + 100_002 * .5 + 100 * 2.5) / 1e6, 6))
    assert entry["cost_provenance"] == "official_rate_estimate"
    # The transcript proves Haiku only ran in a subagent: the stages say so.
    assert entry["capture"]["model_roles"] == {"anthropic/claude-opus-5.5": "lead", "claude-haiku-5.5": "subagent"}
    stages = build_shard_receipt(entry).model_stages
    assert [label for label, _ in stages] == ["Observed lead", "Observed subagent"]
    assert "Opus 5.5" in stages[0][1]
    assert "Haiku 5.5" in stages[1][1]


def test_headline_model_is_the_leads_even_when_a_subagent_wrote_more(repo):
    """Seen live: a non-owner checkout headlined a subagent's model (no status line there, ranked by output)."""
    transcript = _transcript(repo, [
        _assistant_line("lead-1", model="claude-opus-5-5", output_tokens=50),
        # A sidechain message in the main transcript is a subagent's, not the lead's.
        {**_assistant_line("side-1", model="claude-haiku-5-5", output_tokens=9_000), "isSidechain": True},
    ])
    subdir = transcript.with_suffix("") / "subagents"
    subdir.mkdir(parents=True)
    (subdir / "agent.jsonl").write_text(
        json.dumps(_assistant_line("sub-1", model="claude-sonnet-5-5", output_tokens=5_000)) + "\n", encoding="utf-8")
    _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
    _run(repo, "Stop", transcript_path=str(transcript))
    entry = _runs_lines(repo)[0]
    assert entry["execution_model"] == "claude-opus-5-5"
    assert entry["capture"]["model_source"] == "transcript"
    stages = build_shard_receipt(entry).model_stages
    labels = dict((model, label) for label, model in stages)
    assert [label for label, _ in stages].count("Observed lead") == 1
    assert sorted(label for label in labels.values() if label.startswith("Observed subagent")) == [
        "Observed subagent 1", "Observed subagent 2"]


def test_headline_falls_back_to_output_ranking_without_lead_messages(repo):
    # Only subagent usage in the window: today's ranking (most output first) still applies.
    transcript = _transcript(repo, [])
    subdir = transcript.with_suffix("") / "subagents"
    subdir.mkdir(parents=True)
    (subdir / "agent.jsonl").write_text("".join(json.dumps(r) + "\n" for r in [
        _assistant_line("a", model="claude-haiku-5-5", output_tokens=1),
        _assistant_line("b", model="claude-sonnet-5-5", output_tokens=100),
    ]), encoding="utf-8")
    _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
    _run(repo, "Stop", transcript_path=str(transcript))
    entry = _runs_lines(repo)[0]
    assert entry["execution_model"] == "claude-sonnet-5-5"
    assert "model_roles" not in entry["capture"]
    assert [label for label, _ in build_shard_receipt(entry).model_stages] == ["Observed 1", "Observed 2"]


def test_transcript_models_keep_first_seen_order_and_existing_cap(repo):
    rows = [_assistant_line(f"m-{i}", model=f"model-{i}", output_tokens=i + 1) for i in range(7)]
    transcript = _transcript(repo, rows)
    _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
    _status(repo, model_id="claude-opus-5-5", cost_total=None)
    _run(repo, "Stop", transcript_path=str(transcript))
    entry = _runs_lines(repo)[0]
    assert entry["capture"]["models_seen"] == ["claude-opus-5-5", "model-0", "model-1", "model-2", "model-3"]
    assert entry["execution_model"] == "claude-opus-5-5"


def test_headless_primary_model_stays_ranked_separately_from_seen_order(repo):
    transcript = _transcript(repo, [
        _assistant_line("first", model="claude-haiku-5-5", output_tokens=1),
        _assistant_line("second", model="claude-opus-5-5", output_tokens=100),
    ])
    _run(repo, "UserPromptSubmit", prompt="task", transcript_path=str(transcript))
    _run(repo, "Stop", transcript_path=str(transcript))
    entry = _runs_lines(repo)[0]
    assert entry["execution_model"] == "claude-opus-5-5"
    assert entry["capture"]["models_seen"] == ["claude-haiku-5-5", "claude-opus-5-5"]


def test_rebuilt_non_owner_keeps_transcript_usage_attributed_elsewhere(repo):
    transcript = _transcript(repo, [
        _assistant_line("main", input_tokens=1_000, output_tokens=200),
    ])
    _run(repo, "UserPromptSubmit", prompt="task")
    _run(repo, "Stop")
    original = _runs_lines(repo)[0]
    # This is the persisted shape of a checkout that did not own the turn.
    original["capture"]["tokens_not_recorded_reason"] = ch.USAGE_ELSEWHERE_REASON
    original["capture"]["cost_not_recorded_reason"] = ch.USAGE_ELSEWHERE_REASON
    rebuilt = ch._buffer_from_entry(original, SID)
    assert rebuilt["usage_elsewhere"] == ch.USAGE_ELSEWHERE_REASON
    rebuilt["transcript_path"] = str(transcript)
    entry = build_hook_entry(rebuilt, repo)
    for key in ("prompt_tokens", "completion_tokens", "total_tokens", "cache_read_tokens",
                "cache_creation_tokens", "tokens_provenance", "estimated_cost", "cost_provenance"):
        assert key not in entry
    assert entry["capture"]["tokens_not_recorded_reason"] == ch.USAGE_ELSEWHERE_REASON
    assert entry["capture"]["cost_not_recorded_reason"] == ch.USAGE_ELSEWHERE_REASON
    assert build_shard_receipt(entry).cost_raw is None
    # A second rebuild/fold cannot resurrect the owner's transcript counters.
    again = ch._buffer_from_entry(entry, SID)
    again["transcript_path"] = str(transcript)
    assert "prompt_tokens" not in build_hook_entry(again, repo)


def test_half_an_emoji_or_a_nul_never_costs_the_event(repo):
    # An agent that cuts a long string can split an emoji in two. UTF-8 cannot hold the half
    # that is left: the test run it was part of used to vanish, and the Receipt said "Not run".
    broken = "\ud83d\x00"
    _run(repo, "SessionStart", source="startup" + broken)
    _run(repo, "UserPromptSubmit", prompt="Fix it " + broken)
    ran = _run(
        repo, "PostToolUse", tool_name="Bash", tool_input={"command": f"python -m pytest -q -k 'a{broken}'"},
        tool_response={"stdout": "1 passed in 0.1s", "stderr": "", "interrupted": False},
    )
    _run(repo, "Stop")
    _run(repo, "SessionEnd", reason="exit")
    assert ran.action != "error"
    raw = (repo / ".openshard" / "runs.jsonl").read_text(encoding="utf-8")
    (record,) = [json.loads(line) for line in raw.splitlines()]
    json.dumps(record, ensure_ascii=False).encode("utf-8")  # raises on a lone half
    assert "\\u0000" not in raw and "\\ud83d" not in raw
    assert record["verification_attempted"] is True
