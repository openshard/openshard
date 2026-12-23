"""Tokens and price for agents that report each model reply separately (OpenCode, Hermes).

One report per message id. The agent sends a message's figures again as they
settle, so the newest report for an id replaces the last one, and the session's
totals are worked out again from all of them.

Only the newest ``MAX_KEYS`` reports are held one by one. Older ones are added
into ``usage_settled`` before they are let go, so a long session keeps its full
total. They are far past the point where an agent still revises them.

Price, message by message:

* the agent's own figure, when it is above zero. OpenCode sends ``0`` for a
  model it has no price for, which means unknown, not free;
* otherwise the dated official list rate for that message's model
  (``models/pricing.py``). One message is one request, so its length says which
  tier applies, which a session total never can;
* otherwise unknown. A cache write with no lifetime has two possible prices, and
  an input count that may or may not include cached tokens cannot be split.

Pure: reads and writes the capture buffer it is given.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

MAX_KEYS = 200
SETTLED = "usage_settled"
_COUNTS = ("input", "output", "cache_read")


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _list_price(report: Mapping[str, Any], *, input_excludes_cache: bool) -> float | None:
    from openshard.models.pricing import estimate_usage_cost, official_rate

    model = report.get("model")
    rate = official_rate(model if isinstance(model, str) else None)
    if rate is None:
        return None
    cached, writes = _count(report.get("cache_read")), report.get("cache_creation")
    anthropic = rate.provider == "anthropic"
    if _count(writes) or (anthropic and writes is None):
        return None
    if cached and not (input_excludes_cache or anthropic):
        return None
    prompt = _count(report.get("input")) + cached
    tier = None if rate.long_context_threshold is None else prompt > rate.long_context_threshold
    estimate = estimate_usage_cost(rate.model_id, input_tokens=report.get("input"), output_tokens=report.get("output"),
                                   cache_read_tokens=cached, long_context=tier)
    return estimate.usd if estimate else None


def _row(report: Mapping[str, Any], *, input_excludes_cache: bool) -> dict[str, Any]:
    """One report as something that adds up: its counts, its price, and where the price came from."""
    writes = report.get("cache_creation")
    row: dict[str, Any] = {k: _count(report.get(k)) for k in _COUNTS}
    row["cache_creation"] = writes if isinstance(writes, int) and not isinstance(writes, bool) else None
    own = _number(report.get("cost"))
    listed = None if own and own > 0 else _list_price(report, input_excludes_cache=input_excludes_cache)
    used = any(row[k] for k in _COUNTS) or bool(row["cache_creation"])
    row["reported_usd"] = own if own and own > 0 else 0.0
    row["listed_usd"] = listed or 0.0
    row["reported"] = int(bool(own and own > 0))
    row["listed"] = int(listed is not None)
    row["unpriced"] = int(used and not row["reported"] and not row["listed"])
    return row


def _add(total: dict[str, Any] | None, row: Mapping[str, Any]) -> dict[str, Any]:
    if total is None:
        return dict(row)
    out = {k: (total.get(k) or 0) + (row.get(k) or 0) for k in row if k != "cache_creation"}
    # Known only when every message reported it.
    known = total.get("cache_creation") is not None and row.get("cache_creation") is not None
    out["cache_creation"] = total["cache_creation"] + row["cache_creation"] if known else None
    return out


def settled_or_none(value: object) -> dict[str, Any] | None:
    """A stored ``usage_settled`` block with only the fields and types this module writes, else None."""
    if not isinstance(value, Mapping):
        return None
    out: dict[str, Any] = {k: _count(value.get(k)) for k in (*_COUNTS, "reported", "listed", "unpriced", "messages")}
    writes = value.get("cache_creation")
    out["cache_creation"] = _count(writes) if writes is not None else None
    for k in ("reported_usd", "listed_usd"):
        out[k] = max(_number(value.get(k)) or 0.0, 0.0)
    return out if out["messages"] else None


def record_message(buf: dict, key: str, report: dict[str, Any], *, input_excludes_cache: bool) -> bool:
    """Take one message's figures into *buf* and work the session's totals out again. True when it changed."""
    usage = buf.get("usage_by_key")
    usage = usage if isinstance(usage, dict) else {}
    changed = usage.get(key) != report
    settled = settled_or_none(buf.get(SETTLED))
    if changed:
        usage[key] = report
        for stale in list(usage)[: max(len(usage) - MAX_KEYS, 0)]:
            messages = (settled or {}).get("messages", 0) + 1
            row = _row(usage.pop(stale) or {}, input_excludes_cache=input_excludes_cache)
            settled = {**_add(settled, row), "messages": messages}
    buf["usage_by_key"] = usage
    if settled:
        buf[SETTLED] = settled
    total = settled
    for item in usage.values():
        if isinstance(item, dict):
            total = _add(total, _row(item, input_excludes_cache=input_excludes_cache))
    _set_totals(buf, total or {})
    return changed


def _set_totals(buf: dict, total: Mapping[str, Any]) -> None:
    from openshard.models.pricing import COST_PROVENANCE_OFFICIAL_RATE

    counts = {k: total.get(k) for k in (*_COUNTS, "cache_creation")}
    if any(counts.values()):
        buf["tokens_current"] = counts
    # The agent's own figures stand even when some messages have no price (a lower bound, as
    # before). A list-rate total is all or nothing: a part of it would read as the whole price.
    whole = not total.get("unpriced")
    usd = (total.get("reported_usd") or 0.0) + ((total.get("listed_usd") or 0.0) if whole else 0.0)
    priced = bool(total.get("reported")) or (whole and bool(total.get("listed")))
    buf["cost_baseline_usd"] = 0.0 if priced else None
    buf["cost_total_usd"] = round(usd, 6) if priced else None
    buf["message_cost_source"] = COST_PROVENANCE_OFFICIAL_RATE if priced and not total.get("reported") else None
    buf["message_cost_missing"] = bool(total.get("unpriced")) and not priced


def stored_usage(source: Mapping[str, Any]) -> dict[str, Any]:
    """The per-message figures in a capture buffer or a stored record's ``capture``, re-checked. Empty when none."""
    raw = source.get("usage_by_key")
    kept = {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, dict)} if isinstance(raw, dict) else {}
    settled = settled_or_none(source.get(SETTLED))
    return {**({"usage_by_key": kept} if kept else {}), **({SETTLED: settled} if settled else {})}


__all__ = ["MAX_KEYS", "SETTLED", "record_message", "settled_or_none", "stored_usage"]
