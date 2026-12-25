"""The commit ``openshard osn run --commit`` and ``osn apply --commit`` make of a verified result."""
from __future__ import annotations

from pathlib import Path

_COMMIT_TITLE_CAP = 72


def _commit_title(task: str, entry: dict) -> str:
    """A commit title from what the run recorded: the executor's final note, else the plan summary,
    else the task's first sentence, cut at a word boundary."""
    loop: dict = entry["osn_loop"] if isinstance(entry.get("osn_loop"), dict) else {}
    candidates: list[str] = []
    for attempt in reversed(loop.get("attempts") or []):
        note = attempt.get("final_note") if isinstance(attempt, dict) else None
        if isinstance(note, str) and note.strip():
            candidates.append(note)
            break
    plan: dict = loop["plan"] if isinstance(loop.get("plan"), dict) else {}
    if isinstance(plan.get("summary"), str) and plan["summary"].strip():
        candidates.append(plan["summary"])
    candidates.append(task)
    for text in candidates:
        clean = " ".join(text.split())
        first = clean.split(". ")[0].rstrip(".")
        if len(first) <= _COMMIT_TITLE_CAP and first:
            return first
        words = first.split()
        out: list[str] = []
        for w in words:
            if len(" ".join([*out, w])) > _COMMIT_TITLE_CAP - 1:
                break
            out.append(w)
        if out:
            return " ".join(out).rstrip(",;:(`'\"") + "…"
    return "OSN change"


def _commit_promoted(repo_root: Path, files: list[str], task: str, entry: dict) -> dict:
    """Commit exactly the promoted *files* on the current branch. Never raises.

    Returns ``{"sha", "branch", "files", "reason"}``: ``sha`` is None with a
    reason when nothing was committed (nothing staged, git identity missing,
    a hook refused). Only the promoted paths are staged and committed, so
    unrelated local changes, staged ones included, are never swept in; what
    the person had staged stays staged.
    """
    from openshard.util.git import run_git

    title = _commit_title(task, entry)
    receipt_id = entry.get("receipt_id") or ""
    task_text = " ".join(task.split())
    message = (
        f"{title}\n\nTask: {task_text}\n\n"
        f"Made by Openshard Native (OSN) from an isolated, verified copy.\nReceipt: {receipt_id}\n"
    )
    branch = (run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"]) or "").strip() or None
    record: dict = {"sha": None, "branch": branch, "files": list(files), "reason": None}
    if run_git(repo_root, ["add", "--", *files]) is None:
        record["reason"] = "git_add_failed"
        return record
    staged = run_git(repo_root, ["diff", "--cached", "--name-only", "--", *files])
    if staged is None or not staged.strip():
        record["reason"] = "nothing_staged"
        return record
    try:
        import subprocess

        proc = subprocess.run(
            ["git", "commit", "-q", "-F", "-", "--only", "--", *files], cwd=str(repo_root), input=message, text=True,
            capture_output=True, timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        record["reason"] = f"git_commit_failed:{type(exc).__name__}"
        return record
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        record["reason"] = "git_commit_refused:" + (tail[-1][:120] if tail else f"exit {proc.returncode}")
        return record
    sha = (run_git(repo_root, ["rev-parse", "HEAD"]) or "").strip().lower()
    record["sha"] = sha if len(sha) >= 40 else None
    if record["sha"] is None:
        record["reason"] = "head_unreadable_after_commit"
    return record


def _attach_commit(entry: dict, commit_record: dict | None) -> None:
    """Record the commit OpenShard created on the Receipt, in the shape capture uses for git-observed commits."""
    if not commit_record or not commit_record.get("sha"):
        if commit_record:
            entry["osn_commit"] = {"attempted": True, "sha": None, "reason": commit_record.get("reason")}
        return
    sha = commit_record["sha"]
    entry["git_end_head"] = sha
    entry["session_commits"] = {"source": "git_observed", "shas": [sha], "truncated": False}
    entry["osn_commit"] = {
        "attempted": True, "sha": sha, "branch": commit_record.get("branch"),
        "files": list(commit_record.get("files") or []), "source": "openshard_committed",
    }
