"""How a Receipt words its structured verification evidence."""

from __future__ import annotations

from openshard.history.verification import (
    REASON_OUTCOME_NOT_OBSERVED,
    STATUS_FAILED,
    STATUS_NOT_RUN,
    STATUS_PARTIAL,
    STATUS_PASSED,
    VerificationEvidence,
)


def verification_display(ev: VerificationEvidence) -> tuple[str, str]:
    """(checks_display, status) for structured evidence, in the receipt's existing vocabulary.

    The string is part of the synced receipt projection, so it stays
    source-free; renderers add the source label (``checks_label``).
    """
    attempted = ev.checks_attempted
    if ev.status == STATUS_PASSED:
        return (f"{ev.checks_passed}/{attempted} passed" if attempted else "Passed"), "Passed"
    if ev.status == STATUS_FAILED:
        return (f"{ev.checks_passed or 0}/{attempted} passed" if attempted else "Failed"), "Failed"
    if ev.status == STATUS_PARTIAL:
        return (f"{ev.checks_passed or 0}/{attempted} passed, rest unverified" if attempted else "Partial"), "Partial"
    if ev.status == STATUS_NOT_RUN:
        return "Not run", "No checks run"
    if attempted or ev.checks or REASON_OUTCOME_NOT_OBSERVED in ev.incomplete_reasons:
        return "Attempted (unverified)", "Checks attempted, result not verified"
    return "Not recorded", "Not recorded"


__all__ = ["verification_display"]
