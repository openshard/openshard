"""Follow a Codex session started outside every git repository into the ones it works in.

Codex opened in a folder that holds several repositories belongs to none of them, so its
user-level hook recorded nothing. Here each event's own evidence (the files a patch names, the
folder a command moved to) says which repository it worked in. The first such event opens a
Receipt there, with the session's start and the current prompt delivered late, never invented.
From then on that repository also gets every later prompt and end.

Codex runs its tool hook in the background, so a turn's end can overtake its last tool. The end is
kept until the next prompt, and delivered after a tool that names a new repository.

Codex reports one running token total for the whole session: only the first repository's
Receipts count it, and the others say the usage is on another Receipt. A late start or prompt
carries no transcript, because the total no longer says where the session stood then.

What is kept lives in ``<OPENSHARD_HOME>/sessions-followed/`` and goes when the session ends.
"""
from __future__ import annotations

import io
import json
import os
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openshard.adapters.claude_user_hooks import (
    _state_path,
    _sweep_stale,
    placed_copy,
    work_repos,
)
from openshard.adapters.codex_hooks import OBSERVED_AT_KEY, USAGE_ELSEWHERE_KEY
from openshard.util.trouble import note_trouble

_OPENERS = ("SessionStart", "UserPromptSubmit")
_TURN_ENDS = ("Stop", "Interrupt")
_MAX_REPOS = 10
_LOCK_SECONDS = 2.0  # Codex gives most hooks 5 seconds and a session's end 3
_LAST_TOOL_SECONDS = 1.0


def _load(path: Path) -> dict[str, Any] | None:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) else None


def _save(path: Path, state: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, path)


def _for_repo(data: Mapping[str, Any], repo: str, home: str, *, late: bool = False) -> bytes:
    changed = {k: v for k, v in data.items() if k != ("transcript_path" if late else OBSERVED_AT_KEY)}
    if repo != home:
        changed[USAGE_ELSEWHERE_KEY] = True
    return json.dumps(changed).encode("utf-8")


def _plan(data: dict[str, Any], state: dict[str, Any]) -> list[tuple[str, bytes]]:
    """``(repository, payload)`` for each delivery this event causes, in order. Updates *state*."""
    event, repos = data.get("hook_event_name"), state["repos"]
    if event in _OPENERS:
        data[OBSERVED_AT_KEY] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        state["opening"] = [e for e in state["opening"] if e.get("hook_event_name") != event] + [data]
        state["ended"] = None
    if event != "PostToolUse":
        if event in _TURN_ENDS:
            state["ended"] = data
        return [(repo, _for_repo(data, repo, repos[0])) for repo in repos]
    out: list[tuple[str, bytes]] = []
    for i, found in enumerate(work_repos(data)):
        placed = placed_copy(json.dumps(data).encode("utf-8"), data, found, i == 0)
        if placed is None:
            continue
        repo, new = str(found), str(found) not in repos
        if new:
            if len(repos) >= _MAX_REPOS:
                continue
            repos.append(repo)
            out += [(repo, _for_repo(e, repo, repos[0], late=True)) for e in state["opening"]]
        out.append((repo, _for_repo(json.loads(placed), repo, repos[0])))
        if new and state["ended"]:
            out.append((repo, _for_repo(state["ended"], repo, repos[0])))
    return out


def follow(
    raw: bytes, env: Mapping[str, str], *, event_override: str | None = None, spawn: bool = True,
) -> str:
    """Deliver one event of a session that started outside every repository. Never raises."""
    from openshard.adapters.claude_capture_client import run_hook_via_service
    from openshard.adapters.claude_hooks import parse_hook_payload
    from openshard.history.jsonl_store import history_file_lock

    try:
        data = parse_hook_payload(raw)
        session_id = data.get("session_id") if data else None
        if data is None or not isinstance(session_id, str) or not session_id.strip():
            return "skipped: empty or malformed payload"
        data = dict(data)
        data.setdefault("hook_event_name", event_override)
        event = data["hook_event_name"]
        path = _state_path(env, session_id.strip())
        path.parent.mkdir(parents=True, exist_ok=True)
        if event == "SessionEnd":
            deadline = time.monotonic() + _LAST_TOOL_SECONDS
            while (_load(path) or {"repos": True})["repos"] == [] and time.monotonic() < deadline:
                time.sleep(0.05)
        outcomes: list[str] = []
        with history_file_lock(path, timeout=_LOCK_SECONDS):
            state = _load(path)
            if state is None:
                if event not in _OPENERS:
                    return "skipped: not inside a git repository"
                state = {"repos": [], "opening": [], "ended": None}
            for repo, body in _plan(data, state):
                outcomes.append(run_hook_via_service(
                    io.BytesIO(body), env={**env, "CLAUDE_PROJECT_DIR": repo}, event_override=None,
                    agent="codex", spawn=spawn,
                ))
            if event == "SessionEnd":
                path.unlink(missing_ok=True)
                _sweep_stale(path.parent)
            elif "error" not in outcomes:
                _save(path, state)
        return f"followed: {', '.join(outcomes)}" if outcomes else "skipped: not inside a git repository"
    except Exception as exc:
        note_trouble("capture", exc, dict(env))
        return f"skipped: could not follow the session ({type(exc).__name__})"


__all__ = ["follow"]
