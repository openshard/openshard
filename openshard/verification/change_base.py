"""Where one commit's own change to the tests begins.

A session's work is compared with the commit it started on. When the session
then moves to a newer main (a pull, or a fresh branch), that comparison also
holds everything other people merged in between, and their edited tests would
be blamed on this change. The comparison then starts where the work left main,
or, when main was merged into work the session was continuing, from that earlier
work joined with main.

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


def _joined(root: Path, start: str, left: str) -> str | None:
    """The tree of *start* with main as of *left* merged in, or None when they conflict or git is older than 2.38.

    Writes the merged files to git's object store, where nothing refers to them: no branch, index or file changes.
    """
    lines = (run_git(root, ["merge-tree", "--write-tree", "--no-messages", start, left]) or "").split()
    return lines[0] if len(lines) == 1 else None


def tests_base(root: Path, start: str | None, target: str, own: set[str]) -> str | None:
    """The commit or tree to compare *target*'s tests with (see module docstring). Never raises.

    *own* is the session's commits. *start* is kept whenever git cannot say,
    when *target* is already on main, when a commit of *own* would be skipped,
    and when the earlier work and main conflict.
    """
    if not start:
        return start
    left = _left_main_at(root, target)
    if left is None or left in (start, target) or is_ancestor(root, left, start) is not False:
        return start
    skipped = run_git(root, ["rev-list", f"{start}..{left}"])
    if skipped is None or own & set(skipped.split()):
        return start
    if is_ancestor(root, start, target) is False or is_ancestor(root, start, left):
        return left
    return _joined(root, start, left) or start


__all__ = ["tests_base"]
