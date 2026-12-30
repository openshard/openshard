"""The exit code of ``openshard verify --strict``.

0 means only this: every check ran and passed, and nothing on the Receipt
still holds the result back. A script or CI job that reads only
the exit code must never take "needs review" for a pass.
"""

from __future__ import annotations

from openshard.history.verification import STATUS_FAILED, STATUS_PASSED

EXIT_VERIFIED = 0
EXIT_FAILED = 1
EXIT_UNRESOLVED = 2


def strict_exit_code(results: list, summary: dict, entry: dict, history_dir) -> int:
    """1 when an executed check failed; 2 when the run, or the Receipt after it, is anything but verified; else 0."""
    if any(r.status == "failed" for r in results):
        return EXIT_FAILED
    if not results or any(r.status in ("skipped", "unknown") for r in results):
        return EXIT_UNRESOLVED
    block = summary.get("verification") or {}
    if block.get("status") == STATUS_FAILED:
        return EXIT_FAILED
    if block.get("status") != STATUS_PASSED:
        return EXIT_UNRESOLVED
    return EXIT_UNRESOLVED if still_held(entry, history_dir) else EXIT_VERIFIED


def still_held(entry: dict, history_dir) -> bool:
    """Whether the Receipt reads as held back or failed even though the newest evidence is a pass.

    A pass does not answer a re-run held back over its tests when CI ran the
    same edited tests, or when the pass never compared them.
    """
    from openshard.history.verification_truth import (
        STATE_VERIFIED_FAILED,
        STATE_VERIFIED_PARTIAL,
        interpret_evidence,
    )
    from openshard.verification.post_session import latest_for_entry, load_attestations

    later = latest_for_entry(entry, load_attestations(history_dir, entry))
    state = interpret_evidence(entry.get("verification"), post_session_verification=later).state
    return state in (STATE_VERIFIED_PARTIAL, STATE_VERIFIED_FAILED)


def strict_line(exit_code: int) -> str | None:
    """What ``--strict`` says about its exit code, or None for a pass."""
    if exit_code == EXIT_FAILED:
        return "Strict: an executed check failed (exit 1)."
    if exit_code == EXIT_UNRESOLVED:
        return ("Strict: not verified. A check could not run, nothing was run, "
                "or the result needs a person to look (exit 2).")
    return None


__all__ = ["EXIT_FAILED", "EXIT_UNRESOLVED", "EXIT_VERIFIED", "still_held", "strict_exit_code", "strict_line"]
