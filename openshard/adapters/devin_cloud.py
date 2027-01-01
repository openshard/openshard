"""Route Devin hooks with no project cwd using tool-supplied paths."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import Any

from openshard.adapters.claude_hooks import _is_forbidden_capture_root, _now, sanitize_task_excerpt
from openshard.adapters.claude_mcp_install import find_repo_root
from openshard.adapters.codex_hooks import OBSERVED_AT_KEY
from openshard.history.jsonl_store import history_file_lock

_PATCH_HEADER = re.compile(r"^\*\*\* (Add File|Update File|Delete File|Move to): (.+)$", re.MULTILINE)
_PATCH_CHANGE = {"Add File": "create", "Update File": "update", "Delete File": "delete", "Move to": "create"}
_CHAT_OPEN = re.compile(r"""^<received_chat_message\b(?:[^>"']|"[^"]*"|'[^']*')*>""")


def prompt_text(value: object) -> str | None:
    """Remove Devin's transport envelope before any excerpt is taken or stored."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith("<received_chat_message"):
        return text
    opening = _CHAT_OPEN.match(text)
    if not opening:
        return None  # a truncated envelope could still contain sender metadata
    return text[opening.end():].strip().removesuffix("</received_chat_message>").strip()


def patch_paths(args: Mapping[str, Any]) -> list[tuple[str, str]]:
    patch = args.get("input")
    if not isinstance(patch, str):
        return []
    return [(path.strip(), _PATCH_CHANGE[kind]) for kind, path in _PATCH_HEADER.findall(patch)]


def _absolute(path: object) -> Path | None:
    if isinstance(path, str) and path and "\0" not in path:
        candidate = Path(path)
        if candidate.is_absolute():
            return candidate
    return None


def _root(path: Path) -> Path | None:
    root = find_repo_root(path)
    return root if root is not None and not _is_forbidden_capture_root(root) else None


def _location(data: dict, project_dir: str | None) -> tuple[Path, Path] | None:
    """Return (root, working directory) only when all tool paths agree."""
    args = data.get("tool_input")
    args = args if isinstance(args, dict) else {}
    directory = _absolute(args.get("workdir") or data.get("cwd") or project_dir)
    # When present, workdir supplies the relative base even if it has no repo.
    roots: set[Path | None] = set()
    if directory is not None and args.get("workdir"):
        work_root = _root(directory)
        if work_root:
            roots.add(work_root)
    paths = [value for key in ("file_path", "path") if isinstance(value := args.get(key), str) and value]
    if data.get("tool_name") == "apply_patch":
        paths.extend(path for path, _ in patch_paths(args))
    for path in paths:
        absolute = _absolute(path)
        if absolute is None and directory is not None:
            absolute = directory / path
        roots.add(_root(absolute) if absolute is not None else None)
    if not roots and directory is not None:
        roots.add(_root(directory))
    if len(roots) != 1 or (root := roots.pop()) is None:
        return None
    return root, directory if directory is not None and _root(directory) == root else root


def route_documents(raw: bytes, home: Path, project_dir: str | None, event_override: str | None) -> list[bytes]:
    """Remember explicit Git roots per prompt, so pathless Stop can seal each.

    Unscoped calls never inherit a guessed repository from earlier calls. The
    hook process's own directory is not a source of project context.
    """
    try:
        data = json.loads(raw)
    except (UnicodeError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    location = _location(data, project_dir)
    event = data.get("hook_event_name") or event_override
    if event == "UserPromptSubmit":
        data["prompt"] = prompt_text(data.get("prompt"))
    session, prompt = data.get("session_id"), data.get("prompt_id")
    if not all(isinstance(value, str) and value for value in (session, prompt)):
        return [_document(data, location[1])] if location else []
    if location is None and event not in ("SessionStart", "UserPromptSubmit", "Stop"):
        return []
    key = sha256(json.dumps([session, prompt]).encode()).hexdigest()
    index = home / "devin-turns" / f"{key}.json"
    with history_file_lock(index, timeout=0.5):
        try:
            state = json.loads(index.read_text(encoding="utf-8"))
        except FileNotFoundError:
            state = {"roots": [], "pending": []}
        roots = set(state["roots"])
        if event in ("SessionStart", "UserPromptSubmit") and location is None:
            # Only stage the fields consumed by the adapter, never a raw prompt.
            pending = {"session_id": session, "prompt_id": prompt, "hook_event_name": event, OBSERVED_AT_KEY: _now()}
            if event == "UserPromptSubmit":
                pending["prompt"] = sanitize_task_excerpt(data.get("prompt"))
            elif isinstance(data.get("source"), str):
                pending["source"] = data["source"][:40]
            state["pending"].append(pending)
            _write_state(index, state)
            return []
        if event == "Stop":
            if location:
                roots.add(str(location[0]))
            index.unlink(missing_ok=True)
            return [_document(data, root) for name in sorted(roots)
                    if (path := _absolute(name)) is not None and (root := _root(path)) == path]
        if location:
            root, cwd = location
            documents = []
            if str(root) not in roots:
                roots.add(str(root))
                state["roots"] = sorted(roots)
                documents = [_document(pending, root) for pending in state["pending"]]
                _write_state(index, state)
            return [*documents, _document(data, cwd)]
    return []


def _document(data: dict, cwd: Path) -> bytes:
    return json.dumps({**data, "cwd": str(cwd)}).encode()


def _write_state(path: Path, state: dict) -> None:
    """Keep deferred prompts readable only by the current user."""
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(json.dumps(state).encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
