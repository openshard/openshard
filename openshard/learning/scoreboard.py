"""Scoreboard: how each agent-and-model pair did, by task class, from Receipts.

    Receipts -> observations -> one row per (agent, model, task class)

A model's results depend on the agent that ran it, so the unit here is the
pair ("Claude Code + claude-opus-5-5"), never the model alone. Each row keeps
three kinds of outcome apart, because they are not the same evidence:

* **verified**: a pass or fail Openshard observed itself, or an independent
  system reported (the same rule ``openshard learn signals`` uses);
* **claimed**: the agent's own report of its checks. Counted, never promoted;
* **unchecked**: no check outcome was observed at all.

Rates and cost per verified success are computed from verified outcomes only,
and only when the row has enough of them (``MIN_VERIFIED_FOR_RATE``). Cost per
verified success additionally needs every Receipt in the row to carry a cost:
a missing cost is unknown, never zero. Nothing here ranks pairs or recommends
one; ``openshard.learning.shadow`` reads these rows to say what it would pick.

Derived at read time. Receipts are never modified.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from openshard.history.verification import (
    SOURCE_AGENT_REPORTED,
    STATUS_FAILED,
    STATUS_PASSED,
    derive_verification,
)
from openshard.learning.signals import (
    MIN_COST_SAMPLES,
    Observation,
    median,
    observe,
    strength_for,
)

SCOREBOARD_VERSION = 1
MIN_VERIFIED_FOR_RATE = 5
ALL_CLASSES = "all"

AGENT_OPENSHARD_RUN = "openshard_run"
AGENT_NATIVE = "openshard_native"
_NATIVE_EXECUTORS = frozenset({"osn_loop", "native"})
_HOOK_SUFFIX = "_hooks"


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _str(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def agent_for(entry: dict) -> str:
    """The agent that did the work, as the Receipt names it.

    Capture Receipts name their agent (``capture.agent``) or their hook source
    (``claude_code_hooks`` -> ``claude_code``). Openshard's own loop is
    ``openshard_native``; older ``openshard run`` records, which name no
    executor, are ``openshard_run``.
    """
    agent = _str(_dict(entry.get("capture")).get("agent"))
    if agent:
        return agent
    executor = _str(entry.get("executor"))
    if executor in _NATIVE_EXECUTORS:
        return AGENT_NATIVE
    if executor and executor.endswith(_HOOK_SUFFIX):
        return executor[: -len(_HOOK_SUFFIX)]
    if executor and executor not in ("direct", "staged"):
        return executor
    return AGENT_OPENSHARD_RUN


def claimed_outcome_for(entry: dict) -> str | None:
    """``passed`` / ``failed`` when the only check outcome is the agent's own report, else None."""
    evidence = derive_verification(entry)
    if evidence.source != SOURCE_AGENT_REPORTED:
        return None
    if evidence.status == STATUS_PASSED:
        return "passed"
    if evidence.status == STATUS_FAILED:
        return "failed"
    return None


@dataclass(frozen=True)
class PairObservation:
    """One Receipt as the scoreboard sees it."""

    agent: str
    model: str | None
    task_category: str | None
    repo: str | None
    timestamp: datetime | None
    receipt_id: str
    verified_success: bool | None
    first_attempt_passed: bool | None  # None when the outcome was not verified
    claimed: str | None  # passed | failed | None
    cost_usd: float | None
    duration_seconds: float | None
    session_id: str | None = None

    @property
    def pair(self) -> tuple[str, str | None]:
        return (self.agent, self.model)


def pair_observation(entry: object) -> PairObservation | None:
    if not isinstance(entry, dict):
        return None
    obs: Observation | None = observe(entry)
    if obs is None:
        return None
    verified = obs.verified_success
    first: bool | None = None
    if verified is not None:
        # A verified pass counts as first-attempt only when no retry was observed.
        first = bool(verified) and obs.retried is not True and len(obs.attempts) <= 1
    model = obs.first_model or obs.final_model
    return PairObservation(
        agent=agent_for(entry),
        model=None if model in (None, "unknown") else model,
        task_category=obs.task_category,
        repo=obs.repo,
        timestamp=obs.timestamp,
        receipt_id=obs.receipt_id,
        verified_success=verified,
        first_attempt_passed=first,
        claimed=None if verified is not None else claimed_outcome_for(entry),
        cost_usd=obs.cost_usd,
        duration_seconds=obs.duration_seconds,
        session_id=_str(_dict(entry.get("capture")).get("session_id")),
    )


@dataclass
class PairRow:
    agent: str
    model: str | None
    task_category: str  # a task class, or ``all``
    receipts: int = 0
    verified_passed: int = 0
    verified_failed: int = 0
    first_attempt_passed: int = 0
    claimed_passed: int = 0
    claimed_failed: int = 0
    unchecked: int = 0
    cost_known: int = 0
    cost_total_usd: float = 0.0
    last_seen: datetime | None = None
    _costs: list[float] = field(default_factory=list, repr=False)
    _durations: list[float] = field(default_factory=list, repr=False)

    def add(self, o: PairObservation) -> None:
        self.receipts += 1
        if o.verified_success is True:
            self.verified_passed += 1
        elif o.verified_success is False:
            self.verified_failed += 1
        elif o.claimed == "passed":
            self.claimed_passed += 1
        elif o.claimed == "failed":
            self.claimed_failed += 1
        else:
            self.unchecked += 1
        if o.first_attempt_passed:
            self.first_attempt_passed += 1
        if o.cost_usd is not None:
            self.cost_known += 1
            self.cost_total_usd += o.cost_usd
            self._costs.append(o.cost_usd)
        if o.duration_seconds is not None:
            self._durations.append(o.duration_seconds)
        if o.timestamp and (self.last_seen is None or o.timestamp > self.last_seen):
            self.last_seen = o.timestamp

    @property
    def verified(self) -> int:
        return self.verified_passed + self.verified_failed

    @property
    def has_rate(self) -> bool:
        return self.verified >= MIN_VERIFIED_FOR_RATE

    @property
    def first_attempt_pass_rate(self) -> float | None:
        return round(self.first_attempt_passed / self.verified, 4) if self.has_rate else None

    @property
    def verified_pass_rate(self) -> float | None:
        return round(self.verified_passed / self.verified, 4) if self.has_rate else None

    @property
    def cost_per_verified_success_usd(self) -> float | None:
        """Everything the row spent, over its verified passes. None unless every cost is known."""
        if self.verified_passed < MIN_COST_SAMPLES or self.cost_known != self.receipts:
            return None
        return round(self.cost_total_usd / self.verified_passed, 6)

    @property
    def cost_basis(self) -> str:
        if self.cost_per_verified_success_usd is not None:
            return "all_receipts_costed"
        if self.verified_passed < MIN_COST_SAMPLES:
            return "too_few_verified_successes"
        return "some_costs_unknown"

    @property
    def median_cost_usd(self) -> float | None:
        return median(self._costs)

    @property
    def strength(self) -> str:
        return strength_for(self.verified)

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent": self.agent,
            "model": self.model,
            "task_category": self.task_category,
            "receipts": self.receipts,
            "verified": self.verified,
            "verified_passed": self.verified_passed,
            "verified_failed": self.verified_failed,
            "first_attempt_passed": self.first_attempt_passed,
            "first_attempt_pass_rate": self.first_attempt_pass_rate,
            "verified_pass_rate": self.verified_pass_rate,
            "claimed_passed": self.claimed_passed,
            "claimed_failed": self.claimed_failed,
            "unchecked": self.unchecked,
            "cost_known": self.cost_known,
            "cost_total_usd": round(self.cost_total_usd, 6) if self.cost_known else None,
            "median_cost_usd": self.median_cost_usd,
            "cost_per_verified_success_usd": self.cost_per_verified_success_usd,
            "cost_basis": self.cost_basis,
            "median_duration_seconds": median(self._durations),
            "strength": self.strength,
            "last_seen": self.last_seen.strftime("%Y-%m-%dT%H:%M:%SZ") if self.last_seen else None,
        }


@dataclass
class Scoreboard:
    rows: list[PairRow]
    receipts: int
    receipts_with_verified_outcome: int
    receipts_claimed_only: int
    receipts_unchecked: int
    unreadable: int = 0
    since_days: int | None = None
    # Agent sessions whose cost appears on Receipts in more than one repository.
    # Receipts written before one repository owned a session's usage can each
    # carry the session's spend, so totals across repositories may count it twice.
    sessions_costed_in_several_repos: int = 0

    def row(self, agent: str, model: str | None, task_category: str = ALL_CLASSES) -> PairRow | None:
        for r in self.rows:
            if (r.agent, r.model, r.task_category) == (agent, model, task_category):
                return r
        return None

    def rows_for(self, task_category: str = ALL_CLASSES) -> list[PairRow]:
        return [r for r in self.rows if r.task_category == task_category]

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": SCOREBOARD_VERSION,
            "receipts": self.receipts,
            "receipts_with_verified_outcome": self.receipts_with_verified_outcome,
            "receipts_claimed_only": self.receipts_claimed_only,
            "receipts_unchecked": self.receipts_unchecked,
            "unreadable": self.unreadable,
            "since_days": self.since_days,
            "sessions_costed_in_several_repos": self.sessions_costed_in_several_repos,
            "min_verified_for_rate": MIN_VERIFIED_FOR_RATE,
            "min_verified_successes_for_cost": MIN_COST_SAMPLES,
            "rows": [r.to_dict() for r in self.rows],
        }


def pair_observations(entries: Iterable[object]) -> list[PairObservation]:
    """Scoreboard observations in time order (undated Receipts first, in file order)."""
    out = [o for o in (pair_observation(e) for e in entries) if o is not None]
    floor = datetime.min.replace(tzinfo=UTC)
    out.sort(key=lambda o: o.timestamp or floor)
    return out


RowsByClass = dict[str, dict[tuple[str, str | None], PairRow]]


def add_to_rows(rows: RowsByClass, o: PairObservation) -> None:
    """Count *o* in its pair's ``all`` row and in its task-class row."""
    for category in (ALL_CLASSES, o.task_category or "unclassified"):
        by_pair = rows.setdefault(category, {})
        if o.pair not in by_pair:
            by_pair[o.pair] = PairRow(agent=o.agent, model=o.model, task_category=category)
        by_pair[o.pair].add(o)


def sorted_rows(rows: Iterable[PairRow]) -> list[PairRow]:
    return sorted(
        rows,
        key=lambda r: (r.task_category != ALL_CLASSES, r.task_category, -r.receipts, r.agent, r.model or ""),
    )


def build_rows(observations: Iterable[PairObservation]) -> list[PairRow]:
    rows: RowsByClass = {}
    for o in observations:
        add_to_rows(rows, o)
    return sorted_rows(r for by_pair in rows.values() for r in by_pair.values())


def build_scoreboard(
    entries: Iterable[object],
    *,
    now: datetime | None = None,
    since_days: int | None = None,
    unreadable: int = 0,
) -> Scoreboard:
    observations = pair_observations(entries)
    if since_days is not None:
        cutoff = (now or datetime.now(UTC)) - timedelta(days=since_days)
        observations = [o for o in observations if o.timestamp is not None and o.timestamp >= cutoff]
    verified = sum(1 for o in observations if o.verified_success is not None)
    claimed = sum(1 for o in observations if o.verified_success is None and o.claimed)
    costed_repos: dict[str, set[str | None]] = {}
    for o in observations:
        if o.session_id and o.cost_usd:
            costed_repos.setdefault(o.session_id, set()).add(o.repo)
    return Scoreboard(
        rows=build_rows(observations),
        receipts=len(observations),
        receipts_with_verified_outcome=verified,
        receipts_claimed_only=claimed,
        receipts_unchecked=len(observations) - verified - claimed,
        unreadable=unreadable,
        since_days=since_days,
        sessions_costed_in_several_repos=sum(1 for repos in costed_repos.values() if len(repos) > 1),
    )


__all__ = [
    "AGENT_NATIVE",
    "AGENT_OPENSHARD_RUN",
    "ALL_CLASSES",
    "MIN_VERIFIED_FOR_RATE",
    "SCOREBOARD_VERSION",
    "PairObservation",
    "PairRow",
    "Scoreboard",
    "add_to_rows",
    "agent_for",
    "build_rows",
    "build_scoreboard",
    "claimed_outcome_for",
    "pair_observation",
    "pair_observations",
    "sorted_rows",
]
