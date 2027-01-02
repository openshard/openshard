"""A session's outcome in git: the commits it created and the HEAD it ended on.

Pure helpers for ``claude_hooks``: reading which commits a checkout's reflog
says were *created* (``_reflog_created``), the session's own result commit
when a later agent committed on top (``_own_result_commit``), and carrying a
computed outcome across finalisations (``_merge_git_outcome``,
``_stamp_git_outcome``, ``_stored_git_outcome``). The outcome itself is
computed in ``claude_hooks._session_git_outcome``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from openshard.adapters.claude_transcript_usage import _parse_utc
from openshard.util.git import run_git

# The same value as ``claude_hooks.ATTR_GIT_OBSERVED`` (kept here to avoid an import cycle).
ATTR_GIT_OBSERVED = "git_observed"


_MAX_SESSION_COMMITS = 50


_SHA_RE = re.compile(r"^[0-9a-f]{40,64}$")


def _sha_or_none(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    return value if _SHA_RE.match(value) else None


# Reflog subjects of entries that *create* a new commit in this checkout:
# commit / amend / merge commit, cherry-pick, revert, ``git am``, and a true
# (non-fast-forward) merge or pull ("... Merge made by the 'ort' strategy.").
# A fast-forward ("pull: Fast-forward", "merge x: Fast-forward"), checkout
# or reset only moves HEAD onto existing commits and never qualifies.
# Rebase picks ("rebase (pick)", "pull --rebase (pick)") are excluded too:
# they rewrite commits that may have been made before the session, so they
# are under-counted rather than claimed.
_REFLOG_CREATED_RE = re.compile(
    r"^(?:commit(?: \((?:amend|merge|initial)\))?|cherry-pick|revert|am):"
    r"|^(?:merge|pull)\b[^:]*: Merge made by "
)


def _reflog_created(repo_root: Path) -> dict[str, int] | None:
    """``{sha: reflog unix time}`` for HEAD reflog entries that created a commit, or None. Never raises."""
    out = run_git(repo_root, ["reflog", "show", "--date=unix", "--format=%H%x09%gd%x09%gs", "-n", "500", "HEAD"])
    if not out or not out.strip():
        # No reflog (core.logAllRefUpdates=false, a fresh clone, an error):
        # which commits the session created is unknown, never "none".
        return None
    created: dict[str, int] = {}
    for line in out.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        sha = _sha_or_none(parts[0])
        stamp = re.search(r"@\{(\d+)\}$", parts[1].strip())
        if sha and stamp and _REFLOG_CREATED_RE.match(parts[2]):
            created.setdefault(sha, int(stamp.group(1)))  # newest entry first
    return created


_REFLOG_SWITCH_RE = re.compile(r"^checkout: moving from (\S+) to (\S+)$")
_REFLOG_RENAME_RE = re.compile(r"^Branch: renamed refs/heads/(\S+) to refs/heads/(\S+)$")

# Why a Receipt's changed files are not taken from git (``capture.git_files_unknown_reason``).
FILES_BRANCH_SWITCH_UNKNOWN = "branch_switch_base_unknown"
FILES_GIT_UNAVAILABLE = "git_diff_unavailable"

# git's built-in id for a tree with no files, by the repository's object format.
_EMPTY_TREES = {
    "sha1": "4b825dc642cb6eb9a060e54bf8d69288fbee4904",
    "sha256": "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321",
}


def _empty_start(buf: dict, repo_root: Path) -> str | None:
    """The empty tree when the session began before the repository's first commit, else None. Never raises.

    There is no start HEAD to compare with, but what was committed then is known: nothing.
    Proven by a HEAD that is still unborn, or by the reflog's first entry being the
    repository's first commit, made since the session began; anything else stays unknown.
    """
    started = _parse_utc(buf.get("commits_from") or buf.get("started_at"))
    if _sha_or_none(buf.get("git_head_commit_hash")) is not None or started is None:
        return None
    if run_git(repo_root, ["rev-parse", "--verify", "--quiet", "HEAD"]) is None:
        if not (run_git(repo_root, ["symbolic-ref", "--quiet", "HEAD"]) or "").strip():
            return None  # git can't be read at all
    else:
        log = run_git(repo_root, ["reflog", "show", "--date=unix", "--format=%gd%x09%gs", "-n", "500", "HEAD"])
        stamp = re.search(r"@\{(\d+)\}\tcommit \(initial\):", (log or "").strip().rpartition("\n")[2])
        if stamp is None or int(stamp.group(1)) < int(started.timestamp()):
            return None
    return _EMPTY_TREES.get((run_git(repo_root, ["rev-parse", "--show-object-format"]) or "sha1").strip())


def _commit_range(buf: dict, repo_root: Path, end: str) -> str | None:
    """The ``git log`` range the session's commits are in, or None when where it began is unknown."""
    start = _sha_or_none(buf.get("git_head_commit_hash"))
    if start is not None:
        return f"{start}..{end}"
    return end if _empty_start(buf, repo_root) else None


def _created_commits(
    repo_root: Path, commit_range: str, created: dict[str, int], window: tuple[int, int],
) -> tuple[list[str], bool] | None:
    """``(commits, truncated)``: which of the session's *created* commits are still part of its work.

    *created* is what the reflog says this session made (``{sha: time}``). First those in
    *commit_range* (up to the end HEAD), newest first; then those the agent left on another
    local branch before it switched. One on no branch was amended or thrown away and is not
    counted. *window* bounds the committer time. None when git cannot be read. Never raises.
    """
    log = run_git(repo_root, [
        "log", "--topo-order", f"--max-count={_MAX_SESSION_COMMITS + 1}", "--format=%H %ct", commit_range,
    ])
    if log is None:
        return None
    rows = [r.split() for r in log.splitlines() if r.strip()]
    truncated = len(rows) > _MAX_SESSION_COMMITS
    commits = [sha for sha in _in_window(rows[:_MAX_SESSION_COMMITS], window) if sha in created]
    reachable = {row[0].lower() for row in rows}
    start = commit_range.partition("..")[0] if ".." in commit_range else None
    left = [sha for sha in created if sha not in reachable and not (start and _is_ancestor(repo_root, sha, start))]
    if truncated or not left:
        return commits, truncated  # with a cut list, a commit not in it may simply be older on this branch
    shown = run_git(repo_root, ["log", "--no-walk=unsorted", "--format=%H %ct", *left[:_MAX_SESSION_COMMITS]])
    for sha in _in_window([r.split() for r in (shown or "").splitlines()], window):
        on = run_git(repo_root, ["for-each-ref", "--count=1", "--format=%(refname)", f"--contains={sha}", "refs/heads"])
        if on and on.strip():
            commits.append(sha)
    return commits[:_MAX_SESSION_COMMITS], len(commits) > _MAX_SESSION_COMMITS


def _is_ancestor(repo_root: Path, sha: str, of: str) -> bool:
    """Whether *sha* is *of* or before it: made in the same second the session began, not by it."""
    return run_git(repo_root, ["merge-base", "--is-ancestor", sha, of]) is not None


def _in_window(rows: list[list[str]], window: tuple[int, int]) -> list[str]:
    """The shas of ``sha committer-time`` *rows* whose time is inside *window*."""
    return [sha for row in rows if len(row) == 2 and row[1].isdigit() and window[0] <= int(row[1]) <= window[1]
            and (sha := _sha_or_none(row[0]))]


def _files_base_after_switch(
    repo_root: Path, start: str | None, start_branch: str | None, window: tuple[int, int] | None,
    current: str | None,
) -> tuple[str | None, bool]:
    """``(base, switched)``: the commit the session's file diff starts from. Never raises.

    The start HEAD is the base unless the session ended on a branch it
    switched to. Then the base is HEAD when the reflog first records the
    move onto that branch inside the session *window* (unix seconds), so
    files that differ only between the two branches are never counted as
    this session's work. A recorded rename changes the branch name but
    preserves its base. A switch git cannot place (no reflog, a detached
    HEAD, no move onto the final branch in the window) gives ``(None, True)``:
    the git-observed file set is unknown, never a guess. *current* is
    ``git rev-parse --abbrev-ref HEAD`` now (``HEAD`` when detached).
    """
    out = None
    if window is not None:
        out = run_git(repo_root, ["reflog", "show", "--date=unix", "--format=%H%x09%gd%x09%gs", "-n", "500", "HEAD"])
    lo, hi = window if window is not None else (0, 0)
    # A rename carries the branch's original diff base forward, even after a checkout.
    original = start_branch
    landings: dict[str, str] = {}
    for line in reversed((out or "").splitlines()):
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        sha = _sha_or_none(parts[0])
        stamp = re.search(r"@\{(\d+)\}$", parts[1].strip())
        if not sha or not stamp or not lo <= int(stamp.group(1)) <= hi:
            continue
        subject = parts[2].strip()
        if rename := _REFLOG_RENAME_RE.match(subject):
            old, new = rename.groups()
            if original == old:
                original = new
            elif original == new and old in landings:
                original = None  # forced rename over the original branch
            if old in landings:
                landings[new] = landings.pop(old)
        elif move := _REFLOG_SWITCH_RE.match(subject):
            source, target = move.groups()
            if source != target:
                landings.setdefault(target, sha)
    if current and current != "HEAD":
        if current == original:
            return start, current != start_branch
        if current in landings:
            return landings[current], True
    # GitButler can change the branch without recording a checkout in HEAD's reflog.
    if landings or (current and original and current != original):
        return None, True
    return start, False


def _session_files_base(buf: dict, repo_root: Path, grace: int) -> tuple[str | None, bool]:
    """``(base, known)`` for the session's file diff; records a switch on *buf*. Never raises.

    ``known`` False: the agent changed branch and the reflog cannot say where
    the session's work on the final branch began, so the observed file set
    is unknown (``git_files_unknown_reason``), never a guess.
    """
    base = buf.get("git_head_commit_hash")
    buf.pop("files_base_tree", None)
    if empty := _empty_start(buf, repo_root):
        base = buf["files_base_tree"] = empty
    started = _parse_utc(buf.get("started_at"))
    last = _parse_utc(buf.get("last_activity_at")) or started
    window = None
    if started is not None and last is not None:
        window = (int(started.timestamp()), int(last.timestamp()) + grace)
    start_branch = buf.get("git_branch") if isinstance(buf.get("git_branch"), str) else None
    current = (run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"]) or "").strip() or None
    switched_base, switched = _files_base_after_switch(
        repo_root, _sha_or_none(base), start_branch, window, current)
    buf.pop("files_base_commit", None)
    buf.pop("git_files_unknown_reason", None)
    buf.pop("final_branch", None)
    if switched:
        buf["final_branch"] = _branch_name(current)  # None: the session ended on a detached HEAD
    if not switched:
        return (base if isinstance(base, str) else None), True
    if switched_base is None:
        buf["git_files_unknown_reason"] = FILES_BRANCH_SWITCH_UNKNOWN
        return None, False
    buf["files_base_commit"] = switched_base
    return switched_base, True


def _branch_name(raw: str | None) -> str | None:
    """*raw* (``rev-parse --abbrev-ref HEAD``) as ``collect_git_info`` stores it; None when detached."""
    from openshard.analysis.repo_map import _BRANCH_CAP, _sanitize_meta

    return _sanitize_meta(raw, cap=_BRANCH_CAP) if raw and raw != "HEAD" else None


def _stamp_final_branch(entry: dict, buf: dict) -> None:
    """After a branch switch, the Receipt's ``git_branch`` is the branch the session ended on.

    That is the branch its files were counted on (``capture.files_base_commit``).
    The branch it started on stays in local capture metadata
    (``capture.start_branch``); Platform sync sends the Receipt projection,
    never the raw capture block, so only the local record keeps it.
    """
    if "final_branch" not in buf:
        return
    final = buf.get("final_branch") if isinstance(buf.get("final_branch"), str) else None
    start = buf.get("git_branch") if isinstance(buf.get("git_branch"), str) else None
    entry["git_branch"] = final
    if start != final:
        entry["capture"]["start_branch"] = start


def _recorded_start_branch(entry: dict, capture: dict) -> Any:
    """The branch a recorded session started on: ``capture.start_branch`` after a switch, else ``git_branch``."""
    return capture["start_branch"] if "start_branch" in capture else entry.get("git_branch")


def _stamp_files_base(entry: dict, buf: dict) -> str | None:
    """Record the branch-switch file base (or why it is unknown) on *entry*; return the base."""
    _stamp_final_branch(entry, buf)
    files_base = _sha_or_none(buf.get("files_base_commit"))
    if files_base is not None:
        # Files and lines count from where the session moved onto its final branch.
        entry["capture"]["files_base_commit"] = files_base
    if buf.get("git_files_unknown_reason") == FILES_BRANCH_SWITCH_UNKNOWN:
        entry["capture"]["git_files_unknown_reason"] = FILES_BRANCH_SWITCH_UNKNOWN
    elif _files_unknown(buf, len(entry.get("files_detail") or [])):
        entry["capture"]["git_files_unknown_reason"] = FILES_GIT_UNAVAILABLE
    return files_base or _sha_or_none(buf.get("files_base_tree"))


def _files_unknown(buf: dict, reported: int) -> bool:
    """Git could not list the changed files and the agent named none: how many changed is unknown, not 0."""
    return reported == 0 and isinstance(buf.get("git_files_unknown_reason"), str)


def _files_count_text(buf: dict, count: int) -> str:
    return "changed files not recorded" if _files_unknown(buf, count) else f"{count} file(s) changed"


def _own_result_commit(repo_root: Path, commits: list[str], end: str) -> str | None:
    """The session's last own commit when another session committed on top of it, else None.

    When the end HEAD is one of the session's own commits it is the result
    (``commit_value``). When it is not -- a delegated agent committed after
    this session in the same checkout -- the result is the session's newest
    own commit (``commits`` is topologically ordered, newest first), but only
    when git confirms it is an ancestor of the end HEAD. Unknown stays None.
    """
    if not commits or end in commits:
        return None
    last = commits[0]
    if run_git(repo_root, ["merge-base", "--is-ancestor", last, end]) is None:
        return None
    return last


# Why a Receipt carries no line counts (``capture.lines_not_recorded_reason``).
LINES_NO_BASE_COMMIT = "no_base_commit"
LINES_NO_COMMIT = "no_session_commit"
LINES_BINARY_FILE = "binary_file_changed"
LINES_FILES_TRUNCATED = "changed_files_truncated"
LINES_GIT_UNAVAILABLE = "git_diff_unavailable"
LINES_UNCOMMITTED = "uncommitted_changes_present"


def _session_line_counts(
    repo_root: Path, base: str | None, commit: str | None, paths: list[str], *, truncated: bool = False,
) -> tuple[int | None, int | None, str | None]:
    """``(added, removed, None)`` from ``git diff --numstat base commit -- paths``, else ``(None, None, reason)``."""
    added, removed, _per_file, reason = _session_numstat(repo_root, base, commit, paths, truncated=truncated)
    return added, removed, reason


def _session_numstat(
    repo_root: Path, base: str | None, commit: str | None, paths: list[str], *, truncated: bool = False,
) -> tuple[int | None, int | None, dict[str, dict] | None, str | None]:
    """``(added, removed, per_file, reason)`` from one ``git diff --numstat base commit -- paths``.

    *base* is HEAD when the session started, *commit* the session's own result
    commit (``receipt_evidence.commit_value``) and *paths* the changes counted
    as this session's (the same attribution as ``files_detail``). Unknown
    stays unknown: no base, no commit, a binary file (numstat ``-``), a
    truncated file list, uncommitted changes on those paths or a failed git
    read give no totals, never 0. *per_file* maps each path numstat listed to
    ``{"lines_added", "lines_removed"}`` or ``{"binary": True}`` (paths and
    counts only); it is None whenever the counts are not honest per file
    (only a binary file keeps the others' counts). Never raises.
    """
    if _sha_or_none(base) is None:
        return None, None, None, LINES_NO_BASE_COMMIT
    if _sha_or_none(commit) is None:
        return None, None, None, LINES_NO_COMMIT
    if truncated:
        return None, None, None, LINES_FILES_TRUNCATED
    if not paths:
        return 0, 0, {}, None  # git observed the range; nothing in it is this session's
    pathspec = ["--", *(f":(literal){p}" for p in paths)]
    # This session's paths still differing from *commit* (tracked edits or
    # untracked files) are work the commit range cannot count: unknown, not
    # an undercount presented as the total.
    pending = run_git(repo_root, ["diff", "--name-only", "-z", str(commit), *pathspec])
    untracked = run_git(repo_root, ["ls-files", "--others", "--exclude-standard", "-z", *pathspec])
    if pending is None or untracked is None:
        return None, None, None, LINES_GIT_UNAVAILABLE
    if pending.strip("\0").strip() or untracked.strip("\0").strip():
        return None, None, None, LINES_UNCOMMITTED
    out = run_git(repo_root, ["diff", "--numstat", "-z", "--no-renames", "--no-ext-diff", str(base), str(commit), *pathspec])
    if out is None:
        return None, None, None, LINES_GIT_UNAVAILABLE
    per_file: dict[str, dict] = {}
    for row in out.split("\0"):
        if not row.strip():
            continue
        cols = row.split("\t", 2)
        if len(cols) < 3:
            continue
        if cols[0] == "-" or cols[1] == "-":
            per_file[cols[2]] = {"binary": True}
        elif cols[0].isdigit() and cols[1].isdigit():
            per_file[cols[2]] = {"lines_added": int(cols[0]), "lines_removed": int(cols[1])}
        else:
            return None, None, None, LINES_GIT_UNAVAILABLE
    if any(p not in per_file for p in paths):
        # git counted nothing for a path it was asked about (a name stored cut short):
        # its lines are unknown, never 0.
        return None, None, None, LINES_GIT_UNAVAILABLE
    if any(c.get("binary") for c in per_file.values()):
        return None, None, per_file, LINES_BINARY_FILE
    return (sum(c["lines_added"] for c in per_file.values()), sum(c["lines_removed"] for c in per_file.values()),
            per_file, None)


def _stamp_line_counts(
    entry: dict, repo_root: Path, changed_files: list[dict], files_source: str, files_truncated: bool,
    base: str | None = None,
) -> None:
    """``lines_added`` / ``lines_removed`` between the session's base and own commit, or the reason they are unknown.

    The same numstat also stamps each of this session's ``files_detail``
    entries git listed with its own counts (or ``binary``); excluded files
    and files git did not list carry none.
    """
    from openshard.history.receipt_evidence import base_commit_value, commit_value

    per_file: dict[str, dict] | None = None
    added: int | None
    removed: int | None
    reason: str | None
    if files_source != "git_diff_inferred":
        added, removed, reason = None, None, LINES_GIT_UNAVAILABLE
    else:
        paths = [f["path"] for f in changed_files if isinstance(f.get("path"), str)]
        added, removed, per_file, reason = _session_numstat(
            repo_root, base or base_commit_value(entry), commit_value(entry), paths, truncated=files_truncated,
        )
    entry["lines_added"] = added
    entry["lines_removed"] = removed
    if reason is not None:
        entry["capture"]["lines_not_recorded_reason"] = reason
    if per_file and isinstance(entry.get("files_detail"), list):
        own = {id(f) for f in changed_files}
        entry["files_detail"] = [
            {**f, **per_file[f["path"]]} if id(f) in own and f.get("path") in per_file else f
            for f in entry["files_detail"]
        ]


def _stamp_agent_files_in_git(changes_block: dict, changed_files: list[dict], files_source: str) -> None:
    """``changes.agent_reported_in_git``: agent-reported files git's diff also listed.

    ``agent_reported`` and ``git_observed`` are exclusive attributions (who
    is credited), not evidence levels: a file the agent's hook reported is
    ``agent_reported`` even when git shows it changed, and ``git_observed``
    means git alone, actor not established. When the counted files came
    from git (``git_diff_inferred``), every one was in the session's diff,
    so this records that the agent-reported ones are git-backed too. Absent
    when the list is the hook's own (git unavailable) or none were reported:
    old records and the fallback are unchanged, and nothing is upgraded.
    """
    if files_source != "git_diff_inferred":
        return
    n = sum(1 for f in changed_files if f.get("attribution") == "agent_reported")
    if n:
        changes_block["agent_reported_in_git"] = n


def _files_attr_text(changes_block: dict) -> str:
    """The summary's `` Files: ...`` sentence for a hook-captured session's ``changes`` block."""
    reported = changes_block["agent_reported"]
    also = " (also in git diff)" if reported and changes_block.get("agent_reported_in_git") == reported else ""
    text = f" Files: {reported} agent-reported{also}, {changes_block['git_observed']} git-observed"
    if changes_block.get("pre_existing_excluded"):
        text += f", {changes_block['pre_existing_excluded']} pre-existing excluded"
    if changes_block.get("other_session_excluded"):
        text += f", {changes_block['other_session_excluded']} other-session excluded"
    if changes_block.get("other_commit_excluded"):
        text += f", {changes_block['other_commit_excluded']} other-agent-commit excluded"
    return text + "."


def _merge_git_outcome(fresh: dict | None, stored: object) -> dict | None:
    """*fresh* with what an earlier outcome for this session already established.

    A failed git read (*fresh* None -- e.g. Claude Code tearing the session
    down at SessionEnd) keeps the stored outcome instead of dropping it; an
    unknown commit set at the same end HEAD keeps the stored one; a pull
    request found earlier for a commit still in the session's set is kept
    when this lookup found none (``gh`` failing, offline). Never invents a
    commit or a PR the earlier, attributed outcome did not hold.
    """
    prior = stored if isinstance(stored, dict) and _sha_or_none(stored.get("end_head")) else None
    if fresh is None:
        return dict(prior) if prior is not None else None
    if prior is None:
        return fresh
    merged = dict(fresh)
    if merged.get("commits") is None and isinstance(prior.get("commits"), list) and (
        prior.get("end_head") == merged.get("end_head")
    ):
        merged["commits"] = list(prior["commits"])
        merged["truncated"] = bool(prior.get("truncated"))
        if prior.get("result") in merged["commits"]:
            merged["result"] = prior["result"]
    prior_pr = prior.get("pull_request")
    if (
        "pull_request" not in merged and isinstance(prior_pr, dict) and isinstance(prior_pr.get("url"), str)
        and prior_pr.get("head") in (merged.get("commits") or [])
    ):
        merged["pull_request"] = dict(prior_pr)
    return merged


def _stamp_git_outcome(entry: dict, buf: dict) -> None:
    """Persist the finalisation-time git outcome (``_session_git_outcome``) on *entry*."""
    outcome = buf.get("git_outcome")
    if not isinstance(outcome, dict) or _sha_or_none(outcome.get("end_head")) is None:
        return
    entry["git_end_head"] = outcome["end_head"]
    commits = outcome.get("commits")
    if isinstance(commits, list):
        entry["session_commits"] = {
            "source": ATTR_GIT_OBSERVED,
            "shas": [c for c in commits if _sha_or_none(c)][:_MAX_SESSION_COMMITS],
            "truncated": bool(outcome.get("truncated")),
        }
        if outcome.get("result") in entry["session_commits"]["shas"]:
            # The session's own last commit, an ancestor of a later agent's end HEAD.
            entry["session_commits"]["result"] = outcome["result"]
    pr = outcome.get("pull_request")
    if isinstance(pr, dict) and isinstance(pr.get("url"), str):
        entry["pull_request"] = {k: pr.get(k) for k in ("url", "number", "head", "source")}


def _stored_git_outcome(entry: dict) -> dict | None:
    """The git outcome a persisted record carries (rebuilt buffers keep it until re-finalised)."""
    end = _sha_or_none(entry.get("git_end_head"))
    if end is None:
        return None
    outcome: dict[str, Any] = {"source": ATTR_GIT_OBSERVED, "end_head": end, "commits": None, "truncated": False}
    block = entry.get("session_commits")
    if isinstance(block, dict) and isinstance(block.get("shas"), list):
        outcome["commits"] = [c for c in block["shas"] if _sha_or_none(c)]
        outcome["truncated"] = bool(block.get("truncated"))
        if block.get("result") in outcome["commits"]:
            outcome["result"] = block["result"]
    pr = entry.get("pull_request")
    if isinstance(pr, dict) and isinstance(pr.get("url"), str):
        outcome["pull_request"] = dict(pr)
    return outcome
