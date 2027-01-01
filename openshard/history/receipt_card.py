"""The Receipt card ``openshard last`` prints: Receipt v2, the dashboard's design, as text.

One short card with the same rows, words, order and verdict as the Receipt on
the Platform: who and where, what changed, Proof, Control, Cost, then the
verdict last, where a till receipt puts its total. Everything else stays in
``openshard last --more`` and ``--full``.

The card never says more than the record does:

* **VERIFIED** needs a pass observed beyond the agent (an Openshard re-run or
  CI) on the very commit this Receipt recorded, with no known gap in the
  record. Anything less is **NEEDS REVIEW** and the line under it says why.
* A value that was not recorded says so. It is never shown as zero.
* A row that would only say "nothing here" is left out, but a warning never
  is: failed checks, findings, watch signs and capture gaps get their own
  ``LOOK AT`` section when there are any.

Pure: no I/O and no colour codes. Each line is a list of ``(text, tone)``
spans; ``openshard.cli.receipt_card`` paints them.
"""

from __future__ import annotations

import hashlib
import textwrap
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from openshard.history.capture_completeness import COMPLETENESS_INCOMPLETE, gaps_display
from openshard.history.verification_truth import (
    BASIS_CI,
    BASIS_POST_SESSION,
    STATE_AGENT_REPORTED_FAILED,
    STATE_AGENT_REPORTED_PASSED,
    STATE_VERIFIED_FAILED,
    STATE_VERIFIED_PARTIAL,
    STATE_VERIFIED_PASSED,
    VerificationTruth,
    interpret_receipt,
)

if TYPE_CHECKING:
    from openshard.history.shard_contract import ShardReceipt

WIDTH = 60
MIN_WIDTH = 40  # below this a terminal wraps the lines; the words still all print

KIND_PROOF = "proof"
KIND_CONTROL = "control"
KIND_ROUTING = "routing"

VERIFIED = "VERIFIED"
NEEDS_REVIEW = "NEEDS REVIEW"
FAILED = "FAILED"
BLOCKED = "BLOCKED"
AWAITING_APPROVAL = "AWAITING APPROVAL"
IN_PROGRESS = "IN PROGRESS"
CHECKING = "CHECKING NOW"

_VERDICT_STYLE: dict[str, tuple[str, str]] = {
    VERIFIED: ("✓", "good"),
    NEEDS_REVIEW: ("◐", "warn"),
    FAILED: ("✕", "bad"),
    BLOCKED: ("✕", "bad"),
    AWAITING_APPROVAL: ("◷", "warn"),
    IN_PROGRESS: ("◷", "warn"),
    CHECKING: ("◷", ""),
}
_KIND_TONE = {KIND_PROOF: "good", KIND_CONTROL: "warn", KIND_ROUTING: "info"}
_RECORDED_WORDS = {
    "openshard_routed": "Run by Openshard",
    "external_observed": "As it happened",
    "github_observed": "From GitHub",
    "historical_import": "Imported",
}
_BILLING_WORDS = {"subscription": "covered by your subscription", "api_billed": "billed to your API key"}
_ASCII = str.maketrans({"·": "|", "✓": "+", "◐": "!", "✕": "x", "◷": "~", "−": "-", "→": "->", "↳": ">",
                        "─": "-", "━": "=", "…": "~", "█": "|", "▌": "|", "–": "-", "—": "-"})

Span = tuple[str, str]
Line = list[Span]


@dataclass(frozen=True)
class Verdict:
    label: str
    reason: str


@dataclass
class _Card:
    width: int = WIDTH
    lines: list[Line] = field(default_factory=list)

    def add(self, *spans: Span) -> None:
        self.lines.append(list(spans))

    def rule(self, char: str = "─", tone: str = "muted") -> None:
        self.add((char * self.width, tone))

    def row(self, label: str, value: str, tone: str = "", sub: str | None = None) -> None:
        """Label on the left, value on the right; a value too long for the line goes under its label."""
        value = _fit(value, self.width)
        gap = self.width - len(label) - len(value)
        if gap >= 2:
            self.add((label, "muted"), (" " * gap, ""), (value, tone))
        else:
            self.add((label, "muted"))
            self.add((value.rjust(self.width), tone))
        if sub:
            self.add((_fit(sub, self.width).rjust(self.width), "muted"))

    def section(self, label: str, quiet: str | None = None) -> None:
        self.rule()
        gap = self.width - len(label) - len(quiet or "")
        self.add((label, "head"), (" " * max(gap, 1), ""), (quiet or "", "muted"))

    def centre(self, text: str, tone: str) -> None:
        for part in textwrap.wrap(text, self.width) or [""]:
            self.add((part.center(self.width).rstrip(), tone))


# ---------------------------------------------------------------------------
# Words and numbers
# ---------------------------------------------------------------------------


def _fit(text: str, width: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def compact_count(n: int) -> str:
    """``1.2k``, ``81k``, ``12.3M``, as the dashboard writes them."""
    if n < 1000:
        return str(n)
    if n < 1_000_000:
        shown = f"{n / 1000:.1f}" if n < 10_000 else f"{n / 1000:.0f}"
        return "1M" if shown == "1000" else shown.removesuffix(".0") + "k"
    if n < 1_000_000_000:
        shown = f"{n / 1_000_000:.1f}" if n < 100_000_000 else f"{n / 1_000_000:.0f}"
        return shown.removesuffix(".0") + "M"
    return f"{n / 1_000_000_000:.1f}".removesuffix(".0") + "B"


def money(usd: float, estimate: bool) -> str:
    """Three places under a dollar, two above it, four under ten cents."""
    if 0 < usd < 0.1:
        shown = f"{usd:.4f}"
    elif usd < 1:
        shown = f"{usd:.3f}"
        shown = shown[:-1] if shown.endswith("0") else shown
    else:
        shown = f"{usd:,.2f}"
    return f"{'~' if estimate else ''}${shown}"


def duration(seconds: float) -> str:
    whole = int(round(seconds))
    if whole < 60:
        return f"{whole}s" if whole else "under 1s"
    minutes, secs = divmod(whole, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def _when(created_at: str) -> str:
    try:
        stamp = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return str(created_at or "time not recorded")
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone()
    return stamp.strftime("%Y-%m-%d · %H:%M:%S")


def _receipt_number(receipt: ShardReceipt) -> str:
    rid = (receipt.receipt_id or "").removeprefix("rcpt_")
    return f"#{rid[:8].upper()}" if rid else f"#{_shard_number(receipt)}"


def _shard_number(receipt: ShardReceipt) -> str:
    return receipt.shard_id.removeprefix("shard-").upper()


def _agent_name(receipt: ShardReceipt) -> str:
    return receipt.agent.removesuffix(" (external)")


def _model_names(receipt: ShardReceipt) -> list[str]:
    from openshard.history.shard_contract import display_model_name

    ids = _dict(_dict(receipt.usage).get("model")).get("models")
    names = [display_model_name(m) for m in ids if isinstance(m, str) and m] if isinstance(ids, list) else []
    if not names:
        names = [model for _stage, model in receipt.model_stages if model]
    shown = receipt.model_display
    if not names and shown and shown.lower() not in ("not recorded", "unknown"):
        names = [shown]
    return list(dict.fromkeys(n.removeprefix("Claude ") for n in names))


# ---------------------------------------------------------------------------
# Verdict
# ---------------------------------------------------------------------------


def _commit_state(receipt: ShardReceipt, truth: VerificationTruth) -> str:
    """Whether the evidence is about the commit this Receipt recorded: ``bound``, ``other`` or ``none``."""
    commit = _dict(receipt.recorded_evidence).get("commit")
    if not isinstance(commit, str) or not commit or not truth.artifact_sha:
        return "none"
    a, b = commit.lower(), truth.artifact_sha.lower()
    return "bound" if a.startswith(b) or b.startswith(a) else "other"


def _count_words(truth: VerificationTruth) -> str:
    if truth.checks_passed is None or not truth.checks_attempted:
        return ""
    noun = "check" if truth.checks_attempted == 1 else "checks"
    return f"{truth.checks_passed}/{truth.checks_attempted} {noun}"


def _incomplete(receipt: ShardReceipt) -> bool:
    return _dict(receipt.capture_completeness).get("status") == COMPLETENESS_INCOMPLETE


def _approval_state(receipt: ShardReceipt) -> str | None:
    text = (receipt.approval or "").lower()
    if not text.startswith("required"):
        return None
    if "denied" in text:
        return "denied"
    return "granted" if "granted" in text else "pending"


def _stopped_on_error(receipt: ShardReceipt) -> bool:
    reasons = _dict(receipt.capture_completeness).get("reasons")
    return any(isinstance(r, dict) and r.get("kind") == "stopped_on_error" for r in reasons or [])


def _running(receipt: ShardReceipt) -> bool:
    ended = _dict(_dict(receipt.recorded_evidence).get("session")).get("ended") is True
    return not ended and (receipt.task_completion or "").lower().startswith("in progress")


def _signature_invalid(signature: str | None) -> bool:
    return bool(signature) and str(signature).lower().startswith("invalid")


def verdict_of(receipt: ShardReceipt, *, checking: bool = False, signature: str | None = None) -> Verdict:
    """The one line a person acts on, by the dashboard's rules.

    *checking* is true while an Openshard re-run for this Receipt is under way:
    the answer is seconds off, so the card says that instead of asking for a review.
    *signature* is the signature's wording (``signature_label``): a seal that does
    not hold means the record cannot be trusted, whatever checks it lists.
    """
    verdict = _settled_verdict(receipt)
    if _signature_invalid(signature) and verdict.label != BLOCKED:
        return Verdict(FAILED, "The record does not match its signature")
    if checking and verdict.label == NEEDS_REVIEW and not _incomplete(receipt):
        return Verdict(CHECKING, "Openshard is checking this work · ask again in a moment")
    return verdict


def _settled_verdict(receipt: ShardReceipt) -> Verdict:
    truth = interpret_receipt(receipt)
    approval = _approval_state(receipt)
    if approval == "pending":
        return Verdict(AWAITING_APPROVAL, "Waiting on an approver")
    if approval == "denied":
        return Verdict(BLOCKED, "Approval denied")
    if truth.integrity_mismatch:
        return Verdict(FAILED, "A record does not match its checksum")
    if truth.state in (STATE_VERIFIED_FAILED, STATE_AGENT_REPORTED_FAILED):
        return Verdict(FAILED, "A check failed")
    if _stopped_on_error(receipt) and truth.state != STATE_VERIFIED_PASSED:
        return Verdict(NEEDS_REVIEW, "The agent stopped on an error before it finished")
    if _running(receipt):
        return Verdict(IN_PROGRESS, "The agent has not finished this turn")
    if truth.state == STATE_VERIFIED_PASSED:
        return _passed_verdict(receipt, truth)
    unproven = _unproven_reason(receipt, truth)
    if unproven:
        return Verdict(NEEDS_REVIEW, unproven)
    if truth.state == STATE_AGENT_REPORTED_PASSED:
        return Verdict(NEEDS_REVIEW, "Only the agent says the checks passed")
    if truth.checks_attempted and truth.checks_passed is None:
        return Verdict(NEEDS_REVIEW, "Work recorded · test results not captured")
    if truth.checks_attempted:
        return Verdict(NEEDS_REVIEW, "Some check results were not captured")
    return Verdict(NEEDS_REVIEW, "No checks recorded")


def _rerun_reasons(receipt: ShardReceipt) -> list[str]:
    return _incomplete_reasons(_dict(receipt.post_session_verification))


def _incomplete_reasons(rerun: dict[str, Any]) -> list[str]:
    return _dict(rerun.get("verification")).get("incomplete_reasons") or []


def _hollow(receipt: ShardReceipt, truth: VerificationTruth) -> bool:
    """Openshard re-ran the tests and none passed, whatever the agent's own run said."""
    return truth.basis != BASIS_CI and "hollow_pass" in _rerun_reasons(receipt)


def _unproven_reason(receipt: ShardReceipt, truth: VerificationTruth) -> str | None:
    """Why checks that exited 0 still prove nothing, or None. CI evidence stands on its own where it decides."""
    if truth.basis == BASIS_CI:
        return None
    reasons = _rerun_reasons(receipt)
    if truth.state == STATE_VERIFIED_PARTIAL:  # a later pass may not have answered the one that was held back
        reasons = [r for item in _dict(receipt.post_session_verification).get("evidence") or [] for r in _incomplete_reasons(_dict(item))] + reasons
    if "tests_weakened" in reasons:
        return "Checks passed · but this change weakened its own tests"
    if "original_tests_failed" in reasons:
        return "Checks passed · but the original tests fail on this change"
    if _hollow(receipt, truth):
        return "The test command finished, but no test passed"
    return None


def _passed_verdict(receipt: ShardReceipt, truth: VerificationTruth) -> Verdict:
    if _incomplete(receipt):
        return Verdict(NEEDS_REVIEW, "Checks verified · some session evidence was not captured")
    binding = _commit_state(receipt, truth)
    if binding == "bound":
        counts = _count_words(truth)
        text = f"Checks passed · {counts}" if counts else "Checks passed and were confirmed beyond the agent"
        original = _dict(_dict(receipt.post_session_verification).get("original_tests")).get("status")
        return Verdict(VERIFIED, text + (" · original tests not run" if original == "not_run" else ""))
    if truth.basis not in (BASIS_CI, BASIS_POST_SESSION):
        return Verdict(NEEDS_REVIEW, "Checks passed in the session · not re-run")
    if binding == "other":
        return Verdict(NEEDS_REVIEW, "Checks passed on a different commit")
    if _dict(receipt.recorded_evidence).get("commit"):
        return Verdict(NEEDS_REVIEW, "Checks passed on a re-run · not tied to the commit")
    if truth.artifact_sha:  # committed after the session ended, so nothing here ties that commit to it
        return Verdict(NEEDS_REVIEW, f"Checks passed on commit {truth.artifact_sha[:7]} · not tied to this session")
    return Verdict(NEEDS_REVIEW, "Checks passed on a re-run · no commit recorded")


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


def card_kind(receipt: ShardReceipt) -> str:
    """Control when a gate or policy acted, Routing when Openshard chose the models, else Proof."""
    evidence = _dict(receipt.recorded_evidence)
    acted = any(isinstance(p, dict) and (p.get("decision") in ("deny", "ask") or p.get("approval_required") is True)
                for p in receipt.policy_decisions)
    if _approval_state(receipt) or acted or _dict(evidence.get("agent_budgets")).get("limit_reached"):
        return KIND_CONTROL
    origin = receipt.shard.origin if receipt.shard is not None else None
    models = {model.lower() for _stage, model in receipt.model_stages}
    if origin == "openshard_routed" and len(models) > 1:
        return KIND_ROUTING
    if _dict(evidence.get("adaptive_routing")).get("applied") is True:
        return KIND_ROUTING
    return KIND_PROOF


def _header(card: _Card, receipt: ShardReceipt, kind: str) -> None:
    title = f"{kind.upper()} RECEIPT"
    card.rule("━", _KIND_TONE[kind])
    card.add(("OPENSHARD", "head"), (" " * (card.width - 9 - len(title)), ""), (title, "head"))
    card.add((f"Receipt {_receipt_number(receipt)}", "strong"))
    card.add((_when(receipt.created_at), "muted"))
    session = _dict(_dict(receipt.recorded_evidence).get("session"))
    turn = session.get("turn_index")
    if session.get("receipt_scope") == "turn" and isinstance(turn, int) and turn > 1:
        card.add((f"Turn {turn} of this session", "muted"))


def _identity(card: _Card, receipt: ShardReceipt, kind: str) -> None:
    card.rule()
    for part in textwrap.wrap(receipt.task_title or receipt.task_short or "Task not recorded", card.width)[:2]:
        card.add((part, "strong"))
    card.row("Agent", _agent_name(receipt))
    names = _model_names(receipt)
    if kind == KIND_ROUTING:
        card.row("Strategy", receipt.strategy, sub=" → ".join(stage for stage, _m in receipt.model_stages) or None)
    if not names:
        card.row("Model", "Not recorded", "muted")
    else:
        card.row("Model", names[0] if len(names) == 1 else f"{len(names)} models · see Cost")
    effort = _dict((receipt.recorded_evidence or {}).get("runtime_configuration")).get("effort")
    if effort in ("low", "medium", "high", "xhigh", "max"):
        card.row("Reasoning effort", effort)
    repo = (receipt.repo_identity or "").split("/", 1)[-1] or receipt.repo
    if repo and kind != KIND_ROUTING:
        card.row("Repo", repo)
    if receipt.branch and kind != KIND_ROUTING:
        card.row("Branch", receipt.branch)
    if receipt.owner:
        card.row("Owner", receipt.owner)


def _tests(receipt: ShardReceipt) -> tuple[str, str]:
    truth = interpret_receipt(receipt)
    if _hollow(receipt, truth):
        return "None passed on re-run", "warn"
    passed, attempted = truth.checks_passed, truth.checks_attempted
    if not attempted:
        return "None recorded", "muted"
    from openshard.history.verification_view import attempt_counts, counts_phrase

    failed = truth.checks_failed or 0
    counts = attempt_counts(receipt.verification)
    if truth.basis not in (BASIS_CI, BASIS_POST_SESSION) and counts and counts != (passed, failed):
        return counts_phrase(*counts, attempted), ""
    known = (passed or 0) + failed
    devin = _agent_name(receipt) == "Devin"
    if not known:
        if devin:
            return f"{attempted} check(s) · no attributable exit code", "warn"
        return f"{attempted} ran · results not captured", "warn"
    extra = ""
    if attempted > known:
        reason = "without an attributable exit code" if devin else "without a result"
        extra = f" · {attempted - known} {reason}"
    tone = "bad" if failed else "good" if truth.basis in (BASIS_CI, BASIS_POST_SESSION) else ""
    return f"{passed or 0} / {known} passing{extra}", tone


def _work(card: _Card, receipt: ShardReceipt) -> None:
    from openshard.history.receipt_render import lines_changed_display

    evidence = _dict(receipt.recorded_evidence)
    unknown = evidence.get("git_files_unknown_reason")
    card.row("Files modified", "Not recorded" if unknown else str(receipt.files_changed), "muted" if unknown else "")
    paths = [d["path"] for d in receipt.files_detail if isinstance(d, dict) and isinstance(d.get("path"), str)]
    if paths and not unknown:
        shown = [PurePosixPath(p.replace("\\", "/")).name for p in paths[:3]]
        more = max(receipt.files_changed - len(shown), 0)
        card.add((_fit("↳ " + " · ".join(shown) + (f" · +{more}" if more else ""), card.width), "muted"))
    known = receipt.diff_added is not None and receipt.diff_removed is not None
    card.row("Lines changed", lines_changed_display(receipt), "" if known else "muted")
    if receipt.duration_seconds:
        card.row("Duration", duration(receipt.duration_seconds))
    elif _agent_name(receipt) == "Devin":
        card.row("Duration", "Not recorded", "muted")
    card.row("Tests", *_tests(receipt))
    url, commit = evidence.get("pr_url"), evidence.get("commit")
    if isinstance(url, str) and url:
        card.row("PR", f"#{url.rstrip('/').rsplit('/', 1)[-1]}")
        card.add((_fit(url.removeprefix("https://"), card.width).rjust(card.width), ""))
    else:
        card.row("PR", "Not opened", "muted", sub=f"Commit {commit[:7]}" if isinstance(commit, str) and commit else "no commit recorded")


def _checked_by(receipt: ShardReceipt) -> tuple[str, str]:
    truth = interpret_receipt(receipt)
    if truth.basis == BASIS_CI:
        return "CI", ""
    if truth.basis == BASIS_POST_SESSION or _hollow(receipt, truth):
        return "Openshard re-run", ""
    if not truth.checks_attempted:
        return "Nobody · no checks recorded", "muted"
    if truth.session_source == "directly_observed":
        return "Openshard only · no CI run", "warn"
    return "Only the agent itself", "warn"


def _proof(card: _Card, receipt: ShardReceipt, signature: str | None) -> None:
    card.section("PROOF")
    origin = receipt.shard.origin if receipt.shard is not None else None
    recorded = _RECORDED_WORDS.get(origin or "")
    card.row("Recorded", recorded or "Not recorded", "" if recorded else "muted")
    tamper = {"valid": ("Passed", "good"), "mismatch": ("Failed", "bad")}.get(receipt.integrity_status, ("Not recorded", "muted"))
    card.row("Tamper check", *tamper)
    if signature and _signature_invalid(signature):
        card.row("Signature", signature, "bad")
    card.row("Tests checked by", *_checked_by(receipt))


def _control(card: _Card, receipt: ShardReceipt, kind: str) -> None:
    rules = [p for p in receipt.policy_decisions if isinstance(p, dict)]
    card.section("CONTROL", None if rules or kind == KIND_CONTROL else "no policy set")
    if receipt.risk and receipt.risk.lower() not in ("not recorded", "unknown"):
        card.row("Risk", receipt.risk)
    if receipt.sandbox and receipt.sandbox.lower() not in ("not recorded", "unknown"):
        card.row("Sandbox", receipt.sandbox)
    if _approval_state(receipt):
        card.row("Approval", receipt.approval, "bad" if _approval_state(receipt) == "denied" else "")
    base = _dict(receipt.recorded_evidence).get("base_commit")
    if isinstance(base, str) and base:
        card.row("Rollback", f"Ready · back to {base[:7]}")
    else:
        card.row("Rollback", "Not recorded", "muted")
    for rule in rules[:3]:
        reason = rule.get("reason") or rule.get("message")
        card.row("Policy", str(rule.get("decision") or "recorded"), "bad" if rule.get("decision") == "deny" else "warn",
                 sub=str(reason) if reason else None)


def _token_line(receipt: ShardReceipt) -> str | None:
    tokens = _dict(_dict(receipt.usage).get("tokens"))

    def pick(name: str, flat: int | None) -> int | None:
        value = tokens.get(name)
        return value if isinstance(value, int) else flat

    cached = [n for n in (pick("cache_read", receipt.tokens_cache_read), pick("cache_write", receipt.tokens_cache_creation)) if n is not None]
    sides = [(pick("input", receipt.tokens_input), "in"), (pick("output", receipt.tokens_output), "out"),
             (sum(cached) if cached else None, "cached")]
    parts = [f"{compact_count(n)} {word}" for n, word in sides if n is not None]
    return " · ".join(parts) or None


def _context_line(block: dict[str, Any]) -> str | None:
    """How full the agent's context window was at its last request, or None when no request was read."""
    from openshard.history.context_window import percent_full

    tokens, window = block.get("tokens"), block.get("window_tokens")
    if not isinstance(tokens, int):
        return None
    percent = percent_full(block)
    if percent is None or not isinstance(window, int):
        return f"context window: {tokens:,} tokens at the last request"
    return f"context window: {percent}% full at the last request ({tokens:,} of {window:,} tokens)"


def _cost(card: _Card, receipt: ShardReceipt, kind: str) -> None:
    cost = _dict(_dict(receipt.usage).get("cost"))
    usd = cost.get("usd") if isinstance(cost.get("usd"), (int, float)) else receipt.cost_raw
    billing = _dict(receipt.recorded_evidence).get("billing_basis")
    # API-key usage at list price is the bill; anything else we priced ourselves is an estimate.
    estimate = cost.get("status") != "observed" and billing != "api_billed"
    names = _model_names(receipt)
    head = f"MODELS ROUTED · {len(names)}" if kind == KIND_ROUTING else "COST · AT API RATES" if usd is not None and estimate else "COST"
    if usd is not None and cost.get("complete") is False:
        head += " · PARTIAL"
    card.section(head, _BILLING_WORDS.get(str(billing)))
    if kind == KIND_ROUTING:
        for stage, model in receipt.model_stages:
            card.row(stage, model)
    left_out = _dict(receipt.recorded_evidence).get("unpriced_models")
    amount = "Not recorded" if usd is None else ("at least " if left_out else "") + money(float(usd), estimate)
    card.row(" + ".join(names) if names and len(" + ".join(names)) < 40 else "Total", amount, "muted" if usd is None else "strong")
    tokens = _token_line(receipt)
    missing = "tokens not recorded"
    if _dict(receipt.recorded_evidence).get("tokens_not_recorded_reason") == "agent_does_not_report_usage":
        missing = "this agent does not report tokens or price"
    card.add((tokens or missing, "muted"))
    if context := _context_line(_dict(_dict(receipt.recorded_evidence).get("context_window"))):
        card.add((context, "muted"))
    if usd is not None and isinstance(left_out, list) and left_out:
        from openshard.history.shard_contract import display_model_name

        verb = "has" if len(left_out) == 1 else "have"
        card.add((f"{' and '.join(display_model_name(m) for m in left_out)} {verb} no list price", "muted"))


def _test_change_lines(receipt: ShardReceipt) -> list[str]:
    """What the change did to its own tests, and whether the originals still pass."""
    rerun = _dict(receipt.post_session_verification)
    changes, original = _dict(rerun.get("test_changes")), _dict(rerun.get("original_tests"))
    out: list[str] = []
    message, asked = changes.get("message"), original.get("status")
    if isinstance(message, str) and changes.get("kind") != "edited":
        out.append(f"Tests weakened: {message}")
    if asked == "failed":
        names = original.get("failed_tests") or []
        out.append("Original tests fail on this change" + (f": {', '.join(names[:3])}" if names else ""))
    elif isinstance(message, str) and changes.get("kind") == "edited" and asked != "passed":
        # The originals passing answers the question an edited expectation raises.
        out.append(f"Tests edited: {message}")
    if asked == "not_run":
        out.append("The original tests could not be run on this change")
    return out


def _warnings(receipt: ShardReceipt, unsafe_findings: int) -> list[str]:
    """What a person should not miss, one line each. Empty for an ordinary Receipt."""
    evidence = _dict(receipt.recorded_evidence)
    truth = interpret_receipt(receipt)
    out = [f"Failed: {name}" for name in truth.failed_checks]
    if truth.state == STATE_VERIFIED_FAILED and truth.claim_status == "passed":
        out.append("The agent said the checks passed")
    changes = _test_change_lines(receipt)
    out += changes
    # The re-run compared the tests themselves; the session's own note about them would say it twice.
    out += [s["message"] for s in evidence.get("gaming_signals") or [] if isinstance(s, dict) and isinstance(s.get("message"), str)
            and not (changes and s.get("kind") == "test_files_weakened")]
    out += [f"{f.severity}: {f.message}" for f in receipt.findings if f.severity in ("Critical", "High")][:5]
    secrets = sum(1 for c in receipt.evidence_capsules if c.kind == "secret_scan")
    if secrets:
        out.append(f"{secrets} possible secret{'s' if secrets != 1 else ''} found")
    if unsafe_findings and truth.integrity != "mismatch":
        out.append("This record holds content Openshard should never store: see openshard proof last")
    runtime = _dict(evidence.get("runtime_configuration"))
    if "bypassPermissions" in (runtime.get("permission_mode"), *(runtime.get("permission_modes_seen") or [])):
        out.append("The agent ran with permission prompts turned off")
    if receipt.error_message and receipt.error_class:
        out.append(receipt.error_message)
    if _incomplete(receipt):
        out.append(f"Missing from the record: {gaps_display(receipt.capture_completeness or {})}")
    return out


def _look_at(card: _Card, receipt: ShardReceipt, unsafe_findings: int) -> None:
    items = _warnings(receipt, unsafe_findings)
    if not items:
        return
    card.section("LOOK AT")
    for item in items:
        wrapped = textwrap.wrap(item, card.width - 2)[:3]
        for i, part in enumerate(wrapped):
            card.add(("- " if i == 0 else "  ", "warn"), (part, ""))


def _barcode(seed: str) -> str:
    """Decoration only, as on the dashboard: the same Receipt always draws the same bars."""
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return "".join("█▌ ▌"[b % 4] + ("▌" if b & 64 else " ") for b in digest[:17]).strip()


def _footer(card: _Card, receipt: ShardReceipt, checking: bool, signature: str | None = None) -> None:
    verdict = verdict_of(receipt, checking=checking, signature=signature)
    glyph, tone = _VERDICT_STYLE[verdict.label]
    card.rule("━", "muted")
    card.centre(f"{glyph} {verdict.label}", f"{tone} strong")
    card.centre(verdict.reason, "")
    card.centre(_barcode(receipt.receipt_id or receipt.shard_id), "muted")
    card.centre("More detail: openshard last --more", "")


def build_card(receipt: ShardReceipt, *, signature: str | None = None, unsafe_findings: int = 0,
               checking: bool = False, columns: int | None = None) -> list[Line]:
    """The card for *receipt* as styled lines, in the order Receipt v2 gives each kind."""
    card = _Card(width=WIDTH if columns is None else max(MIN_WIDTH, min(WIDTH, columns)))
    kind = card_kind(receipt)
    _header(card, receipt, kind)
    _identity(card, receipt, kind)
    if kind == KIND_CONTROL:
        _control(card, receipt, kind)
        card.rule()
        _work(card, receipt)
        _proof(card, receipt, signature)
        _cost(card, receipt, kind)
    elif kind == KIND_ROUTING:
        _cost(card, receipt, kind)
        card.rule()
        _work(card, receipt)
        _proof(card, receipt, signature)
    else:
        card.rule()
        _work(card, receipt)
        _proof(card, receipt, signature)
        _control(card, receipt, kind)
        _cost(card, receipt, kind)
    _look_at(card, receipt, unsafe_findings)
    _footer(card, receipt, checking, signature)
    return card.lines


def plain_text(lines: list[Line], *, unicode_ok: bool = True) -> str:
    """The card without colour; ASCII only when the terminal cannot print the glyphs."""
    text = "\n".join("".join(part for part, _tone in line).rstrip() for line in lines)
    return text if unicode_ok else text.translate(_ASCII).encode("ascii", "replace").decode("ascii")


__all__ = [
    "AWAITING_APPROVAL",
    "BLOCKED",
    "CHECKING",
    "FAILED",
    "IN_PROGRESS",
    "NEEDS_REVIEW",
    "VERIFIED",
    "Verdict",
    "WIDTH",
    "build_card",
    "card_kind",
    "plain_text",
    "verdict_of",
]
