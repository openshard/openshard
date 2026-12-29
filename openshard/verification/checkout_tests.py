"""The test comparison for checks that ran in the user's own checkout.

``openshard verify`` and an OSN run's own check run where the user works,
while the automatic re-run works on an isolated copy of one commit. The
question is the same for all of them: did the change weaken its own tests,
and do the tests as they were still pass? Without it here, a re-run held back
over its tests was cleared by typing ``openshard verify``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openshard.verification.change_base import tests_base
from openshard.verification.commit_run import session_commits, test_changes
from openshard.verification.original_tests import original_tests
from openshard.verification.post_session import CheckRun, TreeState, build_attestation, tree_state


def attest_checkout(repo_root: Path, entry: dict, results: list[CheckRun], *, before: TreeState, started_at: str,
                    timeout: float) -> dict:
    """The attestation of checks that just ran in this checkout, with what the change did to its tests."""
    after = tree_state(repo_root)
    completed_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return build_attestation(entry, results, before=before, after=after, started_at=started_at, completed_at=completed_at,
                             **checkout_comparison(repo_root, entry, before, results, timeout=timeout))


def checkout_comparison(repo_root: Path, entry: dict, before: TreeState, results: list[CheckRun], *,
                        timeout: float) -> dict[str, Any]:
    """The test arguments of ``build_attestation`` for what is checked out now, or ``{}`` when nothing can be compared.

    A clean checkout is compared as its commit, anything else as a snapshot of
    its content. ``{}`` when *entry* changed nothing here, or its start is not
    known: someone else's commit is never held against this Receipt.
    """
    from openshard.history.receipt_evidence import base_commit_value
    from openshard.verification.snapshot_run import take_snapshot

    if before.head is None:
        return {}
    own = session_commits(entry)
    base = base_commit_value(entry)
    target = before.head
    if before.dirty is not False:
        snap = take_snapshot(repo_root)
        if snap is None:
            return {}
        if snap.tree != snap.base_tree:
            target = snap.commit
            base = base or snap.base
    if base == target:
        base = None
    if base is None and target not in own:
        return {}
    start = tests_base(repo_root, base, target, own)
    return {
        "test_changes": test_changes(repo_root, start, target),
        "original_tests": original_tests(repo_root, start, target, results, timeout=timeout, ran_in_place=True),
        "tests_compared": True,
    }


__all__ = ["attest_checkout", "checkout_comparison"]
