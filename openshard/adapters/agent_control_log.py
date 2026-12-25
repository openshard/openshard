"""What the control hook answered, kept beside the session and read into its Receipt.

Written by ``adapters/agent_control.py``, one line per answer that was not
"no rule applies". Holds the rule's reason and never the path or command.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_MAX_DECISIONS = 20
_HOOKS = {"claude_code": "claude_code_pretooluse_hook", "codex": "codex_pretooluse_hook"}
_MAX_LOG_BYTES = 256 * 1024


def _log_path(root: Path, session_id: str) -> Path:
    name = hashlib.sha256(session_id.encode()).hexdigest()[:32]
    return root / ".openshard" / "control" / f"{name}.jsonl"


def record(root: Path, session_id: str, answer: Mapping[str, Any]) -> None:
    """Keep one answer. A failed write loses the record, never the answer itself."""
    path = _log_path(root, session_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists() or path.stat().st_size < _MAX_LOG_BYTES:
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(dict(answer)) + "\n")
    except OSError:
        pass


def _parse(stamp: object) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def stamp(entry: dict, buf: Mapping[str, Any], repo_root: Path) -> None:
    """``capture.agent_control``: the answers given since this Receipt's work began. Absent when there were none."""
    session_id, since = buf.get("session_id"), _parse(buf.get("started_at"))
    if not isinstance(session_id, str) or since is None:
        return
    try:
        lines = _log_path(repo_root, session_id).read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    found: list[dict[str, Any]] = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        at = _parse(row.get("at")) if isinstance(row, dict) else None
        if at is not None and at >= since and row.get("decision") in ("deny", "ask"):
            found.append(row)
    if found:
        entry["capture"]["agent_control"] = {
            "version": 1, "enforced_by": _HOOKS.get(str(buf.get("agent") or "claude_code"), "pretooluse_hook"),
            "denied": sum(r["decision"] == "deny" for r in found),
            "asked": sum(r["decision"] == "ask" for r in found),
            "decisions": found[-_MAX_DECISIONS:],
        }


__all__ = ["record", "stamp"]
