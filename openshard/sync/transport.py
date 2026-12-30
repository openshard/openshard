"""One receipt, one HTTPS ``POST``, one classified answer -- and the backoff
that keeps an unreachable or refusing Platform from being hammered.

``HttpsPlatformTransport`` uses stdlib ``urllib`` (no client dependency on
the sync path), strict timeouts and ``Authorization: Bearer <osk_...>``.
Plain ``http://`` is refused except to loopback, so the key never travels
unencrypted. ``RecordingPlatformTransport`` is for tests.

Classification of the Platform's answer (``docs/architecture/receipt-sync-contract.md``
in the Platform repository):

==============  ===========  =============================================
kind            HTTP         meaning for the sender
==============  ===========  =============================================
``created``     201          stored
``duplicate``   200          already stored with the same content
``conflict``    409          different content under this receipt_id: terminal
``rejected``    400/413/422  payload refused (schema, size, privacy): terminal
``unauthorized`` 401         the key is invalid or revoked: pause the link
``forbidden``   403          the key may not act in this organisation: pause
``not_found``   404          no such organisation: pause
``plan_required`` 402        the organisation's plan does not include sync: pause
``unavailable`` 429/5xx/net  try again later (exponential backoff)
==============  ===========  =============================================

Later verification evidence (``sync/evidence.py``) goes to a second route,
``.../receipts/<receipt_id>/verification-evidence``, and later usage
evidence (``sync/usage.py``) to ``.../receipts/<receipt_id>/usage-evidence``.
Both use the same classification except for 404, which there never means
"wrong link":

==================  =====================  ================================
``receipt_pending``  404 receipt_not_found  the Receipt is not hosted yet:
                                            try again after it has synced
``unsupported``      any other 404/405      this Platform predates the
                                            evidence route: skip quietly
==================  =====================  ================================
"""

from __future__ import annotations

import errno
import json
import os
import socket
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from openshard.adapters.claude_capture_client import capture_home
from openshard.sync.config import PlatformLink
from openshard.util.http import open_without_redirects

BACKOFF_FILENAME = "platform-sync.backoff.json"
_BACKOFF_MIN_SECONDS = 60.0
_BACKOFF_MAX_SECONDS = 3600.0
_LINK_PAUSE_SECONDS = 3600.0
_PLAN_PAUSE_SECONDS = 300.0  # short: a trial can start at any moment, and the person is waiting for it
TOTAL_TIMEOUT_SECONDS = 10.0
_REACH_TIMEOUT_SECONDS = 2.0
_MAX_ERROR_BODY_BYTES = 64 * 1024

# ``SendResult.code`` of an ``unavailable`` that never got as far as the Platform's host.
CODE_OFFLINE = "offline"
_OFFLINE_ERRNOS = frozenset({errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN})

KIND_CREATED = "created"
KIND_DUPLICATE = "duplicate"
KIND_CONFLICT = "conflict"
KIND_REJECTED = "rejected"
KIND_UNAUTHORIZED = "unauthorized"
KIND_FORBIDDEN = "forbidden"
KIND_NOT_FOUND = "not_found"
KIND_UNAVAILABLE = "unavailable"
KIND_PLAN_REQUIRED = "plan_required"
# Evidence route only (see the module docstring).
KIND_RECEIPT_PENDING = "receipt_pending"
KIND_UNSUPPORTED = "unsupported"

ACCEPTED_KINDS: frozenset[str] = frozenset({KIND_CREATED, KIND_DUPLICATE})
LINK_KINDS: frozenset[str] = frozenset({KIND_UNAUTHORIZED, KIND_FORBIDDEN, KIND_NOT_FOUND, KIND_PLAN_REQUIRED})


@dataclass(frozen=True)
class SendResult:
    kind: str
    status: int | None = None
    code: str | None = None
    details: Any = None

    @property
    def accepted(self) -> bool:
        return self.kind in ACCEPTED_KINDS


class PlatformTransport(Protocol):
    def send(self, envelope: dict) -> SendResult: ...


class RecordingPlatformTransport:
    """Tests: answers from a script (cycled when exhausted) and remembers every envelope."""

    name = "recording"

    def __init__(
        self, results: list[SendResult] | None = None, *, evidence_results: list[SendResult] | None = None,
        usage_results: list[SendResult] | None = None,
    ) -> None:
        self.results = list(results or [SendResult(KIND_CREATED, 201)])
        self.envelopes: list[dict] = []
        self._calls = 0
        self.evidence_results = list(evidence_results or [SendResult(KIND_CREATED, 201)])
        self.evidence_envelopes: list[dict] = []
        self._evidence_calls = 0
        self.usage_results = list(usage_results or [SendResult(KIND_CREATED, 201)])
        self.usage_envelopes: list[dict] = []
        self._usage_calls = 0
        self.key_result = SendResult(KIND_CREATED, 201)
        self.registered_keys: list[dict] = []

    def send_evidence(self, receipt_id: str, envelope: dict) -> SendResult:
        self.evidence_envelopes.append(json.loads(json.dumps(envelope)))
        result = self.evidence_results[min(self._evidence_calls, len(self.evidence_results) - 1)]
        self._evidence_calls += 1
        return result

    def register_signing_key(self, public_key: dict) -> SendResult:
        self.registered_keys.append(dict(public_key))
        return self.key_result

    def send_usage(self, receipt_id: str, envelope: dict) -> SendResult:
        self.usage_envelopes.append(json.loads(json.dumps(envelope)))
        result = self.usage_results[min(self._usage_calls, len(self.usage_results) - 1)]
        self._usage_calls += 1
        return result

    def send(self, envelope: dict) -> SendResult:
        self.envelopes.append(json.loads(json.dumps(envelope)))
        result = self.results[min(self._calls, len(self.results) - 1)]
        self._calls += 1
        return result


def _parse_error(body: bytes) -> tuple[str | None, Any]:
    try:
        data = json.loads(body[:_MAX_ERROR_BODY_BYTES].decode("utf-8", "replace"))
    except ValueError:
        return None, None
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return None, None
    code = error.get("code")
    return (code if isinstance(code, str) else None), error.get("details")


def classify_status(status: int, body: bytes = b"") -> SendResult:
    """Map an HTTP status (and error body) to a :class:`SendResult`."""
    if status == 201:
        return SendResult(KIND_CREATED, status)
    if status == 200:
        return SendResult(KIND_DUPLICATE, status)
    code, details = _parse_error(body) if status >= 400 else (None, None)
    if status == 409:
        return SendResult(KIND_CONFLICT, status, code or "receipt_conflict", details)
    if status in (400, 413, 422):
        return SendResult(KIND_REJECTED, status, code or "invalid_payload", details)
    if status == 401:
        return SendResult(KIND_UNAUTHORIZED, status, code or "unauthenticated", details)
    if status == 402:
        return SendResult(KIND_PLAN_REQUIRED, status, code or "plan_required", details)
    if status == 403:
        return SendResult(KIND_FORBIDDEN, status, code or "forbidden", details)
    if status == 404:
        return SendResult(KIND_NOT_FOUND, status, code or "not_found", details)
    return SendResult(KIND_UNAVAILABLE, status, code, None)


def classify_evidence_status(status: int, body: bytes = b"") -> SendResult:
    """``classify_status`` for the evidence route: a 404 there is never a link failure."""
    if status in (404, 405):
        code, details = _parse_error(body)
        if status == 404 and code == "receipt_not_found":
            return SendResult(KIND_RECEIPT_PENDING, status, code, details)
        return SendResult(KIND_UNSUPPORTED, status, code, None)
    return classify_status(status, body)


class HttpsPlatformTransport:
    name = "https"

    def __init__(self, link: PlatformLink, *, user_agent: str, timeout: float = TOTAL_TIMEOUT_SECONDS) -> None:
        from openshard.sync.config import SOURCE_REPLICAS

        self.url = link.ingest_url()
        self._api_key = link.api_key
        self._replicas = link.source == SOURCE_REPLICAS
        self.user_agent = user_agent
        self.timeout = timeout

    def send(self, envelope: dict) -> SendResult:
        return self._post(self.url, envelope, classify_status)

    def send_evidence(self, receipt_id: str, envelope: dict) -> SendResult:
        url = f"{self.url}/{urllib.parse.quote(receipt_id, safe='')}/verification-evidence"
        return self._post(url, envelope, classify_evidence_status)

    def send_usage(self, receipt_id: str, envelope: dict) -> SendResult:
        url = f"{self.url}/{urllib.parse.quote(receipt_id, safe='')}/usage-evidence"
        return self._post(url, envelope, classify_evidence_status)

    def send_account_usage(self, envelope: dict) -> SendResult:
        """A whole account's daily tokens. A Platform without the route is ``unsupported``."""
        if self._replicas:
            return SendResult(KIND_UNSUPPORTED, None)  # a workspace token names no person
        return self._post(f"{self.url[: -len('/receipts')]}/account-usage", envelope, classify_evidence_status)

    def send_account_limits(self, envelope: dict) -> SendResult:
        """How much of a whole account's five-hour limit is used. A Platform without the route is ``unsupported``."""
        if self._replicas:
            return SendResult(KIND_UNSUPPORTED, None)  # a workspace token names no person
        return self._post(f"{self.url[: -len('/receipts')]}/account-limits", envelope, classify_evidence_status)

    def register_signing_key(self, public_key: dict) -> SendResult:
        """Register this install's public key (seal v2). A Platform without the route is ``unsupported``."""
        if self._replicas:
            # A workspace token may not bind a key to an organisation: no request, the seal reads "key not registered".
            return SendResult(KIND_UNSUPPORTED, None)
        base = self.url[: -len("/receipts")] if self.url.endswith("/receipts") else self.url
        return self._post(f"{base}/signing-keys", public_key, classify_evidence_status)

    def _post(self, url: str, envelope: dict, classify: Any) -> SendResult:
        import urllib.error
        import urllib.request

        bearer = replicas_identity_token() if self._replicas else self._api_key
        if not bearer:
            return SendResult(KIND_UNAVAILABLE, None)  # no token could be minted: try again later

        body = json.dumps(envelope, separators=(",", ":"), ensure_ascii=True, default=str).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {bearer}",
                "User-Agent": self.user_agent,
            },
        )
        try:
            with open_without_redirects(request, timeout=self.timeout) as response:
                return classify(int(response.status))
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read(_MAX_ERROR_BODY_BYTES)
            except Exception:
                raw = b""
            return classify(int(exc.code), raw)
        except Exception as exc:
            return SendResult(KIND_UNAVAILABLE, None, CODE_OFFLINE if _is_offline(exc) else None)


def _is_offline(exc: Exception) -> bool:
    """No connection was made: the name was not found, or there was no way to the host or nothing listening."""
    cause = getattr(exc, "reason", exc)
    return isinstance(cause, (socket.gaierror, ConnectionRefusedError)) or (
        isinstance(cause, OSError) and cause.errno in _OFFLINE_ERRNOS)


def replicas_identity_token(env: dict | os._Environ | None = None, *, timeout: float = 10.0) -> str | None:
    """A fresh Replicas workspace identity token for the Openshard audience, or None. Never raises.

    Minted per request by the workspace's own ``replicas`` CLI and never
    stored, logged or written anywhere.
    """
    import shutil
    import subprocess

    from openshard.sync.config import REPLICAS_AUDIENCE, REPLICAS_AUDIENCE_ENV

    env = os.environ if env is None else env
    exe = shutil.which("replicas", path=env.get("PATH"))
    if exe is None:
        return None
    audience = str(env.get(REPLICAS_AUDIENCE_ENV) or REPLICAS_AUDIENCE).strip()
    try:
        out = subprocess.run([exe, "identity", "token", "--audience", audience], capture_output=True, text=True,
                             timeout=timeout, check=False, stdin=subprocess.DEVNULL, env=dict(env))
    except (OSError, subprocess.SubprocessError):
        return None
    token = out.stdout.strip()
    # A JWT: three base64url parts. Anything else (an error message) is never sent as a credential.
    if out.returncode != 0 or token.count(".") != 2 or any(c.isspace() for c in token) or len(token) > 8192:
        return None
    return token


# --- failure backoff (user-global: one Platform link, one wait) --------------


def _backoff_path(env: dict | os._Environ | None) -> Path:
    return Path(capture_home(env)) / BACKOFF_FILENAME


def read_backoff(env: dict | os._Environ | None = None) -> dict:
    try:
        with _backoff_path(env).open(encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def in_backoff(env: dict | os._Environ | None = None, *, now: float | None = None) -> str | None:
    """The reason sending is paused right now, or None."""
    data = read_backoff(env)
    until = data.get("until")
    if isinstance(until, (int, float)) and (now if now is not None else time.time()) < until:
        reason = data.get("reason")
        return reason if isinstance(reason, str) and reason else "unavailable"
    return None


def paused(
    env: dict | os._Environ | None, link: PlatformLink, *, now: float | None = None,
) -> str | None:
    """``in_backoff``, except that a wait begun with no connection ends once there is one.

    Hours without a network grow the wait to an hour, and it would then outlast
    the outage. Any other failure waits its time: the Platform was reached.
    """
    reason = in_backoff(env, now=now)
    if reason is None or read_backoff(env).get(CODE_OFFLINE) is not True or not _reachable(link.endpoint):
        return reason
    return None


def _reachable(endpoint: str) -> bool:
    """Whether a connection to *endpoint* opens. Sends nothing. False behind a proxy that blocks direct ones."""
    try:
        url = urllib.parse.urlsplit(endpoint)
        port = url.port or (80 if url.scheme == "http" else 443)
        with socket.create_connection((url.hostname or "", port), timeout=_REACH_TIMEOUT_SECONDS):
            return True
    except (OSError, ValueError):
        return False


def _write_backoff(env: dict | os._Environ | None, payload: dict) -> None:
    path = _backoff_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    os.replace(tmp, path)


def record_failure(
    env: dict | os._Environ | None = None, *, now: float | None = None, offline: bool = False,
) -> None:
    """Endpoint unreachable or 5xx: double the wait after each consecutive failure, bounded. Never raises.

    *offline*: no connection was made (``CODE_OFFLINE``), so ``paused`` may end the wait early.
    The first failure after that kind starts the count again.
    """
    try:
        data = read_backoff(env)
        ended = data.get(CODE_OFFLINE) is True and not offline  # reached now: the outage's count is not its own
        failures = 1 if ended else int(data.get("failures") or 0) + 1
        wait = min(_BACKOFF_MIN_SECONDS * (2 ** (failures - 1)), _BACKOFF_MAX_SECONDS)
        current = now if now is not None else time.time()
        _write_backoff(env, {"failures": failures, "until": current + wait, "reason": KIND_UNAVAILABLE,
                             **({CODE_OFFLINE: True} if offline else {})})
    except Exception:
        pass


def record_link_failure(kind: str, env: dict | os._Environ | None = None, *, now: float | None = None) -> None:
    """401/403/404: the link itself is wrong. Pause for an hour with the reason; ``connect`` clears it.

    402, a plan without sync, pauses only for ``_PLAN_PAUSE_SECONDS``. Never raises.
    """
    try:
        data = read_backoff(env)
        current = now if now is not None else time.time()
        _write_backoff(env, {
            "failures": int(data.get("failures") or 0) + 1,
            "until": current + (_PLAN_PAUSE_SECONDS if kind == KIND_PLAN_REQUIRED else _LINK_PAUSE_SECONDS),
            "reason": kind,
        })
    except Exception:
        pass


def clear_backoff(env: dict | os._Environ | None = None) -> None:
    try:
        _backoff_path(env).unlink()
    except Exception:
        pass
