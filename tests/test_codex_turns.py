"""One Codex turn is one Receipt, with everything Codex's own files say about it (``adapters/codex_turn.py``)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path, PureWindowsPath

import jsonschema
import pytest

from openshard.adapters import codex_transcript, codex_turn
from openshard.adapters.claude_capture_service import CaptureRecorder
from openshard.adapters.claude_hooks import handle_hook
from openshard.adapters.claude_queue_lines import decode_queue_text
from openshard.history.receipt_card import build_card, plain_text
from openshard.history.runtime_configuration import runtime_configuration_block
from openshard.history.shard_contract import build_shard_receipt
from openshard.sync.envelope import build_envelope

RECEIPT_SCHEMA = json.loads(
    (Path(__file__).parent / "fixtures" / "platform" / "receipt-sync-envelope.v1.json").read_text(encoding="utf-8"))

SID, HELPER = "01a2a091-0000-7000-8000-000000000001", "01a2a091-0000-7000-8000-0000000000aa"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))  # only a file under Codex's own folder is ever read
    path = tmp_path / "repo"
    path.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@t"], ["config", "user.name", "t"],
                 ["commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run(["git", *args], cwd=path, check=True)
    return path


class Rollout:
    """Codex's session file, in the shape Codex 0.179 writes it."""

    def __init__(self, tmp_path: Path, ident: str = SID, *, day: str = "2026/12/23", clock: str = "10-00-00") -> None:
        folder = tmp_path / "sessions" / day
        folder.mkdir(parents=True, exist_ok=True)
        self.path, self.n = folder / f"rollout-{day.replace('/', '-')}T{clock}-{ident}.jsonl", 0
        self.line("session_meta", {"id": ident, "session_id": SID, "model_provider": "openai"})

    def line(self, kind: str, payload: dict, at: str | None = None) -> None:
        self.n += 1
        stamp = at or f"2026-12-23T10:00:{self.n:02d}.000Z"
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"timestamp": stamp, "type": kind, "payload": payload}) + "\n")

    def turn(self, turn: str, **settings: object) -> None:
        self.line("turn_context", {"turn_id": turn, "effort": "high", "approval_policy": "on-request",
                                   "sandbox_policy": {"type": "workspace-write", "network_access": False}, **settings})

    def request(self, root: str, response: str, *, model: str = "gpt-6.2-sol", total: int = 1000, read: int = 400,
                wrote: int = 0, out: int = 100, at: str | None = None) -> None:
        self.line("token_usage_record", {"turn_id": root, "root_turn_id": root, "response_id": response, "model": model,
                                         "usage": {"input_tokens": total, "cached_input_tokens": read,
                                                   "cache_write_input_tokens": wrote, "output_tokens": out,
                                                   "reasoning_output_tokens": 60}}, at)

    def ran(self, ident: str, code: int) -> None:
        self.line("event_msg", {"type": "item_completed", "item": {"type": "CommandExecution", "id": ident, "exit_code": code}})


def _read(rollout: Rollout, *turns: str, **buf: object):
    return codex_turn.read_turns(rollout.path, SID, {"codex_turns": list(turns), **buf})


class TestUsage:
    def test_only_the_named_turn_is_counted_and_each_token_once(self, tmp_path):
        r = Rollout(tmp_path)
        r.turn("t1")
        r.request("t1", "a")
        r.turn("t2")
        r.request("t2", "b", total=2000, read=500, wrote=300)
        usage = _read(r, "t2")["usage"]
        assert usage["messages"] == 1 and usage["complete"] is True
        assert {k: usage["totals"][k] for k in ("input", "cache_read", "cache_creation", "output")} == {
            "input": 1200, "cache_read": 500, "cache_creation": 300, "output": 100}

    def test_a_helpers_requests_belong_to_the_turn_that_started_it(self, tmp_path):
        main, helper = Rollout(tmp_path), Rollout(tmp_path, HELPER, clock="10-00-05")
        other = Rollout(tmp_path, HELPER[:-1] + "b", day="2026/12/24")
        main.turn("t1")
        main.request("t1", "a")
        helper.request("t1", "a")  # a forked helper's file repeats its parent's lines
        helper.request("t1", "b", model="gpt-6.3-astra")
        other.request("t1", "c")  # past midnight, in the next day's folder
        usage = _read(main, "t1")["usage"]
        assert usage["messages"] == 3 and sorted(usage["by_model"]) == ["gpt-6.2-sol", "gpt-6.3-astra"]

    def test_another_sessions_file_beside_it_is_never_read(self, tmp_path):
        main = Rollout(tmp_path)
        main.request("t1", "a")
        stranger = Rollout(tmp_path, HELPER, clock="10-00-05")
        stranger.path.write_text(stranger.path.read_text().replace(f'"session_id": "{SID}"', '"session_id": "someone-else"'))
        stranger.request("t1", "b")
        assert _read(main, "t1")["usage"]["messages"] == 1

    def test_work_a_helper_did_after_the_seal_goes_on_the_next_receipt_only(self, tmp_path):
        r = Rollout(tmp_path)
        r.request("t1", "a", at="2026-12-23T10:00:05.000Z")
        first = _read(r, "t1")
        assert first["until"] == "2026-12-23T10:00:05.000Z"
        r.request("t1", "late", at="2026-12-23T10:00:09.000Z")
        r.request("t2", "b", at="2026-12-23T10:00:10.000Z")
        buf: dict = {}
        codex_turn.carry_on(buf, {"codex_turns": ["t1"], "codex_counted_until": first["until"]})
        assert _read(r, "t2", **buf)["usage"]["messages"] == 2

    def test_only_the_long_requests_are_priced_as_long(self, tmp_path):
        r = Rollout(tmp_path)
        r.request("t1", "a", total=300_000, read=0)
        r.request("t1", "b", total=200_000, read=0)
        row = _read(r, "t1")["usage"]["by_model"]["gpt-6.2-sol"]
        assert row["input"] == 500_000 and row["long_context"]["input"] == 300_000

    def test_a_count_that_makes_no_sense_leaves_the_usage_incomplete(self, tmp_path):
        r = Rollout(tmp_path)
        r.request("t1", "a")
        r.request("t1", "b", total=10, read=400)
        assert _read(r, "t1")["usage"]["complete"] is False

    def test_an_older_codex_that_labels_nothing_is_left_to_the_older_reader(self, tmp_path):
        r = Rollout(tmp_path)
        r.turn("t1")
        assert _read(r, "t1") is None


class TestSettings:
    def test_effort_policy_sandbox_and_network_reach_the_receipt(self, tmp_path):
        r = Rollout(tmp_path)
        r.turn("t1")
        r.request("t1", "a")
        setup = _read(r, "t1")["setup"]
        block = runtime_configuration_block({"capture": {
            "effort_level": setup["effort"], "effort_source": "codex_transcript", "permission_mode": "default",
            "permission_mode_source": "codex_hook", "permission_modes_seen": ["default"], "codex_setup": setup}})
        assert block == {"effort": "high", "permission_mode": "default", "permission_modes_seen": ["default"],
                         "approval_policy": "on-request", "sandbox_mode": "workspace-write", "network_access": False,
                         "source": "codex", "evidence": "agent_reported"}

    def test_a_setting_that_changed_between_turns_is_left_out(self, tmp_path):
        r = Rollout(tmp_path)
        r.turn("t1")
        r.turn("t2", approval_policy="never", sandbox_policy={"type": "danger-full-access"})
        r.request("t1", "a")
        assert _read(r, "t1", "t2")["setup"] == {"effort": "high"}
        assert _read(r, "t2")["setup"]["network_access"] is True

    def test_effort_alone_reads_as_before(self):
        assert runtime_configuration_block({"capture": {"effort_level": "low", "effort_source": "codex_transcript"}}) == {
            "effort": "low", "source": "codex_transcript", "evidence": "agent_reported"}


def _doc(event: str, repo: Path, rollout: Rollout, turn: str = "t1", **extra: object) -> dict:
    return {"hook_event_name": event, "session_id": SID, "turn_id": turn, "cwd": str(repo), "model": "gpt-6.2-sol",
            "permission_mode": "default", "transcript_path": str(rollout.path), **extra}


def _entries(repo: Path) -> list[dict]:
    path = repo / ".openshard" / "runs.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def _hook(repo: Path, rollout: Rollout, event: str, turn: str = "t1", **extra: object) -> None:
    handle_hook(_doc(event, repo, rollout, turn, **extra), env={}, agent="codex")


def _ran(command: str, ident: str, **extra: object) -> dict:
    return {"tool_name": "Bash", "tool_use_id": ident, "tool_input": {"command": command}, "tool_response": "", **extra}


class TestReceipts:
    def test_each_turn_is_sealed_at_its_stop_with_its_own_tokens(self, repo, tmp_path):
        r = Rollout(tmp_path)
        for turn, total in (("t1", 1000), ("t2", 3000)):
            r.turn(turn)
            _hook(repo, r, "UserPromptSubmit", turn, prompt=f"Do {turn}")
            _hook(repo, r, "PostToolUse", turn, **_ran("ls", f"x-{turn}"))
            r.request(turn, turn, total=total)
            _hook(repo, r, "Stop", turn)
        first, second = _entries(repo)
        assert [e["capture"]["turn_index"] for e in (first, second)] == [1, 2]
        assert all(isinstance(e["capture"]["turn_sealed_at"], str) for e in (first, second))
        assert (first["prompt_tokens"], second["prompt_tokens"]) == (600, 2600)
        assert first["task_id"] == second["task_id"]

    @pytest.mark.parametrize(("models", "usd", "left_out"), [
        (("gpt-6.2-sol", "codex-auto-review"), 0.00224, ["codex-auto-review"]),  # 600 x $2 + 400 x $0.10 + 100 x $10
        (("codex-auto-review",), None, None),  # nothing priced: unknown, never zero
        (("gpt-6.2-sol",), 0.00224, None),
    ])
    def test_a_cost_that_leaves_a_model_out_says_so_everywhere(self, repo, tmp_path, models, usd, left_out):
        r = Rollout(tmp_path)
        _hook(repo, r, "UserPromptSubmit", prompt="Fix it")
        _hook(repo, r, "PostToolUse", **_ran("ls", "x1"))
        for n, model in enumerate(models):
            r.request("t1", f"r{n}", model=model)
        _hook(repo, r, "Stop")
        entry = _entries(repo)[0]
        receipt = build_shard_receipt(entry)
        assert entry.get("estimated_cost") == (usd and pytest.approx(usd))
        assert entry["capture"].get("cost_not_recorded_reason") == (None if usd else "no_official_rate_for_usage")
        assert receipt.cost_display.startswith("at least $") is bool(left_out)
        assert receipt.usage["cost"]["complete"] is (None if usd is None else not left_out)
        card = plain_text(build_card(receipt))
        assert ("at least ~$0.0022" in card, "no list price" in card) == (bool(left_out), bool(left_out))
        sent = build_envelope(entry, 0, core_version="0.0.0-test")
        jsonschema.validate(json.loads(json.dumps(sent)), RECEIPT_SCHEMA)
        assert sent["receipt"].get("unpriced_models") == left_out
        assert sent["receipt"]["cost_usd"] == (usd and pytest.approx(usd))

    def test_the_exit_code_says_whether_the_tests_passed(self, repo, tmp_path):
        r = Rollout(tmp_path)
        _hook(repo, r, "UserPromptSubmit", prompt="Fix it")
        _hook(repo, r, "PostToolUse", **_ran("pytest -q", "x1"))
        _hook(repo, r, "PostToolUse", **_ran("pytest -q", "x2"))
        r.ran("x1", 1)
        r.ran("x2", 0)
        r.request("t1", "a")
        _hook(repo, r, "Stop")
        entry = _entries(repo)[0]
        assert entry["capture"]["command_failure_count"] == 1
        block = entry["verification"]
        assert (block["status"], block["checks_attempted"]) == ("passed", 2)

    def test_a_helper_adds_its_tools_but_never_ends_the_turn_or_replaces_the_file(self, repo, tmp_path):
        r, helper = Rollout(tmp_path), Rollout(tmp_path, HELPER, clock="10-00-05")
        _hook(repo, r, "UserPromptSubmit", prompt="Delegate")
        _hook(repo, helper, "PostToolUse", "h1", agent_id=HELPER, **_ran("ls", "x1"))
        _hook(repo, helper, "Stop", "h1", agent_id=HELPER)
        assert not any(e["capture"].get("turn_sealed_at") for e in _entries(repo))
        r.request("t1", "a")
        helper.request("t1", "b")
        _hook(repo, r, "Stop")
        (entry,) = _entries(repo)
        assert entry["prompt_tokens"] == 1200 and entry["capture"]["codex_turns"] == ["t1"]

    def test_a_turn_a_person_stopped_is_final_at_once_and_not_called_completed(self, repo, tmp_path):
        r = Rollout(tmp_path)
        _hook(repo, r, "UserPromptSubmit", prompt="Do it")
        _hook(repo, r, "PostToolUse", **_ran("ls", "x1"))
        r.request("t1", "a")
        _hook(repo, r, "Interrupt")
        _hook(repo, r, "UserPromptSubmit", "t2", prompt="No, do this")
        _hook(repo, r, "Stop", "t2")
        first, second = _entries(repo)
        assert first["capture"]["turn_sealed_at"] and first["capture"]["status"] == "turn_interrupted"
        assert first["capture"]["task_status"] == "turn_interrupted"
        assert second["capture"]["turn_index"] == 2

    def test_a_tool_hook_seconds_after_the_seal_opens_no_empty_receipt(self, repo, tmp_path):
        r = Rollout(tmp_path)
        _hook(repo, r, "UserPromptSubmit", prompt="Do it")
        _hook(repo, r, "PostToolUse", **_ran("ls", "x1"))
        r.request("t1", "a")
        _hook(repo, r, "Stop")
        _hook(repo, r, "PostToolUse", **_ran("ls -a", "x2"))
        assert len(_entries(repo)) == 1

    def test_the_same_turn_working_again_later_is_not_late(self):
        capture = {"turn_sealed_at": "2026-12-23T10:00:00Z", "codex_turns": ["t1"]}
        late = codex_turn.arrived_late
        assert late(capture, "PostToolUse", "t1", "2026-12-23T10:00:02Z") is True
        assert late(capture, "PostToolUse", "t1", "2026-12-23T10:00:30Z") is False
        assert late(capture, "PostToolUse", "t2", "2026-12-23T10:00:02Z") is False
        assert late(capture, "UserPromptSubmit", "t1", "2026-12-23T10:00:02Z") is False


class TestService:
    def test_a_tool_that_lost_the_race_with_the_stop_is_on_that_turn(self, repo, tmp_path, monkeypatch):
        monkeypatch.setenv("OPENSHARD_HOME", str(tmp_path / "home"))
        r = Rollout(tmp_path)
        r.request("t1", "a")
        core = CaptureRecorder(instance_id="t")
        core.start()
        try:
            for doc in (_doc("SessionStart", repo, r, source="startup"), _doc("UserPromptSubmit", repo, r, prompt="Go"),
                        _doc("PostToolUse", repo, r, **_ran("ls", "x1")), _doc("Stop", repo, r),
                        _doc("PostToolUse", repo, r, **_ran("git status", "x2"))):
                core.record_hook(doc, agent="codex")
            assert core.pending > 0  # held, and never reported as nothing left to do
            assert core.wait_idle(10)
        finally:
            core.stop()
        (entry,) = _entries(repo)
        assert entry["capture"]["turn_sealed_at"] and len(entry["capture"]["codex_turns"]) == 1
        assert [e["action"] for e in entry["events"] if e["event_type"] == "tool.invoked"] == ["Bash: ls", "Bash: git status"]

    def test_a_worker_already_reading_the_queue_waits_for_the_stop_too(self, repo, tmp_path, monkeypatch):
        """The worker can reach the queue the instant the Stop is in it. That turn must still wait for its last tool."""
        monkeypatch.setenv("OPENSHARD_HOME", str(tmp_path / "home"))
        r = Rollout(tmp_path)
        r.request("t1", "a")
        core = CaptureRecorder(instance_id="t")
        written = core._queue_line

        def write_then_drain(root, key, line):
            written(root, key, line)
            if (line.get("data") or {}).get("event") == "Stop":
                core._drain_session(root, key)

        monkeypatch.setattr(core, "_queue_line", write_then_drain)
        core.start()
        try:
            for doc in (_doc("SessionStart", repo, r, source="startup"), _doc("UserPromptSubmit", repo, r, prompt="Go"),
                        _doc("PostToolUse", repo, r, **_ran("ls", "x1")), _doc("Stop", repo, r),
                        _doc("PostToolUse", repo, r, **_ran("git status", "x2"))):
                core.record_hook(doc, agent="codex")
            assert core.wait_idle(10)
        finally:
            core.stop()
        (entry,) = _entries(repo)
        assert [e["action"] for e in entry["events"] if e["event_type"] == "tool.invoked"] == ["Bash: ls", "Bash: git status"]

    def test_the_next_prompt_starts_from_the_files_as_they_were_then(self, repo, tmp_path, monkeypatch):
        monkeypatch.setenv("OPENSHARD_HOME", str(tmp_path / "home"))
        r = Rollout(tmp_path)
        r.request("t1", "a")
        r.request("t2", "b")
        core = CaptureRecorder(instance_id="t")
        core.start()
        try:
            for doc in (_doc("SessionStart", repo, r, source="startup"), _doc("UserPromptSubmit", repo, r, prompt="Go"),
                        _doc("PostToolUse", repo, r, **_ran("ls", "x1")), _doc("Stop", repo, r)):
                core.record_hook(doc, agent="codex")
            assert core.wait_idle(60)
            core.pause_processing()
            core.record_hook(_doc("UserPromptSubmit", repo, r, "t2", prompt="Write it"), agent="codex")
            (repo / "new.py").write_text("x = 1\n")  # written before the worker gets to the prompt
            core.record_hook(_doc("PostToolUse", repo, r, "t2", **_ran("ls", "x2")), agent="codex")
            core.record_hook(_doc("Stop", repo, r, "t2"), agent="codex")
            core.resume_processing()
            assert core.wait_idle(60)
        finally:
            core.stop()
        assert "new.py" not in json.dumps(_entries(repo)[1]["capture"].get("pre_existing_files") or [])
        assert "new.py" in json.dumps(_entries(repo)[1].get("files_detail"))

    def test_stopping_the_service_seals_a_held_turn_at_once(self, repo, tmp_path, monkeypatch):
        monkeypatch.setenv("OPENSHARD_HOME", str(tmp_path / "home"))
        monkeypatch.setattr(codex_turn, "STOP_HOLD_SECONDS", 60.0)
        r = Rollout(tmp_path)
        core = CaptureRecorder(instance_id="t")
        core.start()
        for doc in (_doc("SessionStart", repo, r, source="startup"), _doc("UserPromptSubmit", repo, r, prompt="Go"),
                    _doc("PostToolUse", repo, r, **_ran("ls", "x1")), _doc("Stop", repo, r)):
            core.record_hook(doc, agent="codex")
        core.stop()
        assert _entries(repo)[0]["capture"]["turn_sealed_at"]

    def test_only_a_late_tool_moves(self):
        def line(event: str, turn: str) -> str:
            return json.dumps({"id": f"{event}{turn}", "kind": "hook", "at": "2026-12-23T10:00:00Z", "data": {
                "event": event, "session_id": SID, "agent": "codex", "attrs": {"turn_id": turn}}})

        text = "\n".join([line("Stop", "t1"), line("UserPromptSubmit", "t2"), line("PostToolUse", "t1"), line("PostToolUse", "t2")])
        got = [(i.payload.event, i.payload.attrs["turn_id"]) for i in decode_queue_text(text)]
        assert got == [("PostToolUse", "t1"), ("Stop", "t1"), ("UserPromptSubmit", "t2"), ("PostToolUse", "t2")]


class _WindowsPath(PureWindowsPath):
    def resolve(self):
        return self


@pytest.mark.parametrize(("given", "kept"), [
    ("C:\\Users\\m\\.codex\\sessions\\r.jsonl", "C:\\Users\\m\\.codex\\sessions\\r.jsonl"),
    ("\\\\?\\C:\\Users\\m\\.codex\\sessions\\r.jsonl", "C:\\Users\\m\\.codex\\sessions\\r.jsonl"),
    ("\\\\?\\UNC\\host\\share\\.codex\\r.jsonl", None),
    ("\\\\host\\share\\.codex\\r.jsonl", None),
    ("\\\\?\\C:\\Users\\m\\elsewhere\\r.jsonl", None),
])
def test_a_windows_long_path_is_the_same_local_file(given, kept, monkeypatch):
    """Codex stores a session's path as ``\\\\?\\C:\\...`` on Windows, so a resumed turn lost its tokens."""
    monkeypatch.setattr(codex_transcript, "Path", _WindowsPath)
    assert codex_transcript.valid_codex_transcript_path(given, SID, env={"CODEX_HOME": "C:\\codex"}) == kept
