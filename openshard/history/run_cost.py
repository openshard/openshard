"""Run-level cost and retry accounting.

A run has a first generation and, when verification failed, up to a few
escalation attempts, each on its own model. Older Core kept only the *last*
escalation's usage (each attempt overwrote the previous one) and stored the
*configured* fixer model, so a run that escalated twice lost the first
escalation's cost and never named the models that actually ran.

Records written now carry ``retry_attempts``: an ordered list with one entry
per escalation actually made (model, tokens, cost). ``retry_estimated_cost``
and the ``retry_*`` token counts are sums over those attempts.

Historical records are never rewritten or guessed at. A record without
``retry_attempts`` that retried keeps only what it recorded: its
``estimated_cost`` is the first attempt, its ``retry_estimated_cost`` is at
most the last escalation, and neither is presented as the run total.
:func:`run_total_cost` reports whether a total is *complete* so callers can
say so instead of implying it.
"""

from __future__ import annotations

import math
from typing import Any

# The escalation chain is short; bound what a record may carry.
MAX_RETRY_ATTEMPTS = 5

_MODEL_MAX = 120


def _num(value: object) -> float | None:
    """A finite, non-negative number (bool excluded), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) and f >= 0 else None


def _count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def stored_retry_attempts(entry: dict) -> list[dict[str, Any]] | None:
    """The record's ``retry_attempts``, re-validated; None when absent or malformed."""
    raw = entry.get("retry_attempts") if isinstance(entry, dict) else None
    if not isinstance(raw, list) or not raw or len(raw) > MAX_RETRY_ATTEMPTS:
        return None
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("model"), str) or not item["model"].strip():
            return None
        out.append(
            {
                "model": item["model"].strip()[:_MODEL_MAX],
                "prompt_tokens": _count(item.get("prompt_tokens")),
                "completion_tokens": _count(item.get("completion_tokens")),
                "total_tokens": _count(item.get("total_tokens")),
                "estimated_cost": _num(item.get("estimated_cost")),
            }
        )
    return out


def run_total_cost(entry: dict) -> tuple[float | None, bool]:
    """``(cost, complete)`` for the whole run as the record can support it.

    * No retry: the first generation is the whole run, ``complete`` is True
      when its cost is known.
    * Retried and every attempt's cost was stored (``retry_attempts``): the
      true total, ``complete`` True.
    * Retried but that is not stored (historical record, or an attempt with
      no cost): the recorded first-attempt cost with ``complete`` False.
      Nothing is added, because what was lost cannot be recovered.
    """
    first = _num(entry.get("estimated_cost"))
    if entry.get("retry_triggered") is not True:
        return first, first is not None
    attempts = stored_retry_attempts(entry)
    if attempts is None or first is None:
        return first, False
    costs = [a["estimated_cost"] for a in attempts]
    if any(c is None for c in costs):
        return first, False
    return first + sum(costs), True


def run_cost_usd(entry: dict) -> float | None:
    """The run's cost for summaries: the true total when complete, else the recorded first attempt."""
    return run_total_cost(entry)[0]


def estimated_cost_label(amount: float, entry: dict | None = None) -> str:
    """Retain sub-cent estimates without implying the provider billed this amount.

    "at least" when *entry* names models the cost leaves out (``capture.unpriced_models``).
    """
    capture = (entry or {}).get("capture")
    at_least = "at least " if isinstance(capture, dict) and capture.get("unpriced_models") else ""
    if 0 < amount < 0.0001:
        return f"{at_least}<$0.0001 est."
    if 0 < amount < 0.01:
        return f"{at_least}${amount:.4f} est."
    return f"{at_least}${amount:.2f} est."
