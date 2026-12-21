"""Explicit, thread-scoped estimates from a signed-in Codex App Server."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

from openshard.adapters.openai_usage import (
    KEY_CODEX_THREAD,
    OUTCOME_NO_MATCH,
    OUTCOME_UNAVAILABLE,
    SCOPE_THREAD,
    ReconcileResult,
    _now,
    build_attestation,
    match_receipt,
    receipt_thread_id,
)
from openshard.history.usage_evidence import (
    SOURCE_VENDOR_TELEMETRY,
    STATUS_ESTIMATED,
    SURFACE_OPENAI_CODEX_APP_SERVER,
    effective_usage,
    empty_cost,
    load_usage_attestations,
    make_tokens,
    record_usage_attestation,
)


def _read(thread: str) -> dict:
    """One read, no turn/resume, no account-wide fallback or server logs."""
    exe = shutil.which("codex")
    if not exe or not os.path.isabs(exe):
        raise ValueError("Install Codex and sign in to read thread usage.")
    with subprocess.Popen(
        [exe, "app-server", "--listen", "stdio://"], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=Path.home(),
    ) as proc:
        assert proc.stdin and proc.stdout
        writer = proc.stdin

        def send(message: dict) -> None:
            writer.write(json.dumps(message).encode() + b"\n")
            writer.flush()

        timer = threading.Timer(15, proc.kill)
        timer.start()
        try:
            send({"id": 1, "method": "initialize", "params": {
                "clientInfo": {"name": "openshard", "version": "1"}, "capabilities": {"experimentalApi": True},
            }})
            ready = False
            for _ in range(64):
                line = proc.stdout.readline(1_048_576)
                if not line.endswith(b"\n"):
                    break
                reply = json.loads(line)
                if not isinstance(reply, dict) or "method" in reply:
                    continue
                if reply.get("id") == 1 and not ready and "result" in reply:
                    send({"method": "initialized"})
                    send({"id": 2, "method": "account/usage/read", "params": {"threadId": thread}})
                    ready = True
                elif ready and reply.get("id") == 2:
                    result = reply.get("result")
                    if isinstance(result, dict) and isinstance(result.get("threadUsage"), dict):
                        return dict(result["threadUsage"])
                    break
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
    raise ValueError("Thread usage unavailable. Check Codex sign-in and update the CLI.")


def _number(value: object) -> int:
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        raise ValueError("Missing or invalid Codex usage counter.")
    return value


def _estimate(raw: dict, thread: str) -> dict[str, Any]:
    if raw.get("threadId") != thread:
        raise ValueError("Codex returned a different thread.")
    groups = raw.get("groups")
    if not isinstance(groups, list) or not groups:
        raise ValueError("Codex returned no thread usage groups.")
    fresh = cached = output = 0
    for group in groups:
        if not isinstance(group, dict):
            raise ValueError("Invalid Codex usage group.")
        inp = _number(group.get("inputTokens"))
        hit = _number(group.get("cachedInputTokens"))
        out = _number(group.get("outputTokens"))
        if (hit > inp or inp + out != _number(group.get("totalTokens"))
                or _number(group.get("netNewInputTokens")) != inp - hit):
            raise ValueError("Inconsistent Codex usage group.")
        fresh += inp - hit
        cached += hit
        output += out
    surface = SURFACE_OPENAI_CODEX_APP_SERVER
    tokens = make_tokens(
        status=STATUS_ESTIMATED, source=SOURCE_VENDOR_TELEMETRY, surface=surface,
        input=fresh, cache_read=cached, output=output, total=_number(fresh + cached + output),
    )
    cost = empty_cost()
    if raw.get("estimatedUsageUsdMicros") is not None:
        micros = _number(raw["estimatedUsageUsdMicros"])
        if micros > 10**12:
            raise ValueError("Invalid Codex cost estimate.")
        cost.update(status=STATUS_ESTIMATED, source=SOURCE_VENDOR_TELEMETRY, surface=surface,
                    usd=micros / 1_000_000, kind="runtime_estimate", complete=True)
    return {"tokens": tokens, "cost": cost, "model": {"id": None, "source": None, "models": []}}


def reconcile_thread(root: Path, entries: list[dict], entry: dict) -> ReconcileResult:
    thread = receipt_thread_id(entry)
    if not thread:
        return ReconcileResult(OUTCOME_NO_MATCH, "Select a Receipt captured by Codex hooks.")
    match = match_receipt(entries, thread, receipt_ref=entry.get("receipt_id"))
    if match.entry is None:
        return ReconcileResult(match.refusal or OUTCOME_NO_MATCH, match.detail)
    entry = match.entry
    current = effective_usage(entry, load_usage_attestations(root / ".openshard"))
    if current["tokens"]["status"] in ("observed", "reconciled"):
        return ReconcileResult(OUTCOME_UNAVAILABLE, "This Receipt already has measured tokens.")
    try:
        usage = _estimate(_read(thread), thread)
    except (OSError, json.JSONDecodeError, UnicodeError, RecursionError, subprocess.SubprocessError):
        return ReconcileResult(OUTCOME_UNAVAILABLE, "Codex App Server did not return readable usage.")
    except ValueError as exc:
        return ReconcileResult(OUTCOME_UNAVAILABLE, str(exc))
    previous = current["tokens"].get("total")
    if previous is not None and usage["tokens"]["total"] < previous:
        return ReconcileResult(OUTCOME_UNAVAILABLE, "The thread estimate decreased. Existing usage was preserved.")
    correlation = {"surface": SURFACE_OPENAI_CODEX_APP_SERVER, "key": KEY_CODEX_THREAD,
                   "key_value": thread, "scope": SCOPE_THREAD}
    att = build_attestation(match.entry, usage, correlation, created_at=_now())
    return ReconcileResult(record_usage_attestation(root, att), receipt_id=entry["receipt_id"], attestation=att)
