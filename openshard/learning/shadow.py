"""Shadow picks: which agent-and-model pair Openshard would have chosen, and why.

Shadow only. Nothing here starts an agent, changes a model or tells an agent
anything: it reads Receipts and says what a dispatcher *would* have done, so
the rule can be checked against what actually happened before it is trusted.

The rule is a default with exceptions:

1. The **default** is the pair used most in the ``DEFAULT_WINDOW_DAYS`` before
   the task. With no recent history there is no pick.
2. Another pair replaces the default for a task class only when both have at
   least ``MIN_VERIFIED_FOR_RATE`` verified outcomes in that class and the
   other pair is clearly better there:

   * its first-attempt pass rate is higher by ``MIN_RATE_GAIN`` or more; or
   * its pass rate is at least the default's and its cost per verified
     success is lower by ``MIN_COST_SAVING`` or more. Never for a high-stakes
     task class: a cheaper pair is not a reason to switch there.

3. Otherwise the default stays, and the pick says which evidence was missing.

Only verified outcomes count. An agent's own claim that its checks passed is
never evidence for a switch. ``replay`` walks Receipts in time order and makes
each pick from earlier Receipts only, so a pick never sees its own outcome.
"""
from __future__ import annotations

from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from openshard.learning.scoreboard import (
    MIN_VERIFIED_FOR_RATE,
    PairObservation,
    PairRow,
    RowsByClass,
    add_to_rows,
    build_rows,
    pair_observations,
    sorted_rows,
)

SHADOW_VERSION = 1
DEFAULT_WINDOW_DAYS = 30
MIN_RATE_GAIN = 0.15
MIN_COST_SAVING = 0.20
HIGH_STAKES_CLASSES = frozenset({"security", "auth", "payments", "infra", "infrastructure", "migration"})

REASON_NO_HISTORY = "no_recent_history"
REASON_NO_VERIFIED = "default_kept_no_verified_outcomes"
REASON_DEFAULT_UNPROVEN = "default_kept_default_lacks_verified_outcomes"
REASON_NO_RIVAL = "default_kept_no_other_pair_with_enough_evidence"
REASON_NOT_BETTER = "default_kept_no_pair_clearly_better"
REASON_HIGHER_RATE = "switch_higher_first_attempt_pass_rate"
REASON_CHEAPER = "switch_cheaper_at_same_or_better_pass_rate"
SWITCH_REASONS = frozenset({REASON_HIGHER_RATE, REASON_CHEAPER})

Pair = tuple[str, str | None]


def pair_label(pair: Pair | None) -> str:
    if pair is None:
        return "none"
    return f"{pair[0]} · {pair[1] or 'model not recorded'}"


@dataclass(frozen=True)
class ShadowPick:
    task_category: str
    default: Pair | None
    pick: Pair | None
    reason: str
    high_stakes: bool
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def switched(self) -> bool:
        return self.reason in SWITCH_REASONS

    def to_dict(self) -> dict[str, Any]:
        def pair(p: Pair | None) -> dict[str, str | None] | None:
            return None if p is None else {"agent": p[0], "model": p[1]}

        return {
            "task_category": self.task_category,
            "default": pair(self.default),
            "pick": pair(self.pick),
            "switched": self.switched,
            "reason": self.reason,
            "high_stakes": self.high_stakes,
            "evidence": self.evidence,
        }


def _window_start(at: datetime) -> datetime:
    return at - timedelta(days=DEFAULT_WINDOW_DAYS)


def _most_used(uses: dict[Pair, tuple[int, datetime]]) -> Pair | None:
    """The pair with the most uses, then the latest use, then the first in *uses*.

    *uses* maps each pair to (uses, last used), in the order the window first saw them.
    """
    return max(uses, key=lambda p: uses[p]) if uses else None


def default_pair(prior: list[PairObservation], at: Any = None) -> Pair | None:
    """The pair used most in the window before *at* (ties: the most recently used)."""
    if not prior:
        return None
    recent = [(o.pair, o.timestamp) for o in prior if o.timestamp is not None]
    if at is not None:
        cutoff = _window_start(at)
        recent = [(pair, used) for pair, used in recent if used >= cutoff]
    counts = Counter(pair for pair, _ in recent)
    last_used = dict(recent)  # prior is in time order
    return _most_used({p: (n, last_used[p]) for p, n in counts.items()})


def _row_evidence(row: PairRow) -> dict[str, Any]:
    return {
        "agent": row.agent,
        "model": row.model,
        "verified": row.verified,
        "first_attempt_pass_rate": row.first_attempt_pass_rate,
        "cost_per_verified_success_usd": row.cost_per_verified_success_usd,
    }


def pick_pair(prior: list[PairObservation], task_category: str | None, at: Any = None) -> ShadowPick:
    """The pick for a task of *task_category*, from Receipts recorded before it."""
    category = task_category or "unclassified"
    rows = [r for r in build_rows(prior) if r.task_category == category]
    return _decide(category, default_pair(prior, at), rows)


def _decide(category: str, default: Pair | None, rows: list[PairRow]) -> ShadowPick:
    """The rule itself, given the default pair and the rows of the task's own class."""
    high_stakes = category in HIGH_STAKES_CLASSES
    if default is None:
        return ShadowPick(category, None, None, REASON_NO_HISTORY, high_stakes)

    proven = [r for r in rows if r.verified >= MIN_VERIFIED_FOR_RATE]
    if not any(r.verified for r in rows):
        return ShadowPick(category, default, default, REASON_NO_VERIFIED, high_stakes)
    base = next((r for r in proven if (r.agent, r.model) == default), None)
    if base is None:
        return ShadowPick(category, default, default, REASON_DEFAULT_UNPROVEN, high_stakes,
                          {"pairs_with_enough_evidence": [_row_evidence(r) for r in proven]})
    rivals = [r for r in proven if (r.agent, r.model) != default]
    if not rivals:
        return ShadowPick(category, default, default, REASON_NO_RIVAL, high_stakes,
                          {"default": _row_evidence(base)})

    base_rate = base.first_attempt_pass_rate or 0.0
    base_cost = base.cost_per_verified_success_usd
    best: tuple[tuple[int, float, float], PairRow, str] | None = None
    for r in rivals:
        rate = r.first_attempt_pass_rate or 0.0
        cost = r.cost_per_verified_success_usd
        reason: str | None = None
        if rate - base_rate >= MIN_RATE_GAIN:
            reason = REASON_HIGHER_RATE
        elif (not high_stakes and rate >= base_rate and cost is not None and base_cost
              and cost <= base_cost * (1 - MIN_COST_SAVING)):
            reason = REASON_CHEAPER
        if reason is None:
            continue
        # Prefer a pass-rate win over a cost win, then the higher rate, then the lower cost.
        rank = (1 if reason == REASON_HIGHER_RATE else 0, rate, -(cost if cost is not None else float("inf")))
        if best is None or rank > best[0]:
            best = (rank, r, reason)
    evidence = {"default": _row_evidence(base), "considered": [_row_evidence(r) for r in rivals]}
    if best is None:
        return ShadowPick(category, default, default, REASON_NOT_BETTER, high_stakes, evidence)
    _, winner, reason = best
    return ShadowPick(category, default, (winner.agent, winner.model), reason, high_stakes,
                      {**evidence, "picked": _row_evidence(winner)})


class _RunningPrior:
    """``pick_pair`` over a history that only grows, without re-reading it for every pick.

    Observations are added, and picks asked for, in time order
    (``pair_observations``), so a use that has left the window never comes back.
    """

    def __init__(self) -> None:
        self._rows: RowsByClass = {}
        # Each pair's dated uses still inside the window, as (position, timestamp).
        self._recent: dict[Pair, deque[tuple[int, datetime]]] = {}
        self._added = 0

    def add(self, o: PairObservation) -> None:
        add_to_rows(self._rows, o)
        if o.timestamp is not None:
            self._recent.setdefault(o.pair, deque()).append((self._added, o.timestamp))
        self._added += 1

    def _default(self, at: datetime | None) -> Pair | None:
        if at is not None and self._recent:
            cutoff = _window_start(at)
            for pair, uses in list(self._recent.items()):
                while uses and uses[0][1] < cutoff:
                    uses.popleft()
                if not uses:
                    del self._recent[pair]
        first_seen = sorted(self._recent.items(), key=lambda item: item[1][0][0])
        return _most_used({pair: (len(uses), uses[-1][1]) for pair, uses in first_seen})

    def pick(self, task_category: str | None, at: datetime | None) -> ShadowPick:
        category = task_category or "unclassified"
        rows = sorted_rows(self._rows.get(category, {}).values())
        return _decide(category, self._default(at), rows)


@dataclass(frozen=True)
class ReplayStep:
    receipt_id: str
    timestamp: str | None
    actual: Pair
    pick: ShadowPick
    verified_success: bool | None

    @property
    def agreed(self) -> bool | None:
        return None if self.pick.pick is None else self.pick.pick == self.actual

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "timestamp": self.timestamp,
            "actual": {"agent": self.actual[0], "model": self.actual[1]},
            "agreed": self.agreed,
            "verified_success": self.verified_success,
            **self.pick.to_dict(),
        }


@dataclass
class ReplayReport:
    steps: list[ReplayStep]

    @property
    def reasons(self) -> dict[str, int]:
        return dict(Counter(s.pick.reason for s in self.steps))

    @property
    def switches(self) -> list[ReplayStep]:
        return [s for s in self.steps if s.pick.switched]

    def to_dict(self) -> dict[str, Any]:
        picked = [s for s in self.steps if s.pick.pick is not None]
        return {
            "version": SHADOW_VERSION,
            "mode": "shadow",
            "receipts": len(self.steps),
            "picks_made": len(picked),
            "agreed_with_actual": sum(1 for s in picked if s.agreed),
            "switches": len(self.switches),
            "reasons": self.reasons,
            "rule": {
                "default_window_days": DEFAULT_WINDOW_DAYS,
                "min_verified_for_rate": MIN_VERIFIED_FOR_RATE,
                "min_rate_gain": MIN_RATE_GAIN,
                "min_cost_saving": MIN_COST_SAVING,
                "high_stakes_classes": sorted(HIGH_STAKES_CLASSES),
            },
            "steps": [s.to_dict() for s in self.steps],
        }


def replay(entries: Iterable[object]) -> ReplayReport:
    """Make the pick for every Receipt from the Receipts before it, in time order."""
    prior = _RunningPrior()
    steps: list[ReplayStep] = []
    for o in pair_observations(entries):
        pick = prior.pick(o.task_category, o.timestamp)
        steps.append(ReplayStep(
            receipt_id=o.receipt_id,
            timestamp=o.timestamp.strftime("%Y-%m-%dT%H:%M:%SZ") if o.timestamp else None,
            actual=o.pair,
            pick=pick,
            verified_success=o.verified_success,
        ))
        prior.add(o)
    return ReplayReport(steps)


__all__ = [
    "DEFAULT_WINDOW_DAYS",
    "HIGH_STAKES_CLASSES",
    "MIN_COST_SAVING",
    "MIN_RATE_GAIN",
    "REASON_CHEAPER",
    "REASON_DEFAULT_UNPROVEN",
    "REASON_HIGHER_RATE",
    "REASON_NOT_BETTER",
    "REASON_NO_HISTORY",
    "REASON_NO_RIVAL",
    "REASON_NO_VERIFIED",
    "SHADOW_VERSION",
    "ReplayReport",
    "ReplayStep",
    "ShadowPick",
    "default_pair",
    "pair_label",
    "pick_pair",
    "replay",
]
