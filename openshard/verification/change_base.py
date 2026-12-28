"""Where one commit's own change to the tests begins.

A session's work is compared with the commit it started on. When the session
then moves to a newer main (a pull, or a fresh branch), that comparison also
holds everything other people merged in between, and their edited tests would
be blamed on this change. The comparison then starts where the work left main.

It moves only that far. Every commit not yet on the remote's main branch stays
in the comparison, whoever made it: a rebased commit is not in the session's
own list, so skipping "commits by others" could skip the one that hid a test.
"""

from __future__ import annotations

from pathlib import Path

from openshard.util.git import is_ancestor, run_git

_REMOTE_MAINS = ("refs/remotes/origin/HEAD", "refs/remotes/origin/main", "refs/remotes/origin/master")


def _left_main_at(root: Path, target: str) -> str | None:
    for ref in _REMOTE_MAINS:
        if (run_git(root, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"]) or "").strip():
            return (run_git(root, ["merge-base", ref, target]) or "").strip() or None
    return None


def tests_base(root: Path, start: str | None, target: str, own: set[str]) -> str | None:
    """The commit to compare *target*'s tests with: *start*, or where the work left a newer main. Never raises.

    *own* is the session's commits. *start* is kept whenever git cannot say,
    when *target* is already on main, when a commit of *own* would be skipped,
    and when main was merged into work that was there before the session.
    """
    if not start:
        return start
    left = _left_main_at(root, target)
    if left is None or left in (start, target) or is_ancestor(root, left, start) is not False:
        return start
    if is_ancestor(root, start, target) is not False and is_ancestor(root, start, left) is not True:
        return start
    skipped = run_git(root, ["rev-list", f"{start}..{left}"])
    if skipped is None or own & set(skipped.split()):
        return start
    return left


__all__ = ["tests_base"]
