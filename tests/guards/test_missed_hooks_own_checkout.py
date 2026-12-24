"""In a session across two repositories, a Receipt counts only its own checkout's missed tool calls."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from openshard.adapters.claude_cross_checkout import ATTR as SHARED
from openshard.adapters.claude_hooks import (
    apply_reduced_hook,
    extract_hook_payload,
    reduce_hook_payload,
)

SID = "0f1e2d3c-4b5a-4697-8877-665544332211"


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _tool_call(n: int, cwd: Path, at: datetime) -> str:
    tool = {"type": "tool_use", "id": f"toolu_{n}", "name": "Bash", "input": {"command": "x"}}
    result = {"type": "tool_result", "tool_use_id": f"toolu_{n}", "is_error": False, "content": "x"}
    usage = {"input_tokens": 1, "output_tokens": 1, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    common = {"sessionId": SID, "timestamp": _stamp(at)}
    return "".join(json.dumps(record) + "\n" for record in (
        {"type": "assistant", "cwd": str(cwd), **common,
         "message": {"id": f"msg_{n}", "role": "assistant", "model": "claude-opus-5-5", "content": [tool], "usage": usage}},
        {"type": "user", **common, "message": {"role": "user", "content": [result]}},
    ))


def test_the_other_checkouts_calls_are_not_counted(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setenv("OPENSHARD_HOME", str(tmp_path / "home"))
    mine, other = tmp_path / "mine", tmp_path / "other"
    mine.mkdir()
    other.mkdir()
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=mine, check=True)
    transcript = tmp_path / "claude-config" / "projects" / "work" / f"{SID}.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.touch()

    def hook(event: str, **fields) -> None:
        payload = extract_hook_payload({"session_id": SID, "transcript_path": str(transcript), "cwd": str(mine),
                                        "hook_event_name": event, **fields})
        reduced = reduce_hook_payload(payload, mine)
        reduced.attrs = {**reduced.attrs, SHARED: True}  # what the workspace router marks on a shared session
        assert apply_reduced_hook(reduced, mine).action != "error"

    hook("SessionStart", source="startup")
    hook("UserPromptSubmit", prompt="do the work")
    now = datetime.now(UTC)
    calls = [other, other, other, mine, mine]
    transcript.write_text("".join(_tool_call(n, cwd, now) for n, cwd in enumerate(calls)), encoding="utf-8")
    hook("PostToolUse", tool_name="Bash", tool_input={"command": "x"}, tool_response={"stdout": "x"})
    hook("Stop")

    # One of this checkout's two calls reached its hook, so its Receipt is missing one, not four.
    receipt = json.loads((mine / ".openshard" / "runs.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    missed = [r["count"] for r in receipt["capture"]["completeness"]["reasons"] if r["kind"] == "tool_calls_without_hook"]
    assert missed == [1]
