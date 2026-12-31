"""Where one commit's own change to the tests begins.

A session's work is compared with the commit it started on. When the session
then moves to a newer main (a pull, or a fresh branch), that comparison also
holds everything other people merged in between, and their edited tests would
be blamed on this change. The comparison then starts where the work left main,
or, when main was merged into work the session was continuing, from that earlier
work joined with main. A session that switched from one branch to another one
has the same problem with the work on the branch it left, so there too the
comparison starts where the new branch left main.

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


def _switched_branch(root: Path, start: str, target: str) -> bool:
    """Whether *start* is the untouched work of another branch, not an earlier version of *target*'s own.

    A rewritten branch (amend, rebase, reset) once pointed at *start*, or its remote copy still holds it: a test
    dropped that way is this change's doing, so only a branch git knows never held *start* counts as another one.
    """
    def holding(sha: str) -> set[str] | None:
        refs = run_git(root, ["for-each-ref", f"--contains={sha}", "--format=%(refname:lstrip=2)", "refs/heads"])
        return None if refs is None else set(refs.split())

    mine, others = holding(target), holding(start)
    remote = run_git(root, ["for-each-ref", f"--contains={start}", "--format=%(refname:lstrip=3)", "refs/remotes"])
    if not mine or not others or remote is None or mine & (others | set(remote.split())):
        return False
    for branch in mine:
        past = run_git(root, ["reflog", "show", "--format=%H", f"refs/heads/{branch}"])
        if not past or start in past.split():
            return False
    return True


def tests_base(root: Path, start: str | None, target: str, own: set[str]) -> str | None:
    """The commit or tree to compare *target*'s tests with (see module docstring). Never raises.

    *own* is the session's commits. *start* is kept whenever git cannot say,
    when *target* is already on main, when a commit of *own* would be skipped,
    and when the earlier work and main conflict.
    """
    if not start:
        return start
    left = _left_main_at(root, target)
    if left is None or left in (start, target):
        return start
    if is_ancestor(root, left, start) is not False:
        return left if is_ancestor(root, start, target) is False and _switched_branch(root, start, target) else start
    skipped = run_git(root, ["rev-list", f"{start}..{left}"])
    if skipped is None or own & set(skipped.split()):
        return start
    if is_ancestor(root, start, target) is False or is_ancestor(root, start, left):
        return left
    return _joined(root, start, left) or start


__all__ = ["tests_base"]
