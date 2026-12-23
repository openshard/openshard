"""Field presence for explicitly selected receipts. Never total dollars across sessions."""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from openshard.history.usage_evidence import effective_usage, model_id

FIELDS = ("agent", "model", "effort", "tokens", "cost")


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _known(value: object) -> bool:
    return type(value) is int and value >= 0


def _money(value: object) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0 <= value <= 1_000_000 and math.isfinite(value))


def local_rows(entries: list[dict], evidence: list[dict]) -> list[dict]:
    from openshard.history.runtime_configuration import runtime_configuration_block

    indexed: dict[str, list[dict]] = defaultdict(list)
    for item in evidence:
        if isinstance(item.get("receipt_id"), str):
            indexed[item["receipt_id"]].append(item)
    return [{
        "agent": _dict(e.get("capture")).get("agent") or e.get("agent"),
        "runtime_configuration": runtime_configuration_block(e),
        "usage_current": {"usage": effective_usage(e, indexed.get(str(e.get("receipt_id")), []))},
    } for e in entries]


def _fields(row: dict) -> tuple[str, dict[str, bool]]:
    r = _dict(row.get("receipt")) or row
    usage = _dict(_dict(row.get("usage_current")).get("usage"))
    model, tokens, cost = (_dict(usage.get(k)) for k in ("model", "tokens", "cost"))
    agent = model_id(r.get("agent")) or "unknown"
    effort = _dict(r.get("runtime_configuration")).get("effort") or model.get("effort")
    recorded = (r.get("tokens_input"), r.get("tokens_output"))
    later = (tokens.get("input"), tokens.get("output"))
    valid = ("observed", "reconciled", "estimated")
    has_counts = all(map(_known, recorded)) or (
        tokens.get("status") in valid and tokens.get("complete") is not False and all(map(_known, later))
    )
    amount = cost.get("usd") if cost.get("status") in valid and cost.get("complete") is not False else r.get("cost_usd")
    return agent, {
        "agent": agent != "unknown",
        "model": bool(model_id(model.get("id")) or model_id(r.get("model"))),
        "effort": effort in ("low", "medium", "high", "xhigh", "max"),
        "tokens": has_counts,
        "cost": _money(amount) and (amount != 0 or has_counts),
    }


def coverage(rows: list[dict], required: tuple[str, ...]) -> dict[str, Any]:
    by_agent: dict[str, dict] = {}
    totals = dict.fromkeys(FIELDS, 0)
    missing = 0
    for row in rows:
        agent, fields = _fields(row)
        counts = by_agent.setdefault(agent, dict.fromkeys((*FIELDS, "receipts"), 0))
        counts["receipts"] += 1
        for field, known in fields.items():
            counts[field] += int(known)
            totals[field] += int(known)
        missing += int(any(not fields[k] for k in required))
    return {"receipts": len(rows), "fields": totals, "by_agent": by_agent, "missing_required": missing}
