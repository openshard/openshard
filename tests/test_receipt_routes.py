"""What each capture route puts on a Receipt, field by field.

One row per way a Receipt is made on a machine, driven through the real hook
entry point and read back from the payload the Platform receives. A field the
agent gives must arrive; a field it never gives must be blank, never zero, and
tokens and cost must say why. Losing a field, or starting to fill one, changes
this table, so neither can happen unnoticed.
"""
from __future__ import annotations

import json
import subprocess
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from openshard.adapters.claude_hooks import handle_hook
from openshard.sync.envelope import receipt_payload

SID = "0f1e2d3c-4b5a-4697-8877-665544332211"
CLAUDE, GPT = "claude-opus-5-6", "gpt-6.3-astra"
SILENT = "agent_does_not_report_usage"
UNREADABLE = "transcript_unavailable"

SHOWN = {CLAUDE: "Claude Opus 5.6", GPT: "GPT-6.3 Astra", "gemini-3.8-flash": "Gemini 3.8 Flash", None: "Unknown"}

# route: (agent, model, effort, tokens or the reason there are none, cost or the reason there is none)
ROUTES = {
    "claude_code": ("claude_code", CLAUDE, "high", (1000, 200), "priced"),
    "claude_code_without_transcript": ("claude_code", CLAUDE, "high", UNREADABLE, UNREADABLE),
    "codex": ("codex", GPT, "high", (1000, 200), "priced"),
    "cursor": ("cursor", CLAUDE, None, SILENT, SILENT),
    "antigravity": ("antigravity", "gemini-3.8-flash", None, SILENT, SILENT),
    "grok_build": ("grok_build", None, None, UNREADABLE, UNREADABLE),
    "opencode": ("opencode", GPT, None, (1000, 200), "priced"),
    "hermes": ("hermes", CLAUDE, None, (1000, 200), "priced"),
}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "OPENSHARD_REPO_ROOT"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "repo"
    root.mkdir()
    for args in (["init", "-q", "-b", "work"], ["remote", "add", "origin", "https://github.com/acme/app.git"],
                 ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    (root / ".openshard").mkdir()  # Hermes captures only a repository that already has one
    return root


def _write(path: Path, records: list[dict]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return str(path)


def _claude_transcript(home: Path) -> str:
    return _write(home / ".claude/projects/app" / f"{SID}.jsonl", [{
        "type": "assistant", "timestamp": datetime.now(UTC).isoformat(),
        "message": {"id": "msg_1", "model": CLAUDE, "usage": {
            "input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}}])


def _codex_transcript(home: Path) -> str:
    usage = {"input_tokens": 1000, "output_tokens": 200, "cached_input_tokens": 0, "reasoning_output_tokens": 0, "total_tokens": 1200}
    return _write(home / ".codex/sessions" / f"{SID}.jsonl", [
        {"type": "session_meta", "payload": {"id": SID}},
        {"type": "turn_context", "payload": {"model": GPT, "effort": "high"}},
        {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": usage, "last_token_usage": usage}}}])


def _claude_events(hook: dict, home: Path | None, prompt: str) -> Iterator[tuple[str, dict]]:
    # A cloud session can send an empty transcript path; every hook still names the effort in force.
    base = {**hook, "transcript_path": str(home / ".claude/projects/app" / f"{SID}.jsonl") if home else "", "effort": {"level": "high"}}
    yield "SessionStart", {**base, "source": "startup", "model": CLAUDE}
    yield "UserPromptSubmit", {**base, "prompt": prompt}
    if home:  # the reply comes after its prompt: one written before it belongs to an earlier turn
        _claude_transcript(home)
    yield "PostToolUse", {**base, "tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_response": {}}
    yield "Stop", base


def _events(route: str, repo: Path) -> Iterable[tuple[str, dict]]:
    home, prompt = repo.parent, "Fix the login button"
    hook = {"session_id": SID, "cwd": str(repo)}
    if route.startswith("claude_code"):
        return _claude_events(hook, home if route == "claude_code" else None, prompt)
    if route == "codex":
        base = {**hook, "model": GPT, "transcript_path": _codex_transcript(home)}
        return [("SessionStart", {**base, "source": "startup"}), ("UserPromptSubmit", {**base, "prompt": prompt}), ("Stop", base)]
    if route == "cursor":
        base = {"conversation_id": SID, "cwd": str(repo), "workspace_roots": [str(repo)], "model": CLAUDE}
        return [("sessionStart", base), ("beforeSubmitPrompt", {**base, "prompt": prompt}),
                ("stop", {**base, "status": "completed"}), ("sessionEnd", base)]
    if route == "antigravity":
        base = {"conversationId": SID, "workspacePaths": [str(repo)], "modelName": "gemini-3.8-flash"}
        return [("PreInvocation", base), ("Stop", base)]
    if route == "grok_build":
        base = {"sessionId": SID, "cwd": str(repo)}
        return [("SessionStart", base), ("UserPromptSubmit", {**base, "prompt": prompt}), ("Stop", base), ("SessionEnd", base)]
    if route == "opencode":
        base = {"session_id": SID, "worktree": str(repo), "provider_id": "openai", "model_id": GPT}
        return [("session.created", base), ("chat.message", {**base, "prompt": prompt}),
                ("message.updated", {**base, "message_id": "msg_1", "cost": 0.016, "tokens": {"input": 1000, "output": 200}}),
                ("session.idle", base), ("session.deleted", base)]
    usage = {"input_tokens": 1000, "output_tokens": 200, "cache_read_tokens": 0, "cache_write_tokens": 0}
    request = {"api_request_id": "req_1", "model": CLAUDE, "provider": "anthropic", "usage": usage}
    return [("on_session_start", {**hook, "extra": {"model": CLAUDE}}), ("pre_llm_call", {**hook, "extra": {"user_message": prompt, "model": CLAUDE}}),
            ("post_api_request", {**hook, "extra": request}), ("on_session_end", hook), ("on_session_finalize", hook)]


@pytest.mark.parametrize("route", ROUTES)
def test_every_field_arrives_or_says_why_not(repo: Path, route: str):
    agent, model, effort, tokens, cost = ROUTES[route]
    for event, fields in _events(route, repo):
        outcome = handle_hook({**fields, "hook_event_name": event, "event": event}, agent=agent, event_override=event)
        assert outcome.action != "error", outcome.detail
    (line,) = (repo / ".openshard" / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    receipt = receipt_payload(json.loads(line), 1)

    assert receipt["agent"]
    assert receipt["model"] == SHOWN[model]
    assert (receipt.get("runtime_configuration") or {}).get("effort") == effort
    counted = (receipt.get("tokens_input"), receipt.get("tokens_output"))
    assert (receipt.get("tokens_not_recorded_reason") if isinstance(tokens, str) else counted) == tokens
    assert counted == (tokens if isinstance(tokens, tuple) else (None, None))
    if cost == "priced":
        assert receipt["cost_usd"] > 0 and receipt["cost_is_estimate"] is True
    else:
        assert receipt.get("cost_usd") is None and receipt["cost_not_recorded_reason"] == cost
    assert receipt["branch"] == "work"
    assert receipt["repo_identity"] == "github.com/acme/app"
    assert receipt["verification"]["status"]


def test_a_status_line_cost_that_never_moved_is_not_free(repo: Path):
    """The real case: a turn with 33 tool calls whose status line still showed the last turn's figure."""
    from openshard.adapters.claude_hooks import handle_claude_status

    base = {"session_id": SID, "cwd": str(repo), "transcript_path": ""}
    handle_hook({**base, "hook_event_name": "UserPromptSubmit", "prompt": "Fix it"}, agent="claude_code")
    for _ in range(2):
        handle_claude_status({**base, "model": {"id": CLAUDE}, "cost": {"total_cost_usd": 1.25}})
    handle_hook({**base, "hook_event_name": "Stop"}, agent="claude_code")
    (line,) = (repo / ".openshard" / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    receipt = receipt_payload(json.loads(line), 1)
    assert receipt.get("cost_usd") is None and receipt["cost_not_recorded_reason"] == UNREADABLE


def test_a_session_that_never_replied_says_so(repo: Path):
    """The real case: a chat opened from the desktop app took its prompts, then ended with no step finished."""
    base = {"session_id": SID, "cwd": str(repo), "transcript_path": _write(
        repo.parent / ".claude/projects/app" / f"{SID}.jsonl", [{"type": "user", "message": {"content": "Fix it"}}])}
    for event, extra in (("SessionStart", {"source": "startup"}), ("UserPromptSubmit", {"prompt": "Fix it"}),
                         ("SessionEnd", {"reason": "other"})):
        handle_hook({**base, **extra, "hook_event_name": event}, agent="claude_code")
    (line,) = (repo / ".openshard" / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    receipt = receipt_payload(json.loads(line), 1)
    assert receipt["tokens_not_recorded_reason"] == receipt["cost_not_recorded_reason"] == "no_agent_reply_seen"
    assert receipt.get("tokens_input") is None and receipt.get("cost_usd") is None


def _codex_receipt(repo: Path, records: list[dict] | None, *, stop: bool = True) -> dict:
    path = "" if records is None else _write(repo.parent / ".codex/sessions/2026/12/29" / f"rollout-1-{SID}.jsonl", records)
    base = {"session_id": SID, "cwd": str(repo), "transcript_path": path, "model": GPT, "turn_id": "t1"}
    events = [("SessionStart", {"source": "startup"}), ("UserPromptSubmit", {"prompt": "Fix it"})]
    for event, extra in [*events, *([("Stop", {})] if stop else []), ("SessionEnd", {"reason": "other"})]:
        handle_hook({**base, **extra, "hook_event_name": event}, agent="codex")
    (line,) = (repo / ".openshard" / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    return receipt_payload(json.loads(line), 1)


def _codex_records(*models: str, counted: bool = True) -> list[dict]:
    total = {"input_tokens": 1000, "cached_input_tokens": 0, "output_tokens": 200, "total_tokens": 1200}
    return [{"type": "session_meta", "payload": {"id": SID, "model_provider": "openai"}},
            *({"type": "turn_context", "payload": {"model": model}} for model in models),
            *([{"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": total}}}] if counted else [])]


@pytest.mark.parametrize(("records", "stop", "why"), [
    (None, True, "transcript_unavailable"),
    (_codex_records(GPT, counted=False), False, "no_agent_reply_seen"),
    (_codex_records(GPT, counted=False), True, "transcript_has_no_usage"),
])
def test_a_codex_receipt_without_usage_says_why(repo: Path, records, stop: bool, why: str):
    """The real case: a Codex prompt with no reply had no tokens, no cost and no reason for either."""
    receipt = _codex_receipt(repo, records, stop=stop)
    assert receipt["tokens_not_recorded_reason"] == receipt["cost_not_recorded_reason"] == why
    assert receipt.get("tokens_input") is None and receipt.get("cost_usd") is None


@pytest.mark.parametrize(("models", "why"), [
    ((GPT, "gpt-6.2"), "model_not_identified"),
    (("gpt-with-no-list-price",), "no_official_rate_for_usage"),
])
def test_codex_tokens_without_a_cost_say_which_part_is_missing(repo: Path, models, why: str):
    receipt = _codex_receipt(repo, _codex_records(*models))
    assert receipt["tokens_input"] == 1000 and receipt.get("tokens_not_recorded_reason") is None
    assert receipt.get("cost_usd") is None and receipt["cost_not_recorded_reason"] == why
