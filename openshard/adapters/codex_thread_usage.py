"""Thread-scoped usage from a signed-in Codex App Server."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from datetime import UTC, date, datetime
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
    SOURCE_OPENSHARD,
    SOURCE_RUNTIME,
    SOURCE_VENDOR_TELEMETRY,
    STATUS_ESTIMATED,
    STATUS_RECONCILED,
    SURFACE_OPENAI_CODEX_APP_SERVER,
    effective_usage,
    empty_cost,
    empty_tokens,
    load_usage_attestations,
    make_tokens,
    model_id,
    rate_snapshot,
    record_usage_attestation,
)

_UNAVAILABLE = "Codex usage unavailable. Check Codex sign-in and update the CLI."


def _read(thread: str) -> dict:
    """One thread's usage. Never falls back to the account's."""
    usage = _ask_app_server({"threadId": thread}).get("threadUsage")
    if not isinstance(usage, dict):
        raise ValueError(_UNAVAILABLE)
    return dict(usage)


def read_account_days() -> list[dict[str, Any]]:
    """``{date, tokens}`` for each day of the whole signed-in ChatGPT account: every model and app together.

    It says nothing about any one thread or task, so it never becomes a Receipt's usage.
    """
    buckets = _ask_app_server({}).get("dailyUsageBuckets")
    if not isinstance(buckets, list) or not buckets:
        raise ValueError("Codex returned no daily account usage. Check Codex sign-in and update the CLI.")
    days = {}
    for bucket in buckets:
        day = bucket.get("startDate") if isinstance(bucket, dict) else None
        if not isinstance(day, str):
            raise ValueError("Codex returned account usage Openshard can't read.")
        days[date.fromisoformat(day[:10]).isoformat()] = _number(bucket.get("tokens"))
    return [{"date": day, "tokens": tokens} for day, tokens in sorted(days.items())]


FIVE_HOURS_MINUTES = 300


def read_five_hour_limit() -> dict[str, Any] | None:
    """How much of the account's current five-hour limit is used, or ``None`` when no such window is open.

    Everything on the ChatGPT account counts, ChatGPT Work included, so it says nothing about any one task.
    """
    limits = _ask_app_server({}, "account/rateLimits/read").get("rateLimits")
    if not isinstance(limits, dict):
        raise ValueError(_UNAVAILABLE)
    for name in ("primary", "secondary"):
        window = limits.get(name)
        if not isinstance(window, dict) or window.get("windowDurationMins") != FIVE_HOURS_MINUTES:
            continue
        if window.get("resetsAt") is None:
            return None
        used = _number(window.get("usedPercent"))
        try:
            ends = datetime.fromtimestamp(_number(window["resetsAt"]), UTC)
        except (OverflowError, OSError) as exc:
            raise ValueError(_UNAVAILABLE) from exc
        plan = limits.get("planType")
        return {
            "plan": plan if isinstance(plan, str) and re.fullmatch(r"[a-z0-9_]{1,40}", plan) else None,
            "ends_at": ends.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "used_percent": min(used, 100),
        }
    return None


def _ask_app_server(params: dict, method: str = "account/usage/read") -> dict:
    """One read-only account request, no turn/resume or server logs."""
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
                    send({"id": 2, "method": method, "params": params})
                    ready = True
                elif ready and reply.get("id") == 2:
                    result = reply.get("result")
                    if isinstance(result, dict):
                        return result
                    break
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
    raise ValueError(_UNAVAILABLE)


def _number(value: object) -> int:
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        raise ValueError("Missing or invalid Codex usage counter.")
    return value


def _group_model(groups: list[dict]) -> dict[str, Any]:
    """Preserve bounded names. A missing or mixed group prevents a single claim."""
    ids = list(dict.fromkeys(model_id(g.get("model")) for g in groups))
    names = [m for m in ids if m]
    result: dict[str, Any] = {
        "id": ids[0] if len(ids) == 1 else None,
        "models": names[:5],
        "source": SOURCE_VENDOR_TELEMETRY if names else None,
    }
    effort = groups[0].get("reasoningEffort")
    if (result["id"] and effort in ("low", "medium", "high", "xhigh", "max")
            and all(g.get("reasoningEffort") == effort for g in groups)):
        result["effort"] = effort
    return result


def _estimate(raw: dict, thread: str) -> dict[str, Any]:
    if raw.get("threadId") != thread:
        raise ValueError("Codex returned a different thread.")
    groups = raw.get("groups")
    if not isinstance(groups, list) or not groups:
        raise ValueError("Codex returned no thread usage groups.")
    surface = SURFACE_OPENAI_CODEX_APP_SERVER
    missing = False
    fresh = cached = output = 0
    for group in groups:
        if not isinstance(group, dict) or not any(k in group for k in ("inputTokens", "outputTokens", "totalTokens", "model")):
            raise ValueError("Invalid Codex usage group.")
        if all(group.get(k) is None for k in (
                "inputTokens", "cachedInputTokens", "outputTokens", "netNewInputTokens", "totalTokens")):
            missing = True
            continue
        inp = _number(group.get("inputTokens"))
        hit = _number(group.get("cachedInputTokens"))
        out = _number(group.get("outputTokens"))
        if (hit > inp or inp + out != _number(group.get("totalTokens"))
                or _number(group.get("netNewInputTokens")) != inp - hit):
            raise ValueError("Inconsistent Codex usage group.")
        fresh += inp - hit
        cached += hit
        output += out
    tokens = empty_tokens() if missing else make_tokens(
        status=STATUS_ESTIMATED, source=SOURCE_VENDOR_TELEMETRY, surface=surface,
        input=fresh, cache_read=cached, output=output, total=_number(fresh + cached + output),
    )
    cost = empty_cost()
    # Native USD is a runtime figure, never proof of a provider invoice.
    if raw.get("nativeUsageUsdMicros") is not None:
        micros = _number(raw["nativeUsageUsdMicros"])
        if micros > 10**12:
            raise ValueError("Invalid Codex dollar usage.")
        cost.update(status=STATUS_RECONCILED, source=SOURCE_RUNTIME, surface=surface,
                    usd=micros / 1_000_000, complete=True)
    elif raw.get("estimatedUsageUsdMicros") is not None:
        micros = _number(raw["estimatedUsageUsdMicros"])
        if micros > 10**12:
            raise ValueError("Invalid Codex cost estimate.")
        cost.update(status=STATUS_ESTIMATED, source=SOURCE_VENDOR_TELEMETRY, surface=surface,
                    usd=micros / 1_000_000, kind="runtime_estimate", complete=True)
    model = _group_model(groups)
    if missing and cost["usd"] is None:
        raise ValueError("Missing Codex usage counters and dollars.")
    if cost["usd"] is None and model["id"]:
        cost = _list_estimate(model["id"], fresh, cached, output)
    return {"tokens": tokens, "cost": cost, "model": model}


def _list_estimate(model: str, fresh: int, cached: int, output: int) -> dict:
    """Only price a single known OpenAI model with a provable request tier."""
    from openshard.models.pricing import estimate_usage_cost, official_rate, within_short_context

    rate = official_rate(model)
    cost = empty_cost()
    if rate is None or rate.provider != "openai":
        return cost
    estimate = estimate_usage_cost(
        model, input_tokens=fresh, cache_read_tokens=cached, output_tokens=output,
        long_context=False if within_short_context(rate, fresh, cached) else None,
    )
    if estimate:
        cost.update(status=STATUS_ESTIMATED, source=SOURCE_OPENSHARD, rate=rate_snapshot(rate),
                    surface=SURFACE_OPENAI_CODEX_APP_SERVER, usd=estimate.usd,
                    kind="calculated_estimate", complete=True)
    return cost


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
    if previous is not None and (usage["tokens"]["total"] is None or usage["tokens"]["total"] < previous):
        return ReconcileResult(OUTCOME_UNAVAILABLE, "The thread estimate decreased. Existing usage was preserved.")
    correlation = {"surface": SURFACE_OPENAI_CODEX_APP_SERVER, "key": KEY_CODEX_THREAD,
                   "key_value": thread, "scope": SCOPE_THREAD}
    att = build_attestation(match.entry, usage, correlation, created_at=_now())
    return ReconcileResult(record_usage_attestation(root, att), receipt_id=entry["receipt_id"], attestation=att)


def poll_active_thread(root: Path, entries: list[dict], entry: dict, env: Any) -> bool:
    """One opted-in sync lookup, only in the thread that produced the local hook receipt."""
    if env.get("OPENSHARD_CODEX_USAGE") != "1":  # before the entry, which may not be parsed yet
        return False
    thread = receipt_thread_id(entry)
    if not thread or env.get("CODEX_THREAD_ID") != thread:
        return False
    if match_receipt(entries, thread).entry is None:
        return False
    current = effective_usage(entry, load_usage_attestations(root / ".openshard"))
    if current["tokens"]["status"] in ("observed", "reconciled"):
        return False
    if current["tokens"]["surface"] == SURFACE_OPENAI_CODEX_APP_SERVER and current["cost"]["usd"] is not None:
        return False
    reconcile_thread(root, entries, entry)
    return True
