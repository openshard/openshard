"""Token usage for cloud Claude sessions that name no transcript.

A Claude project thread runs hooks with an empty ``transcript_path``, so the
reader in ``claude_transcript_usage`` has nothing to read. Claude Code can
still report each API request itself, through its OpenTelemetry log export
(``CLAUDE_CODE_ENABLE_TELEMETRY=1``, ``OTEL_LOGS_EXPORTER=otlp``,
``OTEL_EXPORTER_OTLP_PROTOCOL=http/json``,
``OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318``). The capture service
listens there, on a cloud machine only, and nothing it hears leaves the
machine from here.

Kept: per request, the time, model, request id, token counts and whether it was
fast mode or a subagent's. Everything else in the export (account ids, email,
prompts, tool details) is dropped unread. The requests are written, one file
per session, in the shape of a transcript's usage records, so the turn window,
de-duplication and list-rate pricing are the transcript reader's own.

Nothing lost is counted as complete. Claude Code numbers every event it
exports from 0, so a missing number is a missing delivery (a listener that
started late, for one), and a turn is only whole once the report that its
``Stop`` hook finished has arrived. A turn that touches a gap keeps its tokens as
a lower bound and gets no price.
"""

from __future__ import annotations

import json
import os
import re
import stat
import threading
import time
from collections.abc import Iterable, Mapping
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from openshard.adapters import capture_auth
from openshard.adapters.capture_agents import AGENT_CLAUDE_CODE
from openshard.adapters.claude_transcript_usage import _parse_utc, _valid_transcript_path
from openshard.adapters.otlp_logs import MAX_REQUEST_BYTES, LogRecord, OtlpDecodeError, decode_logs

SOURCE = "claude_code_telemetry"
REASON_INCOMPLETE = "telemetry_incomplete"
TOKENS_SOURCES = ("transcript", SOURCE)  # where a Receipt's session totals can come from
PORT_ENV = "OPENSHARD_CLAUDE_USAGE_PORT"  # another port, or 0 to never listen
DEFAULT_PORT = 4318
# Claude Code exports its logs every 5 seconds: a turn's last request arrives after its Stop.
STOP_HOLD_SECONDS = 8.0

_BIND_RETRY_SECONDS = 1.0
_DIRNAME = "claude-usage"
_MAX_FILE_BYTES = 32 * 1024 * 1024
_MAX_AGE_SECONDS = 7 * 24 * 3600
_SESSION_ID = re.compile(r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_LEAD_SOURCES = frozenset({"repl_main_thread", "sdk"})
_DELIVERY = '{"type": "delivery"'
_LOCK = threading.Lock()


def usage_path(session_id: object, env: Mapping[str, str] | None = None) -> Path | None:
    """Where this session's reported usage is kept, or None for an id Claude Code does not mint."""
    from openshard.util.home import openshard_home

    if not isinstance(session_id, str) or not _SESSION_ID.match(session_id):
        return None
    return Path(openshard_home(dict(env) if env is not None else None)) / _DIRNAME / f"{session_id}.jsonl"


def reports(session_id: object, agent: str) -> bool:
    """Whether this session's own usage reports have reached this machine's listener."""
    path = usage_path(session_id) if agent == AGENT_CLAUDE_CODE else None
    return path is not None and path.is_file()


def locate(buf: Mapping[str, Any], agent: str) -> str | None:
    """The file to read this session's usage from: its transcript, else what Claude Code reported here."""
    session_id = buf.get("session_id")
    raw = _valid_transcript_path(buf.get("transcript_path"), session_id, agent=agent)
    return raw or (str(usage_path(session_id)) if reports(session_id, agent) else None)


# ---------------------------------------------------------------------------
# Writing what arrives
# ---------------------------------------------------------------------------


def _number(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _usage_line(attributes: Mapping[str, Any], fallback_id: str) -> dict:
    """One ``api_request`` event as a transcript usage record. A missing count stays missing."""
    ids = (attributes.get("request_id"), attributes.get("client_request_id"), fallback_id)
    request_id = next(i for i in ids if isinstance(i, str) and _REQUEST_ID.match(i))
    usage: dict[str, Any] = {
        "input_tokens": _number(attributes.get("input_tokens")),
        "output_tokens": _number(attributes.get("output_tokens")),
        "cache_read_input_tokens": _number(attributes.get("cache_read_tokens")),
        "cache_creation_input_tokens": _number(attributes.get("cache_creation_tokens")),
        "speed": "fast" if attributes.get("speed") == "fast" else "standard",
    }
    five, one = _number(attributes.get("cache_creation_5m_tokens")), _number(attributes.get("cache_creation_1h_tokens"))
    if five is not None and one is not None:
        usage["cache_creation"] = {"ephemeral_5m_input_tokens": five, "ephemeral_1h_input_tokens": one}
    model = attributes.get("model")
    return {
        "type": "assistant", "timestamp": attributes.get("event.timestamp"),
        "isSidechain": attributes.get("query_source") not in _LEAD_SOURCES,
        "message": {"id": request_id, "model": model if isinstance(model, str) else None, "usage": usage},
    }


def _session_lines(events: list[tuple[int, str, Mapping[str, Any]]]) -> list[dict]:
    """The usage records in one delivery, then which event numbers and times each unbroken run covered."""
    lines: list[dict] = []
    runs: list[dict] = []
    for number, at, attributes in sorted(events, key=lambda e: (e[1], e[0])):
        name = attributes.get("event.name")
        if name == "api_request":
            lines.append(_usage_line(attributes, f"event-{number}-{re.sub('[^0-9]', '', at)}"))
        if not runs or number != runs[-1]["last"] + 1:
            runs.append({"type": "delivery", "first": number, "last": number, "from": at, "to": at})
        runs[-1].update(last=number, to=at)
        if name == "hook_execution_complete" and attributes.get("hook_event") == "Stop":
            runs[-1]["stop"] = at
    return lines + runs


def record(records: Iterable[LogRecord], env: Mapping[str, str] | None = None) -> int:
    """Keep the usage in one delivery. Returns how many sessions it was for."""
    sessions: dict[Path, list[tuple[int, str, Mapping[str, Any]]]] = {}
    for item in records:
        attributes = item.attributes
        path = usage_path(attributes.get("session.id"), env)
        number, at = _number(attributes.get("event.sequence")), attributes.get("event.timestamp")
        if path is None or number is None or not isinstance(at, str) or _parse_utc(at) is None:
            continue
        sessions.setdefault(path, []).append((number, at, attributes))
    for path, events in sessions.items():
        text = "".join(json.dumps(line) + "\n" for line in _session_lines(events))
        with _LOCK:
            _append(path, text)
    return len(sessions)


def _append(path: Path, text: str) -> None:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        _prune(path.parent)
    elif path.stat().st_size + len(text) > _MAX_FILE_BYTES:
        return  # the missing numbers mark every later turn as incomplete
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _prune(directory: Path) -> None:
    cutoff = time.time() - _MAX_AGE_SECONDS
    try:
        for entry in directory.glob("*.jsonl"):
            if entry.stat().st_mtime < cutoff:
                entry.unlink(missing_ok=True)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Reading: is the window whole?
# ---------------------------------------------------------------------------


def _runs(path: Path) -> list[tuple[datetime, datetime, dict]]:
    out = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.startswith(_DELIVERY):
                continue
            run = json.loads(line)
            start, end = _parse_utc(run["from"]), _parse_utc(run["to"])
            if start is not None and end is not None:
                out.append((start, end, run))
    return sorted(out, key=lambda r: (r[0], r[2]["first"]))


def _whole(path: Path, since: datetime | None, until: datetime | None, buf: Mapping[str, Any]) -> bool:
    """True when no report is missing between *since* and *until*, and a finished turn's last one arrived."""
    runs = _runs(path)
    if (closed := _parse_utc(buf.get("last_stop_at"))) is not None:
        stops = [at for *_, run in runs if (at := _parse_utc(run.get("stop"))) is not None and at >= closed]
        if not stops:
            return False
        until = min(stops)  # the turn's requests all came before its Stop hook finished
    elif buf.get("ended") and (active := _parse_utc(buf.get("last_activity_at"))) is not None:
        if not any(end >= active for _, end, _ in runs):
            return False
    last: int | None = None
    seen_to: datetime | None = None
    for start, end, run in runs:
        if last is not None and seen_to is not None and run["last"] <= last and end <= seen_to:
            continue  # the same delivery, sent again
        follows = run["first"] == 0 or (last is not None and run["first"] == last + 1)
        if not follows and (since is None or start > since) and (until is None or seen_to is None or seen_to < until):
            return False
        last, seen_to = run["last"], end
    return True


def finish(usage: dict | None, raw: str, buf: Mapping[str, Any], since: object, until: object) -> dict | None:
    """*usage* as read from *raw*; from Claude Code's reports, say so and whether any are missing."""
    if usage is None or Path(raw).parent.name != _DIRNAME:
        return usage
    usage["source"] = SOURCE
    if not _whole(Path(raw), _parse_utc(since), _parse_utc(until), buf):
        usage.update(complete=False, incomplete_reason=REASON_INCOMPLETE)
    return usage


def incomplete_note(reason: str) -> str:
    """Why token totals are only a lower bound, for the Receipt's summary."""
    return {"malformed_runtime_counter": "runtime counters malformed",
            REASON_INCOMPLETE: "some usage reports did not arrive"}.get(reason, "transcript files capped")


# ---------------------------------------------------------------------------
# Listening
# ---------------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    server: _Listener  # type: ignore[assignment]
    timeout = 10

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - stdlib signature
        pass

    def _send(self, status: int) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def do_POST(self) -> None:  # noqa: N802 - stdlib naming
        if capture_auth.has_browser_headers(self.headers):
            return self._send(403)
        length = self.headers.get("Content-Length") or ""
        if not length.isdigit() or int(length) > MAX_REQUEST_BYTES:
            return self._send(413)
        body = self.rfile.read(int(length))
        if self.path != "/v1/logs":
            return self._send(200)  # metrics and traces repeat what the logs say
        try:
            record(decode_logs(body, self.headers.get("Content-Type")), self.server.env)
        except (OtlpDecodeError, UnicodeDecodeError):
            return self._send(400)
        except OSError:
            return self._send(503)  # Claude Code sends it again
        return self._send(200)


class _Listener(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, env: Mapping[str, str]) -> None:
        self.env = env
        super().__init__(("127.0.0.1", port), _Handler)


def _port(env: Mapping[str, str]) -> int | None:
    """The port to listen on, or None: only a cloud machine is asked to, never a person's own."""
    if str(env.get("CLAUDE_CODE_REMOTE") or "").lower() not in {"1", "true", "yes"}:
        return None
    raw = str(env.get(PORT_ENV) or DEFAULT_PORT).strip()
    port = int(raw) if raw.isdigit() else 0
    return port if 0 < port < 65536 else None


def listen(env: Mapping[str, str], stop: threading.Event) -> threading.Thread | None:
    """Listen for Claude Code's usage reports until *stop* is set. None when this machine is not asked to.

    A taken port is tried again: a service that is just stopping frees it in a moment. While another
    collector keeps it, Receipts say their usage is unknown.
    """
    port = _port(env)
    if port is None:
        return None

    def _serve() -> None:
        while not stop.is_set():
            try:
                server = _Listener(port, env)
            except OSError:
                stop.wait(_BIND_RETRY_SECONDS)
                continue
            threading.Thread(target=server.serve_forever, name="openshard-claude-usage-http", daemon=True).start()
            stop.wait()
            server.shutdown()
            server.server_close()

    thread = threading.Thread(target=_serve, name="openshard-claude-usage", daemon=True)
    thread.start()
    return thread


__all__ = ["REASON_INCOMPLETE", "SOURCE", "STOP_HOLD_SECONDS", "finish", "listen", "locate", "record", "reports",
           "usage_path"]
