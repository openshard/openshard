"""What one Codex turn used, how it was set up and how its commands ended, from Codex's own session files.

Codex's hooks name the turn they belong to (``turn_id``) but carry no tokens, no
effort and no exit code. Its session file has all three, labelled by turn:

* ``token_usage_record``: one line per model request, with the model, the
  tokens and ``root_turn_id``, the turn the person asked for. A sub-agent has a
  file of its own, and its requests name the same ``root_turn_id``, so its work
  is counted with the turn that started it;
* ``turn_context``: the effort, approval policy and sandbox the turn ran under;
* ``item_completed`` / ``CommandExecution``: a command's exit code, under the id
  the ``PostToolUse`` hook gave (``tool_use_id``).

Each request is priced by its own length and its own model, which a session
total cannot do (``adapters/codex_transcript.py``, still used for a Codex too old
to write these lines).

The file is not a stable interface, so an unknown shape gives nothing rather
than a guess. Numbers, ids and the settings below are read. Prompts, replies,
commands and their output are not. Never raises.
"""

from __future__ import annotations

import copy
import json
import threading
import zlib
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

from openshard.adapters.capture_agents import AGENT_CODEX
from openshard.adapters.codex_transcript import _MODEL_RE, _PROVIDER_RE, _count, _safe_identifier
from openshard.adapters.context_window import add_request, note_size
from openshard.adapters.file_checksum import checksum_start

EFFORTS = ("low", "medium", "high", "xhigh", "max")
APPROVAL_POLICIES = frozenset({"untrusted", "on-request", "on-failure", "granular", "never"})
SANDBOX_MODES = frozenset({"read-only", "workspace-write", "danger-full-access", "external-sandbox"})
MAX_TURNS = 200
STOP_HOLD_SECONDS = 1.0  # how long the capture service lets a turn's last tool hooks catch up with its Stop
LATE_TOOL_SECONDS = 3.0
MAX_COMMANDS = 1_000
_MAX_BYTES = 256 * 1024 * 1024  # most of it is output, which is skipped line by line
_MAX_LINE = 2_000_000
_MAX_SUBAGENT_FILES = 64
_MAX_SCANNED = 400
_MARKERS = (b'"token_usage_record"', b'"turn_context"', b'"session_meta"', b'"CommandExecution"',
            b'"task_started"', b'"turn_started"')
_FIELDS = ("input", "output", "cache_read", "cache_creation", "cache_creation_5m", "cache_creation_1h", "cache_creation_unsplit")


def own_turn(attrs: Mapping[str, Any]) -> str | None:
    """The turn a hook belongs to, or None. A sub-agent's hook names the sub-agent's own turn, not one of ours."""
    turn = attrs.get("turn_id")
    return turn if isinstance(turn, str) and turn and attrs.get("subagent") is not True else None


def note_turn(buf: dict, attrs: Mapping[str, Any]) -> None:
    """Remember which Codex turn this Receipt covers."""
    turn = own_turn(attrs)
    if turn is None:
        return
    turns = buf.setdefault("codex_turns", [])
    if turn not in turns and len(turns) < MAX_TURNS:
        turns.append(turn)


def carry_on(buf: dict, capture: Mapping[str, Any]) -> None:
    """The next Receipt of a session: a turn the last one closed may still have a sub-agent working.

    What was already counted stays there (``codex_counted_until``); anything after it is counted here.
    """
    own = [t for t in capture.get("codex_turns") or [] if isinstance(t, str)]
    until = capture.get("codex_counted_until")
    if own and isinstance(until, str):
        buf["codex_closed"] = {"turns": own[-MAX_TURNS:], "until": until}


def arrived_late(capture: object, hook: str, turn: str | None, now: str | None) -> bool:
    """A tool hook of a turn that was sealed moments ago: Codex does not wait for it, so it can come in after the ``Stop``.

    The capture service already waits ``STOP_HOLD_SECONDS`` for these. One later still belongs to a final
    Receipt and must not open an empty next turn. After that the same turn is really working again
    (another tool's ``Stop`` hook can send Codex back to it).
    """
    if hook != "PostToolUse" or turn is None or not isinstance(capture, Mapping):
        return False
    sealed = capture.get("turn_sealed_at")
    if turn not in (capture.get("codex_turns") or []) or not isinstance(sealed, str) or now is None:
        return False
    try:
        return (datetime.fromisoformat(now) - datetime.fromisoformat(sealed)).total_seconds() <= LATE_TOOL_SECONDS
    except (TypeError, ValueError):
        return False


def late_commit(buf: dict, persisted: Mapping[str, Any], hook: Any) -> None:
    """A ``git commit`` hook that came in after its turn was sealed goes on this next Receipt.

    So the commit is looked for from where, and when, the turn that made it began. Without this it would be on
    no Receipt at all, and its checks would have nothing to attach to.
    """
    capture = persisted.get("capture") or {}
    if hook is None or not hook.git_write or own_turn(hook.attrs) not in (capture.get("codex_turns") or [None]):
        return
    if isinstance(capture.get("turn_sealed_at"), str) and isinstance(persisted.get("git_head_commit_hash"), str):
        buf["git_head_commit_hash"] = persisted["git_head_commit_hash"]
        buf["commits_from"] = capture.get("started_at")


def stored(source: Mapping[str, Any]) -> dict[str, Any]:
    """The turn facts in a buffer or a record's ``capture``, re-checked. Empty when none."""
    out: dict[str, Any] = {}
    turns = [t for t in source.get("codex_turns") or [] if isinstance(t, str)][:MAX_TURNS]
    if turns:
        out["codex_turns"] = turns
    if isinstance(source.get("codex_counted_until"), str):
        out["codex_counted_until"] = source["codex_counted_until"]
    closed = source.get("codex_closed")
    if isinstance(closed, Mapping) and isinstance(closed.get("until"), str) and isinstance(closed.get("turns"), list):
        out["codex_closed"] = {"turns": [t for t in closed["turns"] if isinstance(t, str)], "until": closed["until"]}
    return out


_Line = tuple[str, str, dict]
# What ``_Reading`` looks at in each kind of line. Only this much of a line is remembered.
_READ_KEYS = {
    "session_meta": ("id", "model_provider"),
    "token_usage_record": ("root_turn_id", "turn_id", "response_id", "model", "usage"),
    "turn_context": ("turn_id", "effort", "reasoning_effort", "approval_policy", "sandbox_policy"),
    "event_msg": ("item", "turn_id", "model_context_window"),
}
_ITEM_KEYS = ("id", "exit_code")


class _Kept(NamedTuple):
    end: int  # just after a newline
    checksum: int  # of every byte before it
    lines: tuple[_Line, ...]  # read from those bytes


_NOTHING = _Kept(0, 0, ())
_MAX_KEPT_LINES = 50_000  # over every file, least recently used dropped first; a longer file is read whole each time
_MAX_KEPT_FILES = 512
# Memory only. Entries are never changed, and are checked against the file on every use, so any
# thread's entry is safe for every other; the lock is not held while a file is read.
_kept: OrderedDict[str, _Kept] = OrderedDict()
_kept_lock = threading.Lock()


def _line(raw: bytes) -> _Line | None:
    """``(line type, timestamp, payload)`` when *raw* is a line this module reads."""
    if len(raw) > _MAX_LINE or not any(m in raw for m in _MARKERS):
        return None
    try:
        record = json.loads(raw)
    except (ValueError, RecursionError):
        return None  # the last line can still be being written
    payload = record.get("payload") if isinstance(record, dict) else None
    kind = str(record.get("type")) if isinstance(payload, dict) else ""
    if not isinstance(payload, dict) or kind not in _READ_KEYS:
        return None
    slim = {k: payload[k] for k in _READ_KEYS[kind] if k in payload}
    if "item" in slim:
        item = slim["item"]
        slim["item"] = {k: item[k] for k in _ITEM_KEYS if k in item} if isinstance(item, dict) else None
    return kind, str(record.get("timestamp") or ""), slim


def _keep(key: str, kept: _Kept) -> None:
    with _kept_lock:
        _kept[key] = kept
        _kept.move_to_end(key)
        while len(_kept) > _MAX_KEPT_FILES or sum(len(k.lines) for k in _kept.values()) > _MAX_KEPT_LINES:
            _kept.popitem(last=False)


def _lines(path: Path) -> list[_Line]:
    """The lines of *path* this module reads. Codex only appends, so those read before are not parsed again.

    They are used only when the bytes they came from are still at the start of
    this same open file; one that was rewritten, truncated or replaced is read
    from the start.
    """
    with _kept_lock:
        kept = _kept.get(str(path), _NOTHING)
    with path.open("rb") as stream:
        if checksum_start(stream, kept.end) != (kept.end, kept.checksum):
            kept = _NOTHING
            stream.seek(0)
        end, checksum, lines = kept.end, kept.checksum, list(kept.lines)
        unfinished = None
        for raw in stream:
            line = _line(raw)
            if not raw.endswith(b"\n"):
                unfinished = line  # it can still grow: used now, read again next time
                break
            end, checksum = end + len(raw), zlib.crc32(raw, checksum)
            if line is not None:
                lines.append(line)
    if end:
        _keep(str(path), _Kept(end, checksum, tuple(lines)))
    return [*lines, unfinished] if unfinished is not None else lines


def _belongs(path: Path, session_id: str) -> bool:
    """Whether *path* opens as a sub-agent's file of this session."""
    try:
        with path.open("rb") as stream:
            record = json.loads(stream.readline(_MAX_LINE))
    except (OSError, ValueError, RecursionError):
        return False
    payload = record.get("payload") if isinstance(record, dict) else None
    return isinstance(payload, dict) and payload.get("session_id") == session_id and payload.get("id") != session_id


def subagent_files(path: Path, session_id: str) -> list[Path]:
    """The session's sub-agent files: beside *path*, or in the next days' folders of a session left open overnight."""
    try:
        folders = [path.parent]
        if path.parent.name.isdigit() and path.parent.parent.name.isdigit():
            root = path.parent.parent.parent.parent
            day = path.parent.relative_to(root).as_posix()
            folders += sorted(d for d in root.glob("*/*/*") if d.is_dir() and d.relative_to(root).as_posix() > day)[:14]
        candidates = [p for folder in folders for p in folder.glob("rollout-*.jsonl") if p != path and p.name > path.name]
        candidates = sorted(candidates, key=lambda p: p.name)[:_MAX_SCANNED]
        return [p for p in candidates if _belongs(p, session_id)][:_MAX_SUBAGENT_FILES]
    except (OSError, ValueError):
        return []


def _request_row(usage: object) -> dict[str, int] | None:
    """One request's tokens, each counted once: Codex's input includes what was read from and written to the cache."""
    if not isinstance(usage, Mapping):
        return None
    total, output, read = (_count(usage.get(k)) for k in ("input_tokens", "output_tokens", "cached_input_tokens"))
    written = _count(usage.get("cache_write_input_tokens", 0))
    if total is None or output is None or read is None or written is None or read + written > total:
        return None
    # Codex asks for no cache lifetime, so its writes are at the default one: ``cache_write_per_mtok``.
    return {"input": total - read - written, "output": output, "cache_read": read, "cache_creation": written,
            "cache_creation_5m": written, "cache_creation_1h": 0, "cache_creation_unsplit": 0}


def _add(into: dict[str, Any], row: Mapping[str, int]) -> None:
    for key in _FIELDS:
        into[key] = int(into.get(key) or 0) + row[key]
    into["messages"] = int(into.get("messages") or 0) + 1


class _Reading:
    def __init__(self, session_id: str, turns: set[str], closed: Mapping[str, Any], commands: set[str]) -> None:
        self.session_id, self.turns, self.commands = session_id, turns, commands
        self.closed, self.closed_until = set(closed.get("turns") or []) - turns, str(closed.get("until") or "")
        self.reopened, self.until = set(closed.get("turns") or []) & turns, ""
        self.totals: dict[str, Any] = {}
        self.by_model: dict[str, dict[str, Any]] = {}
        self.seen: set[str] = set()
        self.exits: dict[str, int] = {}
        self.settings: list[dict[str, Any]] = []
        self.provider: str | None = None
        self.complete, self.labelled = True, False
        self.context: dict[str, Any] = {}

    def counts(self, root: object, at: str) -> bool:
        if root in self.reopened or root in self.closed:
            return at > self.closed_until
        return root in self.turns

    def usage(self, at: str, payload: dict, *, main: bool) -> None:
        from openshard.models.pricing import official_rate

        self.labelled = True
        if not self.counts(payload.get("root_turn_id") or payload.get("turn_id"), at):
            return
        response = payload.get("response_id")
        if isinstance(response, str) and response:
            if response in self.seen:
                return  # a forked sub-agent's file repeats its parent's lines
            self.seen.add(response)
        row = _request_row(payload.get("usage"))
        if row is None:
            self.complete = False
            return
        model = _safe_identifier(payload.get("model"), _MODEL_RE) or "unknown"
        _add(self.totals, row)
        if main:  # a sub-agent's file is about its own context window
            add_request(self.context, row["input"] + row["cache_read"] + row["cache_creation"])
        mine = self.by_model.setdefault(model, {})
        _add(mine, row)
        rate = official_rate(model)
        if rate is not None and rate.long_context_threshold is not None:
            long = mine.setdefault("long_context", dict.fromkeys(_FIELDS, 0))
            if row["input"] + row["cache_read"] + row["cache_creation"] > rate.long_context_threshold:
                _add(long, row)
        self.until = max(self.until, at)

    def read(self, path: Path, *, main: bool) -> bool:
        first = True
        for kind, at, payload in _lines(path):
            if kind == "session_meta":
                if main and first and payload.get("id") != self.session_id:
                    return False
                if main and first:
                    self.provider = _safe_identifier(payload.get("model_provider"), _PROVIDER_RE)
                first = False
            elif kind == "token_usage_record":
                self.usage(at, payload, main=main)
            elif kind == "turn_context" and main and payload.get("turn_id") in self.turns:
                self.settings.append(payload)
            elif kind == "event_msg" and "model_context_window" in payload:
                if main and payload.get("turn_id") in self.turns:
                    note_size(self.context, payload["model_context_window"], "codex_session_file")
            elif kind == "event_msg":
                item = payload.get("item")
                if isinstance(item, dict) and item.get("id") in self.commands:
                    code = item.get("exit_code")
                    if isinstance(code, int) and not isinstance(code, bool):
                        self.exits[item["id"]] = code
        return not (main and first)


def _same(values: list[object], allowed: Iterable[str]) -> str | None:
    """The one value every turn ran with, or None when they differ or are not known."""
    distinct = set(map(str, values))
    return distinct.pop() if len(distinct) == 1 and distinct <= set(allowed) else None


def _setup(settings: list[dict[str, Any]]) -> dict[str, Any]:
    if not settings:
        return {}
    sandboxes: list[dict[str, Any]] = [b if isinstance(b := s.get("sandbox_policy"), dict) else {} for s in settings]
    policies = [next(iter(p), None) if isinstance(p := s.get("approval_policy"), dict) else p for s in settings]
    out: dict[str, Any] = {
        "effort": _same([s.get("effort", s.get("reasoning_effort")) for s in settings], EFFORTS),
        "approval_policy": _same(policies, APPROVAL_POLICIES),
        "sandbox_mode": _same([b.get("type") for b in sandboxes], SANDBOX_MODES),
    }
    network = {b.get("network_access") for b in sandboxes}
    if len(network) == 1 and isinstance(only := network.pop(), bool):
        out["network_access"] = only
    elif out["sandbox_mode"] == "danger-full-access":
        out["network_access"] = True
    return {k: v for k, v in out.items() if v is not None}


def read_turns(path: Path, session_id: str, buf: Mapping[str, Any], commands: Iterable[str] = ()) -> dict[str, Any] | None:
    """The turns *buf* names, or None when this Codex does not label its lines by turn.

    ``usage`` is shaped like ``read_codex_transcript_usage``'s result, ``setup`` holds the settings every turn
    shared, ``exits`` the exit codes found for *commands* and ``until`` the time of the last request counted.
    """
    turns = {t for t in buf.get("codex_turns") or [] if isinstance(t, str)}
    if not turns:
        return None
    closed = buf.get("codex_closed")
    reading = _Reading(session_id, turns, closed if isinstance(closed, Mapping) else {}, set(commands))
    try:
        files = subagent_files(path, session_id)
        if sum(p.stat().st_size for p in (path, *files)) > _MAX_BYTES or not reading.read(path, main=True):
            return None
        for other in files:
            reading.read(other, main=False)
    except OSError:
        return None
    if not reading.labelled:
        return None
    result: dict[str, Any] = {"usage": None, "setup": _setup(reading.settings), "exits": reading.exits, "until": reading.until}
    if reading.totals:
        messages = int(reading.totals.pop("messages"))
        result["usage"] = {
            "messages": messages, "totals": reading.totals, "by_model": reading.by_model, "complete": reading.complete,
            **({} if reading.complete else {"incomplete_reason": "malformed_runtime_counter"}),
            "provider": reading.provider, "models": list(reading.by_model)[:5], "turn_count": len(turns),
            "context": reading.context,
            **({"effort": result["setup"]["effort"]} if "effort" in result["setup"] else {}),
        }
    return result


_CHECK_STATE = ("checks", "checks_total", "checks_passed_runs", "checks_failed_runs", "check_latest", "check_suites",
                "check_latest_overflow")


def note_command(buf: dict, payload: Any, action: str, at: str) -> None:
    """Keep one command's id, and what check it ran, until Codex's file says how it ended."""
    if payload.agent != AGENT_CODEX:
        return
    ident = payload.attrs.get("tool_use_id")
    commands = buf.setdefault("codex_commands", {})
    if not isinstance(ident, str) or len(commands) >= MAX_COMMANDS:
        return
    if not commands:
        buf["codex_checks_before"] = copy.deepcopy({k: buf[k] for k in _CHECK_STATE if k in buf})
        buf["codex_failures_before"] = int(buf.get("command_failure_count") or 0)
    check = None
    if payload.command_kind in ("test", "lint", "typecheck", "build"):
        # A test line written so it cannot fail was already noted when the command arrived.
        items = [{k: v for k, v in i.items() if k != "exit_masked"} for i in payload.check_commands or []]
        check = {"items": items or None, "kind": payload.command_kind, "key": payload.command_key, "action": action}
    commands[ident] = {"at": at, "check": check}


def _settle_commands(buf: dict, exits: Mapping[str, int]) -> None:
    """Work the session's checks out again with the exit codes now known. The hook alone never says how a command ended."""
    from openshard.adapters.claude_hook_checks import record_checks

    commands = buf.get("codex_commands")
    if not commands or not exits:
        return
    for key in _CHECK_STATE:
        buf.pop(key, None)
    buf.update(copy.deepcopy(buf.get("codex_checks_before") or {}))
    failures = int(buf.get("codex_failures_before") or 0)
    for ident, command in commands.items():
        code = exits.get(ident)
        failures += int(bool(code))
        check = command.get("check")
        if check:
            outcome = "unknown" if code is None else ("failed" if code else "passed")
            run = SimpleNamespace(check_commands=check["items"], command_kind=check["kind"], command_key=check["key"],
                                  command_exit_code=code)
            record_checks(buf, run, check["action"], outcome, command["at"])
    buf["command_failure_count"] = failures


def refresh(buf: dict, path: Path, session_id: str) -> bool:
    """Bring *buf* up to date with Codex's files. False when this Codex does not label its lines by turn."""
    files = [path, *subagent_files(path, session_id)]
    try:
        marker = [[p.name, p.stat().st_size, p.stat().st_mtime_ns] for p in files]
    except OSError:
        return bool(buf.get("codex_labelled"))
    marker.append([len(buf.get("codex_turns") or []), len(buf.get("codex_commands") or {})])
    if buf.get("codex_marker") == marker:
        return bool(buf.get("codex_labelled"))
    reading = read_turns(path, session_id, buf, buf.get("codex_commands") or {})
    if reading is None:
        return bool(buf.get("codex_labelled"))
    buf.update(codex_marker=marker, codex_labelled=True, codex_setup=reading["setup"])
    if reading["usage"] is not None:
        buf["transcript_usage"] = reading["usage"]
        buf["codex_counted_until"] = reading["until"]
    _settle_commands(buf, reading["exits"])
    return True


__all__ = ["APPROVAL_POLICIES", "SANDBOX_MODES", "STOP_HOLD_SECONDS", "arrived_late", "carry_on", "late_commit", "note_command", "note_turn", "own_turn", "read_turns", "refresh", "stored", "subagent_files"]
