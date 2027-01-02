"""Thin client for the local Claude Code capture service.

This module is what the two *command-form* Claude Code entrypoints run
(``openshard hooks claude`` for ``SessionStart``, and the ``statusLine``
command ``openshard hooks claude-status``). Both are spawned as a fresh
Python process by Claude Code, so everything here is written to import as
little as possible: ``json``, ``os``, ``socket``, ``sys``, ``time`` and
nothing from :mod:`openshard` unless the service is unreachable and the
synchronous fallback (:mod:`openshard.adapters.claude_hooks`) is needed.

Responsibilities
----------------
* Find the service: the state file the service writes on start
  (``<capture home>/claude-capture.json``, see :func:`capture_home`) names
  its port; without one the default port is tried.
* Forward a payload with a hand-rolled loopback HTTP POST (``http.client``
  alone costs more to import than the whole request takes).
* Start the service when it is not running (``ensure_service``): a
  detached, log-to-file child of the *same* interpreter, then wait briefly
  for its health endpoint. Idempotent: a concurrent start that loses the
  port race simply exits, so two hooks racing never leave two services.
* Fall back to in-process handling when the service cannot be reached, so
  capture still works (more slowly) if the service cannot start at all.

Environment knobs (all optional, none required for normal use):

* ``OPENSHARD_HOME`` -- where the state file / log live (default
  ``~/.openshard``). Tests point this at a temp dir.
* ``OPENSHARD_CAPTURE_DISABLE=1`` -- never contact or start the service;
  handle everything in-process, as before the capture service existed. This is a full
  kill switch: no socket is opened at all.
* ``OPENSHARD_CAPTURE_NO_SPAWN=1`` -- contact the service if it is
  running, but never start one (tests; CI).
* ``OPENSHARD_CAPTURE_PORT=N`` -- pin the service port (both what the
  service binds and what clients/installers use) instead of the default
  range.

Spawn coordination
-------------------
Every hook (and the status line, which can fire far more often than any
hook) independently asks "is a service running?" and, if not, tries to
start one. Without coordination that is a spawn storm: several concurrent
hooks each launch their own ``capture serve`` child. Two mechanisms bound
this, both scoped to *this* module only (no dependency on the history
stack):

* A cross-process file lock (``claude-capture.startlock``, a minimal
  reimplementation of the same sidecar-lock technique
  ``history/jsonl_store`` uses, kept local here so importing this module
  never pulls in the history stack) serializes the check-then-spawn
  sequence: whoever holds it is the only process allowed to actually spawn;
  everyone else re-checks health once the lock is available (or once their
  own bounded wait for it expires) and never spawns a second time.
* A short fixed cooldown (``claude-capture.backoff.json``) recorded after a
  spawn attempt that never became healthy stops the *next* caller from
  immediately trying again. It is intentionally simple (a fixed window, not
  exponential backoff) -- this is storm prevention, not a retry policy.

Every wait in this module is bounded; nothing here retries in a loop
across multiple attempts within one call.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

from openshard.adapters import capture_auth as _auth
from openshard.adapters.agent_env import agent_environment, format_agent_env
from openshard.history.correlation import launch_correlation
from openshard.history.task_identity import launch_task_id
from openshard.util.home import openshard_home
from openshard.util.trouble import note_trouble

DEFAULT_PORT = 47811
PORT_RANGE = 10  # DEFAULT_PORT .. DEFAULT_PORT + PORT_RANGE - 1 are tried on conflict
STATE_FILENAME = "claude-capture.json"
REPOS_FILENAME = "claude-capture-repos.json"  # see remembered_repos
LOG_FILENAME = "claude-capture.log"
START_LOCK_FILENAME = "claude-capture.startlock"
BACKOFF_FILENAME = "claude-capture.backoff.json"
SERVICE_NAME = "openshard-claude-capture"
HOOK_PATH = "/hooks/claude"
STATUS_PATH = "/status/claude"
# The same service, one receiver path per agent. The path is the only
# thing that tells the service which translator to run.
CODEX_HOOK_PATH = "/hooks/codex"
OPENCODE_HOOK_PATH = "/hooks/opencode"
CURSOR_HOOK_PATH = "/hooks/cursor"
ANTIGRAVITY_HOOK_PATH = "/hooks/antigravity"
GROK_BUILD_HOOK_PATH = "/hooks/grok-build"
HERMES_HOOK_PATH = "/hooks/hermes"
AGENT_HOOK_PATHS: dict[str, str] = {
    "claude_code": HOOK_PATH,
    "codex": CODEX_HOOK_PATH,
    "opencode": OPENCODE_HOOK_PATH,
    "cursor": CURSOR_HOOK_PATH,
    "antigravity": ANTIGRAVITY_HOOK_PATH,
    "grok_build": GROK_BUILD_HOOK_PATH,
    "hermes": HERMES_HOOK_PATH,
    "goose": "/hooks/goose",
    "deep_agents": "/hooks/deep-agents",
    "pi": "/hooks/pi",
    "devin": "/hooks/devin",
    "droid": "/hooks/droid",
    "muse_code": "/hooks/muse-code",
}
# Cursor reads a hook's stdout as a *decision*. This is the one Cursor event
# Openshard subscribes to that is blocking, and the only reply it ever
# needs: always continue. Every other subscribed Cursor event is
# observe-only, where an empty object is the documented "no decision".
CURSOR_PROMPT_EVENT = "beforeSubmitPrompt"
CURSOR_ALLOW_RESPONSE = '{"continue": true}'
CURSOR_EMPTY_RESPONSE = "{}"
# Antigravity parses every hook reply as a typed message: ``Stop`` needs a
# decision (an empty object is rejected and can stall the stop), and
# ``PreToolUse`` -- never installed by Openshard, answered only defensively
# -- denies the tool on anything but a decision. ``stop`` / ``allow`` are
# the answers that change nothing; every other event takes ``{}``.
ANTIGRAVITY_STOP_RESPONSE = '{"decision": "stop"}'
ANTIGRAVITY_ALLOW_RESPONSE = '{"decision": "allow"}'
ANTIGRAVITY_EMPTY_RESPONSE = "{}"
# Grok Build discards stdout on every event except ``Stop`` (parsed as an
# optional decision / additionalContext) and ``PreToolUse`` (an optional
# allow/deny decision). Openshard only observes, so the one reply it ever
# writes is an empty object: no decision, no injected context. It never
# exits 2 (Grok's deny code) and installs no ``PreToolUse`` hook.
GROK_BUILD_EMPTY_RESPONSE = "{}"
# Hermes reads a shell hook's stdout as an optional directive; the empty
# object is its documented no-op, and it is the only reply Openshard ever
# gives (observation only: no block, no modify, no injected context).
HERMES_EMPTY_RESPONSE = "{}"
HEALTH_PATH = "/health"
SHUTDOWN_PATH = "/shutdown"
PROJECT_DIR_HEADER = "X-OpenShard-Project-Dir"
# Behaviours a service advertises on ``/health`` (``features``) so a client can
# tell what the running service -- possibly an older version -- will do.
# ``capability_root_fallback``: a repository capability refused for the root
# the payload's ``cwd`` resolves to is checked against the project it was
# issued for (the session's root, a worktree's main checkout, recent
# repositories), so HTTP hooks keep recording after the session leaves its
# project root. Without it the async watchdog must forward those events.
CAPABILITY_ROOT_FALLBACK = "capability_root_fallback"
SERVICE_FEATURES: tuple[str, ...] = (CAPABILITY_ROOT_FALLBACK,)
# Declared launch context (``OPENSHARD_TASK_ID``), forwarded on its own header
# -- never inside the agent's payload, which is untrusted for this. Claude
# Code's HTTP hooks fill it from ``$OPENSHARD_TASK_ID`` (allowedEnvVars); the
# command clients validate the environment value and send it themselves.
TASK_ID_HEADER = "X-OpenShard-Task-Id"
CORRELATION_HEADER = "X-OpenShard-Correlation"
# Where Claude Code runs (provider + surface), derived by this client from
# the environment Claude Code gave the hook process -- the capture service
# does not share it. ``claude_hooks.format_agent_env`` / ``parse_agent_env``.
AGENT_ENV_HEADER = "X-OpenShard-Agent-Env"

_CONNECT_TIMEOUT = 0.25  # loopback connect; refused/absent is instant, a hang must not stall a hook
_REQUEST_TIMEOUT = 5.0
_START_WAIT_SECONDS = 6.0
_START_POLL_SECONDS = 0.05
_LOCK_ACQUIRE_TIMEOUT = 8.0  # ensure_service: worth a real wait, still bounded
_LOCK_POLL_SECONDS = 0.05
_SPAWN_COOLDOWN_SECONDS = 5.0  # fixed window after a failed start before trying again
_STATUS_LOCK_TIMEOUT = 0.5  # maybe_spawn_service: the status line must not block long
_STATUS_SPAWN_WAIT_SECONDS = 1.0


def capture_home(env: dict | os._Environ | None = None) -> str:
    """The capture service's home: the user-global Openshard home directory."""
    return openshard_home(env)


def state_path(env: dict | os._Environ | None = None) -> str:
    return os.path.join(capture_home(env), STATE_FILENAME)


def remembered_repos(previous: dict, env: dict | os._Environ | None = None) -> list[str]:
    """The repositories a starting service should still recognise (most recent first).

    A clean stop removes the state file, and with it the only record of which
    projects the service captured for. A restarted service then could not
    place an HTTP hook from a session working outside its project root (a
    linked worktree, another checkout), and refused it with 401 until a
    command hook re-taught it -- losing that event for good. The service also
    keeps the list in ``REPOS_FILENAME``, which a stop leaves alone.
    """
    repos = [r for r in previous.get("recent_repos", []) or [] if isinstance(r, str)]
    if repos:
        return repos
    try:
        with open(os.path.join(capture_home(env), REPOS_FILENAME), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    raw = data.get("recent_repos") if isinstance(data, dict) else None
    return [r for r in raw or [] if isinstance(r, str)]


_REPLACE_LOCK = threading.Lock()


def replace_with_retry(tmp: Path, path: Path, attempts: int = 5) -> None:
    """``os.replace``, one at a time in this process, retried while another process has *path* open.

    Windows refuses a replace onto a file that another replace or a reader
    holds; within the service the lock removes the first case entirely, and
    the bounded retry covers a reader in another process.
    """
    with _REPLACE_LOCK:
        for attempt in range(attempts):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == attempts - 1:
                    tmp.unlink(missing_ok=True)
                    raise
                time.sleep(0.02 * (attempt + 1))


def log_path(env: dict | os._Environ | None = None) -> str:
    return os.path.join(capture_home(env), LOG_FILENAME)


def _start_lock_path(env: dict | os._Environ | None) -> str:
    return os.path.join(capture_home(env), START_LOCK_FILENAME)


def _backoff_path(env: dict | os._Environ | None) -> str:
    return os.path.join(capture_home(env), BACKOFF_FILENAME)


def read_state(env: dict | os._Environ | None = None) -> dict | None:
    """The service's state file as a dict, or None when absent/unreadable."""
    try:
        with open(state_path(env), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def pinned_port(env: dict | os._Environ | None = None) -> int | None:
    """``OPENSHARD_CAPTURE_PORT`` as an int, or None when unset/invalid."""
    env = os.environ if env is None else env
    raw = env.get("OPENSHARD_CAPTURE_PORT")
    if isinstance(raw, str) and raw.strip().isdigit():
        port = int(raw.strip())
        if 0 < port < 65536:
            return port
    return None


def disabled(env: dict | os._Environ | None = None) -> bool:
    env = os.environ if env is None else env
    return bool(env.get("OPENSHARD_CAPTURE_DISABLE"))


def resolve_port(env: dict | os._Environ | None = None) -> int:
    """Port the service is expected on: the pinned one, else the state file's, else the default."""
    pinned = pinned_port(env)
    if pinned is not None:
        return pinned
    state = read_state(env)
    port = state.get("port") if state else None
    if isinstance(port, int) and 0 < port < 65536:
        return port
    return DEFAULT_PORT


# ---------------------------------------------------------------------------
# Minimal loopback HTTP
# ---------------------------------------------------------------------------


def _request(
    method: str,
    port: int,
    path: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    *,
    timeout: float = _REQUEST_TIMEOUT,
) -> tuple[int, bytes] | None:
    """One HTTP/1.0 request to 127.0.0.1:*port*. Returns (status, body) or None on any failure."""
    if disabled():
        return None
    lines = [f"{method} {path} HTTP/1.0", "Host: 127.0.0.1", "Connection: close"]
    for key, value in (headers or {}).items():
        safe = str(value).replace("\r", "").replace("\n", "")
        lines.append(f"{key}: {safe}")
    if body is not None:
        lines.append("Content-Type: application/json")
        lines.append(f"Content-Length: {len(body)}")
    head = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii", "replace")
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=_CONNECT_TIMEOUT) as sock:
            sock.settimeout(timeout)
            sock.sendall(head + (body or b""))
            chunks: list[bytes] = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
    except (OSError, ValueError):
        return None
    raw = b"".join(chunks)
    header_end = raw.find(b"\r\n\r\n")
    if header_end < 0:
        return None
    status_line = raw[:header_end].split(b"\r\n", 1)[0]
    parts = status_line.split()
    if len(parts) < 2 or not parts[1].isdigit():
        return None
    return int(parts[1]), raw[header_end + 4:]


def health(
    port: int,
    *,
    timeout: float = 1.0,
    env: dict | os._Environ | None = None,
    credential: bool = False,
) -> dict | None:
    """The service's health document if an Openshard capture service answers on *port*.

    With *credential*, this home's capture token is presented on the
    request and the document says whether the service accepts it
    (``credential``: ``accepted`` / ``refused``; absent from a service too
    old to answer). No token is created here (read-only callers such as
    ``doctor`` rely on that); without one there is nothing to compare and
    the document comes back as without the flag. See :func:`service_is_ours`.
    """
    headers: dict[str, str] | None = None
    if credential:
        token = _auth.load_token(env)
        if token:
            headers = {_auth.TOKEN_HEADER: token}
    result = _request("GET", port, HEALTH_PATH, headers=headers, timeout=timeout)
    if result is None or result[0] != 200:
        return None
    try:
        data = json.loads(result[1].decode("utf-8"))
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("service") != SERVICE_NAME:
        return None
    return data


def service_is_ours(doc: dict | None, env: dict | os._Environ | None = None) -> bool | None:
    """Whether the service that answered a credential-carrying :func:`health` call is this installation's.

    ``True``: it accepts this home's capture token (``credential`` =
    ``accepted``), so the hooks and plugin files written for it will be
    accepted too. ``False``: it refused the token -- an Openshard service
    started from another ``OPENSHARD_HOME`` or user account holds the port
    and would refuse every event of ours (``401``) while looking perfectly
    healthy, so it must never be adopted. A service older than that field
    is ours only when this home's state file names its ``instance_id`` (the
    file a service writes into its own home when it starts); otherwise the
    answer is ``None``: nothing proves it shares our token, and it is not
    adopted either.
    """
    if not isinstance(doc, dict):
        return None
    answer = doc.get("credential")
    if answer == "accepted":
        return True
    if answer == "refused":
        return False
    state = read_state(env)
    instance = doc.get("instance_id")
    if state and isinstance(instance, str) and instance and state.get("instance_id") == instance:
        return True
    return None


def _usable_service(port: int, env: dict | os._Environ | None) -> bool:
    """An Openshard service answers on *port* and is provably this installation's."""
    return service_is_ours(health(port, env=env, credential=True), env) is True


def _installed_version() -> str | None:
    try:
        import openshard

        version = str(openshard.__version__)
    except Exception:
        return None
    return version if version and version != "unknown" else None


_BUILD_CACHE: list[str | None] = []


def installed_build() -> str | None:
    """Content identity of the installed package, or None when it cannot be read.

    The version string alone cannot tell two installs apart between releases
    (``pip install git+...`` of main reports the last released version), so
    this is a digest of the install's ``RECORD``, which lists every installed
    file with its hash: any change to the installed code changes it. An
    editable install's RECORD lists only its path hook, so edits there do
    not change it. Read once per process.
    """
    if not _BUILD_CACHE:
        build: str | None = None
        try:
            import hashlib
            from importlib.metadata import PackageNotFoundError, distribution

            record = distribution("openshard").read_text("RECORD")
            build = hashlib.sha256(record.encode("utf-8")).hexdigest()[:12] if record else None
        except (ImportError, PackageNotFoundError, OSError, ValueError):
            build = None
        _BUILD_CACHE.append(build)
    return _BUILD_CACHE[0]


def service_version_stale(doc: dict | None) -> bool:
    """Whether the service that answered :func:`health` runs different Openshard code than this client.

    A service keeps the code it was started with; after an upgrade (``pipx
    upgrade openshard``) the old one goes on folding every session until
    it idles out (hours), so fixes and new evidence in the upgrade silently
    do not apply. ``True`` when both versions are known and differ, or when
    they match but the builds (:func:`installed_build`) are both known and
    differ, or when the service sends no ``build`` field at all: every
    service from this code sends one (possibly null), so its absence proves
    the service predates this client. An unknown version or build on either
    side is never called stale.
    """
    if not isinstance(doc, dict):
        return False
    theirs = doc.get("version")
    ours = _installed_version()
    if not isinstance(theirs, str) or not theirs or theirs == "unknown" or ours is None:
        return False
    if theirs != ours:
        return True
    if "build" not in doc:
        return True
    their_build, our_build = doc.get("build"), installed_build()
    return isinstance(their_build, str) and our_build is not None and their_build != our_build


def _replace_if_stale(port: int, env: dict | os._Environ, *, wait_seconds: float = 5.0) -> bool:
    """Ask a service of ours that runs another Openshard version to drain and exit. True when it is gone.

    Only a service that is provably ours is touched (another installation's
    service is never ours to stop). The caller then starts this version's
    service through the usual spawn path; hooks that arrive in between fall
    back to the command client and the in-process fold, as for any restart.
    """
    doc = health(port, env=env, credential=True)
    if doc is None or service_is_ours(doc, env) is not True or not service_version_stale(doc):
        return False
    return request_shutdown(env, wait_seconds=wait_seconds)


def _auth_headers(env: dict | os._Environ | None, project_dir: str | None) -> dict[str, str]:
    """Request headers for an authenticated POST: the project dir (when known)
    and the capture token (created on first use; see ``capture_auth``)."""
    headers: dict[str, str] = {}
    if project_dir:
        headers[PROJECT_DIR_HEADER] = project_dir
    token = _auth.load_token(env) or _auth.ensure_token(env)
    if token:
        headers[_auth.TOKEN_HEADER] = token
    return headers


def post_hook(
    port: int,
    raw: bytes,
    *,
    project_dir: str | None = None,
    event_override: str | None = None,
    hook_path: str = HOOK_PATH,
    env: dict | os._Environ | None = None,
    task_id: str | None = None,
    agent_env: str | None = None,
) -> bool:
    """POST one raw hook payload. True when the service accepted (durably queued) it.

    *hook_path* selects the agent receiver (``HOOK_PATH`` for Claude Code,
    ``CODEX_HOOK_PATH`` / ``OPENCODE_HOOK_PATH`` for the others). The capture
    token is presented automatically (v0.4.4); *env* says where it lives.
    *task_id*, when given, must already be a validated declared task id; it
    travels in ``TASK_ID_HEADER``, never in the body.
    """
    path = hook_path
    if event_override:
        safe = "".join(ch for ch in event_override if ch.isalnum())
        path = f"{hook_path}?event={safe}"
    headers = _auth_headers(env, project_dir)
    if task_id:
        headers[TASK_ID_HEADER] = task_id
    context = launch_correlation(env)
    if context:
        headers[CORRELATION_HEADER] = json.dumps(context, separators=(",", ":"))
    if agent_env:
        headers[AGENT_ENV_HEADER] = agent_env
    result = _request("POST", port, path, raw, headers)
    return result is not None and result[0] == 200


def post_status(
    port: int, raw: bytes, *, project_dir: str | None = None, env: dict | os._Environ | None = None
) -> bool:
    result = _request("POST", port, STATUS_PATH, raw, _auth_headers(env, project_dir))
    return result is not None and result[0] == 200


# ---------------------------------------------------------------------------
# Spawn coordination: cross-process lock + cooldown (see module docstring)
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _start_lock(env: dict | os._Environ | None, *, timeout: float):
    """Cross-process mutual exclusion around "check health, then maybe spawn".

    Yields ``True`` if the lock was acquired within *timeout* seconds,
    ``False`` otherwise -- a caller that gets ``False`` must not spawn (someone
    else owns the decision right now); it may re-check health once and stop.
    Self-contained (no import of ``openshard.history.jsonl_store``): this
    module stays minimal-import (see module docstring), and reimplementing
    ~20 lines of the same sidecar-lock technique here is cheaper than pulling
    in the history stack just to avoid a spawn race. Never raises.
    """
    path = _start_lock_path(env)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fh = open(path, "a+")
    except OSError:
        yield False
        return
    acquired = False
    try:
        deadline = time.monotonic() + max(0.0, timeout)
        if sys.platform == "win32":
            import msvcrt

            try:
                if os.fstat(fh.fileno()).st_size < 1:
                    fh.write("\0")
                    fh.flush()
            except OSError:
                pass
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(_LOCK_POLL_SECONDS)
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(_LOCK_POLL_SECONDS)
        yield acquired
    finally:
        try:
            if acquired:
                if sys.platform == "win32":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            fh.close()


def _read_backoff(env: dict | os._Environ | None) -> dict | None:
    try:
        with open(_backoff_path(env), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _in_cooldown(env: dict | os._Environ | None) -> bool:
    """True when a spawn attempt failed too recently to try again yet."""
    data = _read_backoff(env)
    if not data:
        return False
    failed_at = data.get("failed_at")
    if not isinstance(failed_at, (int, float)):
        return False
    return (time.time() - failed_at) < _SPAWN_COOLDOWN_SECONDS


def _record_spawn_failure(env: dict | os._Environ | None) -> None:
    try:
        os.makedirs(capture_home(env), exist_ok=True)
        with open(_backoff_path(env), "w", encoding="utf-8") as fh:
            json.dump({"failed_at": time.time()}, fh)
    except OSError:
        pass


def _clear_backoff(env: dict | os._Environ | None) -> None:
    try:
        os.unlink(_backoff_path(env))
    except OSError:
        pass


def _spawn_once_and_wait(env: dict | os._Environ, *, wait_seconds: float) -> tuple[int | None, str]:
    """Spawn exactly once (respecting cooldown) and wait up to *wait_seconds*.

    Caller must already hold ``_start_lock``. Returns ``(port, state)`` with
    state in ``running`` (someone finished just before we spawned) /
    ``started`` / ``unavailable``. Never spawns more than once per call, and
    never retries after a failure within this call -- see
    ``_SPAWN_COOLDOWN_SECONDS`` for the *cross-call* throttle instead.
    """
    port = resolve_port(env)
    if _usable_service(port, env):
        return port, "running"
    if _in_cooldown(env):
        return None, "unavailable"
    if spawn_service(env) is None:
        _record_spawn_failure(env)
        return None, "unavailable"
    deadline = time.monotonic() + max(0.0, wait_seconds)
    while True:
        # Until our child publishes its state file, resolve_port may still
        # name a port another installation's service answers on; only a
        # service that takes our token counts as the one we started.
        port = resolve_port(env)
        if _usable_service(port, env):
            _clear_backoff(env)
            return port, "started"
        if time.monotonic() >= deadline:
            _record_spawn_failure(env)
            return None, "unavailable"
        time.sleep(_START_POLL_SECONDS)


# ---------------------------------------------------------------------------
# Lifecycle: start / ensure / stop
# ---------------------------------------------------------------------------


def spawn_service(env: dict | os._Environ | None = None) -> int | None:
    """Start a detached capture service with this interpreter. Returns its pid, or None.

    The child gets no inherited stdio (a sync hook's stdout pipe must close
    when the hook exits, or Claude Code keeps waiting), logs to
    ``<capture home>/claude-capture.log`` (truncated per start, so it stays
    bounded), and is put in its own session / process group so it outlives
    the hook that started it.
    """
    import subprocess

    env = os.environ if env is None else env
    home = capture_home(env)
    try:
        os.makedirs(home, exist_ok=True)
    except OSError:
        return None
    argv = [sys.executable, "-m", "openshard.cli.entrypoint", "capture", "serve"]
    child_env = dict(env)
    child_env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        log_fh = open(log_path(env), "w", encoding="utf-8")
    except OSError:
        log_fh = None
    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": log_fh if log_fh is not None else subprocess.DEVNULL,
        "stderr": subprocess.STDOUT if log_fh is not None else subprocess.DEVNULL,
        "cwd": home,
        "env": child_env,
        "close_fds": True,
    }
    if sys.platform == "win32":
        # CREATE_NO_WINDOW rather than DETACHED_PROCESS: with a venv launcher
        # in the chain (launcher -> real python) a detached child ends up
        # allocating a *visible* console for the interpreter; a hidden one
        # is inherited instead, and the service then drops it entirely
        # (FreeConsole) so no console control event can ever reach it.
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(argv, **kwargs)
    except Exception:
        return None
    finally:
        if log_fh is not None:
            try:
                log_fh.close()
            except OSError:
                pass
    return proc.pid


def ensure_service(
    env: dict | os._Environ | None = None,
    *,
    wait_seconds: float = _START_WAIT_SECONDS,
) -> tuple[int | None, str]:
    """Return ``(port, state)`` with state in ``running`` | ``started`` | ``disabled`` | ``unavailable``.

    Idempotent and race-safe: a service that is already up is left alone.
    Concurrent callers converge on exactly one spawn attempt (see module
    docstring: the ``_start_lock`` file lock), which is retried again only
    after ``_SPAWN_COOLDOWN_SECONDS`` since the last failed attempt. Every
    wait here is bounded; this never loops indefinitely. Never raises.
    """
    env = os.environ if env is None else env
    if disabled(env):
        return None, "disabled"
    # A healthy-looking Openshard service is adopted only when it takes this
    # home's capture token. One started from another OPENSHARD_HOME or user
    # account (its token differs) would answer /health and then refuse every
    # hook we configure for it, silently losing the whole session; such a
    # service is treated like any other program holding the port, and ours
    # starts on the next one (see the service's _bind).
    port = resolve_port(env)
    if _usable_service(port, env) and not _replace_if_stale(port, env):
        return port, "running"
    if pinned_port(env) is None and port != DEFAULT_PORT and _usable_service(DEFAULT_PORT, env) and not (
        _replace_if_stale(DEFAULT_PORT, env)
    ):
        return DEFAULT_PORT, "running"
    if env.get("OPENSHARD_CAPTURE_NO_SPAWN"):
        return None, "unavailable"
    with _start_lock(env, timeout=_LOCK_ACQUIRE_TIMEOUT) as acquired:
        if not acquired:
            # Someone else is already deciding; converge on their result
            # with one more bounded look rather than racing a second spawn.
            port = resolve_port(env)
            return (port, "running") if _usable_service(port, env) else (None, "unavailable")
        return _spawn_once_and_wait(env, wait_seconds=wait_seconds)


def maybe_spawn_service(
    env: dict | os._Environ | None = None,
    *,
    wait_seconds: float = _STATUS_SPAWN_WAIT_SECONDS,
    lock_wait_seconds: float = _STATUS_LOCK_TIMEOUT,
) -> None:
    """Best-effort, storm-safe attempt to get a service running. Never blocks long, never raises.

    For callers (the status line) that must return promptly even when no
    service exists yet: unlike :func:`ensure_service`, the lock wait and the
    post-spawn health wait here are both short and fixed by design -- a
    bounded worst case of about ``lock_wait_seconds + wait_seconds`` seconds
    added to a status-line render, only on a cold start, never per ping.
    Uses the same lock and cooldown as ``ensure_service``, so a hook and the
    status line racing to start a service still converge on one spawn.
    """
    env = os.environ if env is None else env
    if disabled(env) or env.get("OPENSHARD_CAPTURE_NO_SPAWN"):
        return
    if _usable_service(resolve_port(env), env):
        return
    with _start_lock(env, timeout=lock_wait_seconds) as acquired:
        if not acquired:
            return
        _spawn_once_and_wait(env, wait_seconds=wait_seconds)


def request_shutdown(env: dict | os._Environ | None = None, *, wait_seconds: float = 5.0) -> bool:
    """Ask a running service to drain and exit. True when it is gone afterwards."""
    env = os.environ if env is None else env
    port = resolve_port(env)
    doc = health(port, env=env, credential=True)
    if doc is None:
        return True
    if service_is_ours(doc, env) is False:
        return False  # another installation's service: not ours to stop, and it would refuse anyway
    body = json.dumps({"instance_id": doc.get("instance_id")}).encode("utf-8")
    _request("POST", port, SHUTDOWN_PATH, body, _auth_headers(env, None), timeout=2.0)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if health(port, timeout=0.5) is None:
            return True
        time.sleep(0.1)
    return False


# ---------------------------------------------------------------------------
# Entrypoint helpers (what the console script runs)
# ---------------------------------------------------------------------------


def _read_all(stream: object) -> bytes:
    try:
        source = getattr(stream, "buffer", None) or stream
        reader = getattr(source, "read", None)
        raw = reader() if callable(reader) else b""
    except Exception:
        return b""
    if isinstance(raw, str):
        return raw.encode("utf-8", "replace")
    return bytes(raw) if isinstance(raw, bytes | bytearray) else b""


# Set by ``claude_user_hooks`` for a session followed across repositories: the project the service
# keeps it under. The in-process fallback handles one repository and reads CLAUDE_PROJECT_DIR.
SESSION_HOME_ENV = "OPENSHARD_SESSION_HOME"
FORWARDED = "forwarded"


def _project_dir(env: dict | os._Environ) -> str | None:
    value = env.get("CLAUDE_PROJECT_DIR")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _inline_hook(
    raw: bytes, env: dict | os._Environ, event_override: str | None, agent: str = "claude_code",
    task_id: str | None = None, agent_env: dict[str, str] | None = None,
) -> str:
    from openshard.adapters.claude_hooks import handle_hook, parse_hook_payload

    data = parse_hook_payload(raw)
    if data is None:
        return "ignored"
    outcome = handle_hook(data, env=env, event_override=event_override, agent=agent, task_id=task_id,
                          agent_env=agent_env, correlation=launch_correlation(env))
    if outcome.action == "error" or env.get("OPENSHARD_HOOK_DEBUG"):
        try:
            sys.stderr.write(f"[openshard hooks] {outcome.event or '?'}: {outcome.action} ({outcome.detail})\n")
        except Exception:
            pass
    return outcome.action


def run_hook_via_service(
    stream: object,
    *,
    env: dict | os._Environ | None = None,
    event_override: str | None = None,
    agent: str = "claude_code",
    spawn: bool = True,
) -> str:
    """Console-script body for ``openshard hooks claude`` / ``openshard hooks codex``.

    Never raises, never prints to stdout. Returns a short label of what
    happened: ``forwarded`` (the service durably queued it), or the
    synchronous outcome label when the service was unavailable and the
    payload was handled in-process. *agent* picks the receiver path and the
    in-process translator; *spawn=False* (Codex ``SessionEnd``, whose hook
    timeout is capped at a few seconds) skips starting a service and goes
    straight to the in-process fallback when none is running.
    """
    env = os.environ if env is None else env
    raw = _read_all(stream)
    return _run_hook_raw(raw, env, event_override=event_override, agent=agent, spawn=spawn)


def _run_hook_raw(
    raw: bytes,
    env: dict | os._Environ,
    *,
    event_override: str | None,
    agent: str,
    spawn: bool,
) -> str:
    """``run_hook_via_service`` on an already-read payload. Never raises."""
    if not raw.strip() or _another_agents_copy(raw, env, agent):
        return "ignored"
    hook_path = AGENT_HOOK_PATHS.get(agent, HOOK_PATH)
    claude_session_start = agent == "claude_code" and _is_claude_session_start(raw, event_override)
    # Declared launch context: validated here from the launch environment (an
    # unset/malformed value is simply "no declaration") and forwarded on its
    # own header, or handed to the in-process fold -- never read from ``raw``.
    task_id = launch_task_id(env)
    # Provider/surface/billing basis of the agent process that ran this hook, from
    # the environment it handed us (the service never sees that environment).
    agent_env = agent_environment(agent, env)
    agent_env_header = format_agent_env(agent_env)
    try:
        if not disabled(env):
            project_dir = env.get(SESSION_HOME_ENV) or _project_dir(env)
            port = resolve_port(env)
            if post_hook(port, raw, project_dir=project_dir, event_override=event_override,
                         hook_path=hook_path, env=env, task_id=task_id, agent_env=agent_env_header):
                if claude_session_start:
                    _heal_claude_hook_config(raw, env, desired_port=port)
                if spawn and _is_claude_session_start(raw, event_override) and _replace_if_stale(port, env):
                    # The event is queued and folded by the old service (it
                    # drains before exiting); this installation's service
                    # takes the rest of the session. Bounded: one drain wait.
                    ensure_service(env)
                return "forwarded"
            if spawn:
                port_after, _state = ensure_service(env)
                if port_after is not None and post_hook(
                    port_after, raw, project_dir=project_dir, event_override=event_override,
                    hook_path=hook_path, env=env, task_id=task_id, agent_env=agent_env_header,
                ):
                    if claude_session_start:
                        _heal_claude_hook_config(raw, env, desired_port=port_after)
                    return "forwarded"
    except Exception as exc:
        note_trouble("capture", exc, env)
    return _inline_hook(raw, env, event_override, agent, task_id, agent_env)


def _another_agents_copy(raw: bytes, env: dict | os._Environ, agent: str) -> bool:
    """Whether this event is one agent running another agent's hooks file. Never raises.

    Grok Build's terminal can also run ``.cursor/hooks.json`` and Devin runs
    ``.claude`` hooks, each in the other agent's document layout. Recording
    those would give one session two Receipts, or name the wrong agent.
    """
    try:
        if agent == "cursor" and env.get("GROK_HOOK_EVENT"):
            # Left alone unless this session's own Grok Build hooks are recording it.
            root = env.get("GROK_WORKSPACE_ROOT")
            return bool(root) and (Path(str(root)) / ".grok" / "hooks" / "openshard.json").is_file()
        if agent == "claude_code" and env.get("DEVIN_PROJECT_DIR"):
            data = json.loads(raw.decode("utf-8", "replace"))
            return isinstance(data, dict) and not data.get("cwd")  # Claude Code always sends its folder
    except (OSError, ValueError, RecursionError) as exc:
        note_trouble("capture", exc, env)
    return False


def _is_claude_session_start(raw: bytes, event_override: str | None) -> bool:
    if event_override:
        return event_override == "SessionStart"
    return b'"SessionStart"' in raw


def _claude_repo_root(raw: bytes, env: dict | os._Environ):
    """Resolve the repository for one Claude hook payload. Internal, never raises."""
    try:
        from openshard.adapters.claude_hooks import (
            HookPayload,
            parse_hook_payload,
            resolve_repo_root,
        )

        data = parse_hook_payload(raw)
        cwd = data.get("cwd") if isinstance(data, dict) else None
        probe = HookPayload(event="SessionStart", session_id=None, cwd=cwd if isinstance(cwd, str) else None)
        return resolve_repo_root(probe, env)
    except Exception:
        return None


def _claude_config_root(root: Path) -> Path:
    """The checkout whose ``settings.local.json`` holds this session's HTTP hooks. Never raises.

    That is *root*, except in a linked worktree with none of its own: Claude Code (2.1.211 and
    later) loads the main checkout's there.
    """
    from openshard.adapters.claude_hooks_install import installed_hook_port, load_settings
    from openshard.util.git import main_checkout_of

    settings, err = load_settings(root)
    if (err is None and installed_hook_port(settings) is not None) or not (root / ".git").is_file():
        return root
    return main_checkout_of(root) or root


def _heal_claude_hook_config(
    raw: bytes,
    env: dict | os._Environ,
    *,
    desired_port: int | None = None,
) -> None:
    """Repair stale Claude HTTP capture configuration for the next session.

    Claude snapshots hook configuration when a session starts, so a repair
    cannot change the already-running session. It still matters immediately
    for the next one. Both stale credentials and stale service ports are
    repaired; the latter is important when the capture service had to move
    within its fallback port range.
    """
    try:
        from openshard.adapters.claude_hooks_install import (
            install_claude_hooks,
            installed_hook_port,
            load_settings,
        )

        root = _claude_repo_root(raw, env)
        if root is None:
            return
        root = _claude_config_root(root)
        settings, err = load_settings(root)
        installed_port = installed_hook_port(settings) if err is None and settings is not None else None
        if installed_port is None:
            return  # hooks not installed here (or unreadable): nothing to heal
        target_port = desired_port if isinstance(desired_port, int) else resolve_port(env)
        # Always run the idempotent installer at SessionStart/recovery. Port
        # and capability may already be correct while this version's async
        # watchdog entry is still missing from an older settings snapshot.
        install_claude_hooks(repo_root=root, port=target_port, env=env)
    except Exception as exc:
        note_trouble("capture", exc, env)


def _claude_http_path_ready(
    raw: bytes, env: dict | os._Environ, service_port: int, *, service_doc: dict | None = None
) -> bool:
    """Whether the current Claude session's direct HTTP configuration is trustworthy.

    The installed port and capability must fit the project (the root
    ``CLAUDE_PROJECT_DIR`` names), and the service must be able to apply
    that capability to the request the HTTP hook actually sends. That
    request never carries the project directory -- Claude Code interpolates
    ``$CLAUDE_PROJECT_DIR`` in HTTP hook headers to an empty string, the
    variable exists only in command-hook environments -- so the service
    resolves the root from the payload's ``cwd`` alone. While the session
    works inside its project root the two agree. Once it has entered a
    linked worktree or another checkout they differ, and only a service
    that advertises ``CAPABILITY_ROOT_FALLBACK`` (*service_doc*, its
    ``/health`` answer) still accepts the event; an older service refuses
    it with 401, so the watchdog must forward this copy.
    """
    try:
        from openshard.adapters.claude_hooks_install import (
            capability_state,
            installed_hook_port,
            load_settings,
        )

        root = _claude_repo_root(raw, env)
        if root is None:
            return False
        root = _claude_config_root(root)
        settings, err = load_settings(root)
        if err or settings is None:
            return False
        if installed_hook_port(settings) != service_port or capability_state(settings, root, env=env) != "ok":
            return False
        http_root = _claude_repo_root(raw, {k: v for k, v in env.items() if k != "CLAUDE_PROJECT_DIR"})
        if http_root is None:
            return False  # the service answers 200 but records nothing for a cwd it cannot place
        if _auth.normalise_root(http_root) == _auth.normalise_root(root):
            return True
        return _service_has_feature(service_doc, CAPABILITY_ROOT_FALLBACK)
    except Exception:
        return False


def _service_has_feature(doc: dict | None, feature: str) -> bool:
    """Whether a ``/health`` document advertises *feature* (an older service lists none)."""
    if not isinstance(doc, dict):
        return False
    features = doc.get("features")
    return isinstance(features, list) and feature in features


def run_claude_watchdog(
    stream: object,
    *,
    env: dict | os._Environ | None = None,
) -> str:
    """Async safety net for Claude's direct HTTP hooks.

    Healthy case: do a bounded service/config check and exit without recording
    anything, so the direct HTTP hook remains the single source of the event.

    Recovery case: if the service is down, the configured port moved, or the
    HTTP capability is stale, forward this same event through the command
    client. That path can restart the service and, if startup still fails,
    falls back to the in-process fold. The installed HTTP config is then
    repaired for the next Claude session.

    This command is installed as ``async: true``; it is reliability work,
    never part of Claude's blocking tool path.
    """
    env = os.environ if env is None else env
    raw = _read_all(stream)
    if not raw.strip():
        return "ignored"
    try:
        port = resolve_port(env)
        doc = health(port, env=env, credential=True)
        if service_is_ours(doc, env) is True and _claude_http_path_ready(raw, env, port, service_doc=doc):
            return "healthy"
    except Exception:
        pass

    label = _run_hook_raw(raw, env, event_override=None, agent="claude_code", spawn=True)
    if label == "forwarded":
        try:
            port = resolve_port(env)
            if _usable_service(port, env):
                _heal_claude_hook_config(raw, env, desired_port=port)
        except Exception as exc:
            note_trouble("capture", exc, env)
    return label


def cursor_hook_response(raw: bytes, event_override: str | None = None) -> str:
    """The JSON ``openshard hooks cursor`` writes to stdout for one payload.

    Decided from the event name alone, *before* and regardless of whether
    the payload was captured: Openshard is observational, so its answer to
    Cursor's blocking ``beforeSubmitPrompt`` is always ``{"continue": true}``
    and to everything else the empty object. Capture succeeding, failing,
    or being disabled never changes the reply. Never raises.
    """
    event = event_override
    if not event:
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
            value = data.get("hook_event_name") if isinstance(data, dict) else None
            event = value if isinstance(value, str) else None
        except Exception:
            event = None
    return CURSOR_ALLOW_RESPONSE if event == CURSOR_PROMPT_EVENT else CURSOR_EMPTY_RESPONSE


def run_cursor_hook(
    stream: object,
    *,
    env: dict | os._Environ | None = None,
    event_override: str | None = None,
    spawn: bool = True,
) -> tuple[str, str]:
    """Console-script body for ``openshard hooks cursor``: ``(outcome label, stdout reply)``.

    The same forward-or-fold path as ``run_hook_via_service(agent="cursor")``,
    plus the decision reply Cursor requires on stdout (see
    ``cursor_hook_response``). Never raises.
    """
    env = os.environ if env is None else env
    raw = _read_all(stream)
    reply = cursor_hook_response(raw, event_override)
    try:
        label = _run_hook_raw(raw, env, event_override=event_override, agent="cursor", spawn=spawn)
    except Exception as exc:
        # The reply is owed to Cursor whatever capture did; the in-process
        # fallback is itself never expected to raise, but a blocking hook
        # must not depend on that.
        note_trouble("capture", exc, env)
        label = "error"
    return label, reply


def antigravity_hook_response(raw: bytes, event_override: str | None = None) -> str:
    """The JSON ``openshard hooks antigravity`` writes to stdout for one payload.

    Decided from the event name alone (the installed ``--event`` first, the
    payload's ``hookEventName`` as a fallback), before and regardless of
    capture: Openshard only observes, so it lets the agent stop, allows any
    tool, and injects nothing. Never raises.
    """
    event = event_override
    if not event:
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
            value = data.get("hookEventName") if isinstance(data, dict) else None
            event = value if isinstance(value, str) else None
        except Exception:
            event = None
    if event == "Stop":
        return ANTIGRAVITY_STOP_RESPONSE
    if event == "PreToolUse":
        return ANTIGRAVITY_ALLOW_RESPONSE
    return ANTIGRAVITY_EMPTY_RESPONSE


def run_antigravity_hook(
    stream: object,
    *,
    env: dict | os._Environ | None = None,
    event_override: str | None = None,
    spawn: bool = True,
) -> tuple[str, str]:
    """Console-script body for ``openshard hooks antigravity``: ``(outcome label, stdout reply)``.

    The same forward-or-fold path as ``run_hook_via_service(agent="antigravity")``
    plus the reply Antigravity requires on stdout (see
    ``antigravity_hook_response``). Never raises.
    """
    env = os.environ if env is None else env
    raw = _read_all(stream)
    reply = antigravity_hook_response(raw, event_override)
    try:
        label = _run_hook_raw(raw, env, event_override=event_override, agent="antigravity", spawn=spawn)
    except Exception as exc:
        note_trouble("capture", exc, env)
        label = "error"
    return label, reply


def run_grok_build_hook(
    stream: object,
    *,
    env: dict | os._Environ | None = None,
    event_override: str | None = None,
    spawn: bool = True,
) -> tuple[str, str]:
    """Console-script body for ``openshard hooks grok-build``: ``(outcome label, stdout reply)``.

    The same forward-or-fold path as ``run_hook_via_service(agent="grok_build")``
    (an authenticated loopback POST to the local capture service, or the
    in-process fold when it is unreachable); the reply is always the empty
    object -- never a decision. Never raises.
    """
    return run_observing_hook("grok_build", stream, env=env, event_override=event_override, spawn=spawn)


def run_hermes_hook(
    stream: object,
    *,
    env: dict | os._Environ | None = None,
    event_override: str | None = None,
    spawn: bool = True,
) -> tuple[str, str]:
    """Console-script body for ``openshard hooks hermes``: ``(outcome label, stdout reply)``.

    The same forward-or-fold path as ``run_hook_via_service(agent="hermes")``
    plus the reply Hermes reads on stdout: always the empty object, whatever
    capture did. Never raises.
    """
    return run_observing_hook("hermes", stream, env=env, event_override=event_override, spawn=spawn)


def run_observing_hook(
    agent: str,
    stream: object,
    *,
    env: dict | os._Environ | None = None,
    event_override: str | None = None,
    spawn: bool = True,
) -> tuple[str, str]:
    """Console-script body for ``openshard hooks goose|deep-agents|pi|devin|droid|muse-code``: ``(outcome label, stdout reply)``.

    The same forward-or-fold path as every other agent. The reply is always
    the empty object, never a decision. Goose can omit the current directory.
    Devin cloud instead needs repository context from tool inputs.
    Droid runs no hook for a tool that failed, so
    its next hook sends that first. Never raises.
    """
    env = os.environ if env is None else env
    raw = _read_all(stream)
    try:
        if agent == "devin":
            from openshard.adapters.devin_cloud import route_documents

            documents = route_documents(raw, Path(capture_home(env)), env.get("DEVIN_PROJECT_DIR"), event_override)
        else:
            documents = [_with_folder(raw, None) if agent == "goose" else raw]
        if agent == "droid":
            from openshard.adapters.droid import with_missed_failures

            try:
                documents = with_missed_failures(raw, capture_home(env))
            except OSError as exc:
                note_trouble("capture", exc, env)
        label = "ignored"
        for index, document in enumerate(documents):
            override = None if agent == "droid" and index < len(documents) - 1 else event_override
            label = _run_hook_raw(document, env, event_override=override, agent=agent, spawn=spawn)
    except Exception as exc:
        note_trouble("capture", exc, env)
        label = "error"
    return label, "{}"


def _with_folder(raw: bytes, project_dir: str | None) -> bytes:
    """*raw* with a ``cwd`` when its document names no folder: *project_dir*, else where the hook was run."""
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return raw
    if not isinstance(data, dict) or data.get("cwd") or data.get("working_dir"):
        return raw
    return json.dumps({**data, "cwd": project_dir or os.getcwd()}).encode("utf-8")


def _fallback_status_text(raw: bytes) -> str:
    """Folder name + model display name, mirroring ``claude_hooks._status_line_text``."""
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
        if not isinstance(data, dict):
            return ""
        cwd = data.get("cwd")
        folder = None
        if isinstance(cwd, str) and cwd:
            last = cwd.rstrip("\\/").replace("\\", "/").rsplit("/", 1)[-1]
            # A bare drive ("C:") is not a folder name, exactly as PureWindowsPath.name says.
            folder = last if last and not (len(last) == 2 and last[1] == ":") else None
        model = data.get("model")
        display = model.get("display_name") if isinstance(model, dict) else None
        display = display if isinstance(display, str) and display else None
        return " · ".join(p for p in (folder, display) if p)
    except Exception:
        return ""


def run_status_via_service(stream: object, *, env: dict | os._Environ | None = None) -> str:
    """Console-script body for ``openshard hooks claude-status``: returns the status text.

    The service only *records*; the text Claude Code renders is computed
    here from the payload. When the service is down, a start is attempted
    through the same lock-and-cooldown path as every other caller
    (``maybe_spawn_service`` -- never a bare, unconditional spawn: the status
    line can render far more often than any hook, so an unconditional spawn
    on every failed ping is exactly the spawn-storm this module's spawn
    coordination exists to prevent) and the ping is recorded in-process.
    """
    env = os.environ if env is None else env
    raw = _read_all(stream)
    if not raw.strip():
        return ""
    text = _fallback_status_text(raw)
    try:
        if disabled(env):
            return _inline_status(raw, env, text)
        project_dir = _project_dir(env)
        if post_status(resolve_port(env), raw, project_dir=project_dir, env=env):
            return text
        maybe_spawn_service(env)
        return _inline_status(raw, env, text)
    except Exception:
        return text


def _inline_status(raw: bytes, env: dict | os._Environ, fallback: str) -> str:
    try:
        from openshard.adapters.claude_hooks import handle_claude_status, parse_hook_payload

        data = parse_hook_payload(raw)
        if data is None:
            return fallback
        return handle_claude_status(data, env=env)
    except Exception:
        return fallback
