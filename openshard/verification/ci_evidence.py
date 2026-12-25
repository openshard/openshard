"""Independent CI evidence for a Shard: an exact-commit verdict, attached as an attestation.

``openshard verify`` gives a Receipt an outcome OpenShard observed itself
(``directly_observed``). A CI system that ran the repository's checks on the
same commit is stronger still: it is independent of the agent *and* of the
machine OpenShard ran on (``independently_verified`` / ``ci_report``).

    commit X exists and OpenShard has evidence X is this Shard's artifact
    -> ask the forge for the check runs of exactly X
    -> every run reported for X is classified (never a run for another SHA)
    -> the verdict is appended to ``.openshard/verifications.jsonl`` as a
       ``ci_verification`` attestation naming the receipt and bound to X

Which commit
------------
A hook Receipt records HEAD at session *start*, not the commit the session
produced, so the artifact must be established by OpenShard:

* the commit of the newest bound ``openshard verify`` re-run for the receipt
  (OpenShard saw a clean tree at that commit and tested it), else
* HEAD, when the working tree is a clean commit that descends from the
  session's start commit and is not that commit itself while the session
  changed files (those changes would not be in it).

A dirty tree is never bound: what CI tested is not what is on disk.

What is recorded
----------------
Only a verdict: ``passed`` (every reported run succeeded), ``failed`` (any
run failed, even while others are still running), or ``cancelled`` (recorded
as ``unknown`` with ``ci_cancelled``). ``pending`` and ``unavailable`` are
reported to the caller and recorded nowhere: nothing was observed yet. The
attestation carries run names and conclusions, no logs, no URLs.

Which runs are not evidence
---------------------------
Openshard's own merge gate reports a check run too. Its verdict is read
*from* this evidence, so counting it here would be circular: a gate that
failed for "no Receipt" would make the Receipt's CI verdict fail, which
would fail the gate again. The gate's run (``Openshard gate``, the job name
docs/merge-gate.md tells teams to keep stable) is therefore never counted.
A repository can name other runs that say nothing about the code (a PR
description lint, a label check) under ``ci: ignore_checks:`` in the
Openshard config on its default branch (``.openshard/config.yml``, else
``config.yml``). The copy in the change being judged is never read, so a
change cannot ignore its own failing checks. Every run left out is named in the attestation
(``ci.excluded_checks``) and in the command output, never dropped silently.

The Receipt is never modified. This is evidence, not policy.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openshard.history.verification import (
    CHECK_FAILED,
    CHECK_PASSED,
    CHECK_SKIPPED,
    CHECK_UNKNOWN,
    MAX_CHECKS,
    MODE_CI_REPORT,
    REASON_CI_CANCELLED,
    SOURCE_INDEPENDENTLY_VERIFIED,
    STATUS_FAILED,
    STATUS_PASSED,
    STATUS_UNKNOWN,
    build_verification,
)
from openshard.verification.post_session import (
    ATTESTATION_VERSION,
    KIND_CI,
    KIND_POST_SESSION,
    TreeState,
)

PROVIDER_GITHUB = "github_checks"

OUTCOME_PASSED = "passed"
OUTCOME_FAILED = "failed"
OUTCOME_PENDING = "pending"
OUTCOME_CANCELLED = "cancelled"
OUTCOME_UNAVAILABLE = "unavailable"
# Outcomes that state something CI concluded and are therefore recorded.
RECORDED_OUTCOMES: frozenset[str] = frozenset({OUTCOME_PASSED, OUTCOME_FAILED, OUTCOME_CANCELLED})

BINDING_RERUN = "openshard_rerun"  # the commit of a bound ``openshard verify`` re-run
BINDING_CLEAN_HEAD = "clean_head"  # HEAD, a clean commit descending from the session start

REFUSAL_NO_COMMIT = "no_commit"
REFUSAL_DIRTY_TREE = "dirty_tree"
REFUSAL_SESSION_CHANGES_NOT_COMMITTED = "session_changes_not_committed"
REFUSAL_NOT_DESCENDED = "commit_not_descended_from_session"

REFUSAL_TEXT: dict[str, str] = {
    REFUSAL_NO_COMMIT: "git reports no commit here; there is nothing CI could have checked.",
    REFUSAL_DIRTY_TREE: (
        "the working tree has uncommitted changes, so no commit is this Shard's artifact. "
        "Commit the work (or run `openshard verify` on a clean tree) first."
    ),
    REFUSAL_SESSION_CHANGES_NOT_COMMITTED: (
        "HEAD is still the commit the session started from, but the session changed files: "
        "those changes are not in any commit CI could have checked."
    ),
    REFUSAL_NOT_DESCENDED: (
        "HEAD does not descend from the commit the session started from, "
        "so it is not this session's work."
    ),
}

_SHA_RE = re.compile(r"^[0-9a-f]{40,64}$")
_FAILED_CONCLUSIONS = frozenset({"failure", "timed_out", "action_required", "startup_failure"})
_SKIPPED_CONCLUSIONS = frozenset({"skipped", "neutral"})
_MAX_RUNS = 1000
_WORKFLOW_ID = "openshard_workflow_id"  # added to a run by ``_name_workflows``; not a GitHub field
_RUNS_PER_PAGE = 100

# The merge gate's own check run: its verdict is read from this evidence, so it is never evidence itself.
GATE_CHECK_NAME = "Openshard gate"
EXCLUDE_GATE = "openshard_gate"
EXCLUDE_CONFIGURED = "repository_config"
_MAX_IGNORED = 50
_MAX_EXCLUDED_RECORDED = 20


@dataclass
class CIRun:
    name: str
    state: str  # passed | failed | pending | cancelled | skipped | unknown


@dataclass
class CIResult:
    outcome: str
    sha: str
    runs: list[CIRun] = field(default_factory=list)
    detail: str = ""
    # Runs reported for this commit that were left out of the verdict: (name, why).
    excluded: list[tuple[str, str]] = field(default_factory=list)

    def count(self, state: str) -> int:
        return sum(1 for r in self.runs if r.state == state)


@dataclass
class CITarget:
    sha: str | None
    binding: str | None = None
    refusal: str | None = None
    head_moved: bool = False  # bound to a re-run's commit while HEAD is now elsewhere


# ---------------------------------------------------------------------------
# Which commit is this Shard's artifact
# ---------------------------------------------------------------------------


def _sha(value: object) -> str | None:
    text = value.strip().lower() if isinstance(value, str) else ""
    return text if _SHA_RE.match(text) else None


def _changed_file_count(entry: dict) -> int:
    total = 0
    for key in ("files_created", "files_updated", "files_deleted"):
        value = entry.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            total += value
    return total


def resolve_ci_target(
    entry: dict,
    evidence: list[dict],
    tree: TreeState,
    *,
    is_ancestor: Callable[[str, str], bool | None],
) -> CITarget:
    """The one commit CI evidence may be attached to for *entry*, or why there is none.

    *evidence* is ``post_session.evidence_for_entry``; *is_ancestor(a, b)*
    answers whether commit *a* is an ancestor of (or equal to) *b*, ``None``
    when git cannot tell.
    """
    for item in reversed(evidence):
        if item.get("kind") != KIND_POST_SESSION:
            continue
        bound = _sha((item.get("verification") or {}).get("artifact_sha"))
        if bound:
            return CITarget(sha=bound, binding=BINDING_RERUN, head_moved=tree.head != bound)
    head = _sha(tree.head)
    if head is None:
        return CITarget(sha=None, refusal=REFUSAL_NO_COMMIT)
    if tree.dirty is not False:
        return CITarget(sha=None, refusal=REFUSAL_DIRTY_TREE)
    base = _sha(entry.get("git_head_commit_hash"))
    if base is not None:
        if base == head:
            if _changed_file_count(entry) > 0:
                return CITarget(sha=None, refusal=REFUSAL_SESSION_CHANGES_NOT_COMMITTED)
        elif is_ancestor(base, head) is False:
            return CITarget(sha=None, refusal=REFUSAL_NOT_DESCENDED)
    return CITarget(sha=head, binding=BINDING_CLEAN_HEAD)


def git_is_ancestor(repo_root: Path) -> Callable[[str, str], bool | None]:
    def check(ancestor: str, descendant: str) -> bool | None:
        try:
            proc = subprocess.run(
                ["git", "merge-base", "--is-ancestor", ancestor, descendant],
                cwd=repo_root, capture_output=True, timeout=15, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode == 0:
            return True
        return False if proc.returncode == 1 else None

    return check


# ---------------------------------------------------------------------------
# Classifying what the forge reported for exactly that commit
# ---------------------------------------------------------------------------


def _run_state(run: dict) -> str:
    if run.get("status") != "completed":
        return "pending"
    conclusion = run.get("conclusion")
    if conclusion == "success":
        return "passed"
    if conclusion in _FAILED_CONCLUSIONS:
        return "failed"
    if conclusion == "cancelled":
        return "cancelled"
    if conclusion in _SKIPPED_CONCLUSIONS:
        return "skipped"
    return "unknown"  # ``stale`` or a conclusion this version does not know


def _suite_id(run: dict) -> object:
    suite = run.get("check_suite")
    return suite.get("id") if isinstance(suite, dict) else None


def _check_origin(run: dict) -> str:
    """What tells apart two checks with one name: the workflow when known, else the check suite."""
    if run.get(_WORKFLOW_ID) is not None:
        return f"workflow:{run[_WORKFLOW_ID]}"
    return f"suite:{_suite_id(run) or ''}"


def classify_check_runs(check_runs: object, sha: str, *, ignore: list[str] | tuple[str, ...] = ()) -> CIResult:
    """Turn a forge's check-run list into a verdict for *sha*. Pure; never raises.

    A run whose ``head_sha`` is not exactly *sha* is dropped: CI for another
    commit says nothing about this one. When a check was re-run, only its
    newest run counts; checks that only share a name (``test`` in two
    workflows) are separate checks and all count. The merge gate's own run, and any run named in
    *ignore* (case-insensitive), is left out of the verdict and listed in
    ``excluded``.
    """
    latest: dict[tuple[str, str], tuple[str, dict]] = {}
    foreign = 0
    for run in (check_runs if isinstance(check_runs, list) else [])[:_MAX_RUNS]:
        if not isinstance(run, dict):
            continue
        if _sha(run.get("head_sha")) != sha:
            foreign += 1
            continue
        name = run.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        stamp = str(run.get("started_at") or run.get("completed_at") or "")
        key = (name.strip(), _check_origin(run))
        if key not in latest or stamp >= latest[key][0]:
            latest[key] = (stamp, run)
    ignored = {n.strip().casefold() for n in ignore if isinstance(n, str) and n.strip()}
    runs: list[CIRun] = []
    excluded: list[tuple[str, str]] = []
    for (name, _origin), (_, run) in latest.items():
        folded = name.casefold()
        if folded == GATE_CHECK_NAME.casefold():
            excluded.append((name, EXCLUDE_GATE))
        elif folded in ignored:
            excluded.append((name, EXCLUDE_CONFIGURED))
        else:
            runs.append(CIRun(name=name, state=_run_state(run)))
    result = CIResult(outcome=OUTCOME_UNAVAILABLE, sha=sha, runs=runs, excluded=sorted(excluded))
    if not runs:
        result.detail = (
            "every check run for this commit is the merge gate's or is ignored in the default branch's Openshard config"
            if excluded else
            "the forge reported check runs only for other commits" if foreign
            else "no check run is reported for this commit"
        )
        return result
    if result.count("failed"):
        result.outcome = OUTCOME_FAILED
    elif result.count("pending"):
        result.outcome = OUTCOME_PENDING
        result.detail = "CI has not finished for this commit"
    elif result.count("cancelled") or result.count("unknown"):
        result.outcome = OUTCOME_CANCELLED
        result.detail = "CI was cancelled (or went stale) before giving a verdict"
    elif result.count("passed"):
        result.outcome = OUTCOME_PASSED
    else:
        result.detail = "every check run for this commit was skipped"
    return result


Runner = Callable[..., Any]


def fetch_github_check_runs(repo_root: Path, sha: str, *, runner: Runner | None = None) -> tuple[list | None, str]:
    """``(check_runs, "")`` from the GitHub CLI for *sha*, or ``(None, reason)``. Never raises.

    Read-only: one ``gh api`` GET against the repository ``gh`` resolves for
    *repo_root*. No token is read, stored or logged here.
    """
    exe = shutil.which("gh") if runner is None else "gh"
    if exe is None:
        return None, "the GitHub CLI (gh) is not installed"
    run = runner or subprocess.run
    runs: list = []
    total: object = None
    for page in range(1, _MAX_RUNS // _RUNS_PER_PAGE + 1):
        body, error = _gh_json(run, exe, repo_root, f"commits/{sha}/check-runs?per_page={_RUNS_PER_PAGE}&page={page}")
        if error:
            return None, error
        found = body.get("check_runs") if isinstance(body, dict) else None
        if not isinstance(found, list):
            return None, "GitHub returned an unreadable response"
        runs += found
        total = body.get("total_count")
        if not found or not isinstance(total, int) or len(runs) >= total:
            break
    if isinstance(total, int) and len(runs) < total:
        # A verdict from part of the list could hide a failure in the rest.
        return None, f"only {len(runs)} of {total} check runs could be read for this commit"
    _name_workflows(run, exe, repo_root, sha, runs)
    return runs, ""


def _gh_json(run: Runner, exe: str, repo_root: Path, path: str) -> tuple[Any, str]:
    """``(body, "")`` for one read-only GET under this repository, or ``(None, reason)``. Never raises."""
    try:
        proc = run(
            [exe, "api", "-H", "Accept: application/vnd.github+json", f"repos/{{owner}}/{{repo}}/{path}"],
            cwd=repo_root, capture_output=True, text=True, timeout=30, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None, "the GitHub CLI could not be run"
    if getattr(proc, "returncode", 1) != 0:
        return None, "GitHub did not return check runs for this commit (not pushed, no access, or not a GitHub repository)"
    try:
        return json.loads(getattr(proc, "stdout", "") or ""), ""
    except (json.JSONDecodeError, ValueError, TypeError):
        return None, "GitHub returned an unreadable response"


def _name_workflows(run: Runner, exe: str, repo_root: Path, sha: str, runs: list) -> None:
    """Say which workflow each check belongs to, when one name appears in several check suites.

    That is either one workflow run again (its newest run counts) or two
    workflows with a same-named job (both count), and only the workflow tells
    which. When GitHub does not say, the suites stay apart, so a failure in
    either still counts.
    """
    suites: dict[str, set] = {}
    for item in runs:
        if isinstance(item, dict) and _suite_id(item) is not None:
            suites.setdefault(str(item.get("name")), set()).add(_suite_id(item))
    if not any(len(ids) > 1 for ids in suites.values()):
        return
    body, error = _gh_json(run, exe, repo_root, f"actions/runs?head_sha={sha}&per_page={_RUNS_PER_PAGE}")
    listed = body.get("workflow_runs") if not error and isinstance(body, dict) else None
    workflow_of = {w.get("check_suite_id"): w.get("workflow_id") for w in listed or [] if isinstance(w, dict)}
    for item in runs:
        if isinstance(item, dict) and workflow_of.get(_suite_id(item)) is not None:
            item[_WORKFLOW_ID] = workflow_of[_suite_id(item)]


_CONFIG_PATHS = (".openshard/config.yml", "config.yml")


def _config_ignore_list(text: str) -> list[str]:
    try:
        import yaml

        data = yaml.safe_load(text)
    except Exception:  # noqa: BLE001 - malformed config ignores nothing
        return []
    ci_cfg = data.get("ci") if isinstance(data, dict) else None
    names = ci_cfg.get("ignore_checks") if isinstance(ci_cfg, dict) else None
    if not isinstance(names, list):
        return []
    return [n.strip() for n in names[:_MAX_IGNORED] if isinstance(n, str) and n.strip()]


def fetch_ignored_check_names(repo_root: Path, *, runner: Runner | None = None) -> list[str]:
    """Check-run names the default branch's config says are not evidence about the code. Never raises.

    Read from GitHub's default branch, never from the working tree or the
    commit being judged: a change must not be able to ignore its own failing
    checks. ``.openshard/config.yml`` wins over ``config.yml``, the order
    ``load_config`` uses. Anything missing, unreadable or malformed gives
    ``[]``, so a failed lookup never widens what is left out.
    """
    exe = shutil.which("gh") if runner is None else "gh"
    if exe is None:
        return []
    run = runner or subprocess.run
    for path in _CONFIG_PATHS:
        try:
            proc = run(
                [exe, "api", "-H", "Accept: application/vnd.github.raw+json",
                 f"repos/{{owner}}/{{repo}}/contents/{path}"],
                cwd=repo_root, capture_output=True, text=True, timeout=30, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if getattr(proc, "returncode", 1) == 0:
            return _config_ignore_list(getattr(proc, "stdout", "") or "")
        if "HTTP 404" not in (getattr(proc, "stderr", "") or ""):
            return []
    return []


def fetch_github_pr_head(repo_root: Path, *, runner: Runner | None = None) -> str | None:
    """The head commit of the current branch's pull request, when ``gh`` can tell. Never raises."""
    exe = shutil.which("gh") if runner is None else "gh"
    if exe is None:
        return None
    run = runner or subprocess.run
    try:
        proc = run(
            [exe, "pr", "view", "--json", "headRefOid"],
            cwd=repo_root, capture_output=True, text=True, timeout=30, check=False,
        )
        if getattr(proc, "returncode", 1) != 0:
            return None
        body = json.loads(getattr(proc, "stdout", "") or "")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError, TypeError):
        return None
    return _sha(body.get("headRefOid")) if isinstance(body, dict) else None


# ---------------------------------------------------------------------------
# Attestation
# ---------------------------------------------------------------------------

_CHECK_STATUS = {
    "passed": CHECK_PASSED, "failed": CHECK_FAILED, "skipped": CHECK_SKIPPED,
    "cancelled": CHECK_UNKNOWN, "unknown": CHECK_UNKNOWN, "pending": CHECK_UNKNOWN,
}
_NAME_ORDER = {"failed": 0, "cancelled": 1, "unknown": 1, "pending": 1, "passed": 2, "skipped": 3}


def build_ci_attestation(
    entry: dict | None,
    result: CIResult,
    target: CITarget,
    *,
    created_at: str,
    pr_head: str | None = None,
    tree_oid: str | None = None,
) -> dict | None:
    """One ``verifications.jsonl`` line for a CI verdict, or None when nothing was concluded."""
    if result.outcome not in RECORDED_OUTCOMES or target.sha is None or result.sha != target.sha:
        return None
    # Failures first, so their names survive the block's check cap.
    ordered = sorted(result.runs, key=lambda r: (_NAME_ORDER.get(r.state, 1), r.name))
    passed, failed, skipped = result.count("passed"), result.count("failed"), result.count("skipped")
    status = {OUTCOME_PASSED: STATUS_PASSED, OUTCOME_FAILED: STATUS_FAILED}.get(result.outcome, STATUS_UNKNOWN)
    block = build_verification(
        source=SOURCE_INDEPENDENTLY_VERIFIED,
        observation_mode=MODE_CI_REPORT,
        checks=[{"name": r.name, "kind": "other", "status": _CHECK_STATUS[r.state]} for r in ordered[:MAX_CHECKS]],
        status=status,
        checks_attempted=len(result.runs) - skipped,
        checks_passed=passed,
        checks_failed=failed,
        checks_skipped=skipped,
        completed_at=created_at,
        artifact_sha=target.sha,
        reason=f"GitHub check runs for commit {target.sha[:12]}: {result.outcome}.",
        incomplete_reasons=[REASON_CI_CANCELLED] if result.outcome == OUTCOME_CANCELLED else [],
    )
    entry = entry or {}
    return {
        "version": ATTESTATION_VERSION,
        "attestation_id": f"vat_{uuid.uuid4().hex}",
        "kind": KIND_CI,
        "created_at": created_at,
        "receipt_id": entry.get("receipt_id") if isinstance(entry.get("receipt_id"), str) else None,
        "run_id": entry.get("run_id") if isinstance(entry.get("run_id"), str) else None,
        "shard_id": entry.get("shard_id") if isinstance(entry.get("shard_id"), str) else None,
        "executor": entry.get("executor") if isinstance(entry.get("executor"), str) else None,
        "ci": {
            "provider": PROVIDER_GITHUB,
            "commit": target.sha,
            "binding": target.binding,
            "outcome": result.outcome,
            "runs_total": len(result.runs),
            # Reported for this commit but not counted: the gate's own run, or ignored by repository config.
            "excluded_checks": [{"name": n, "reason": why} for n, why in result.excluded[:_MAX_EXCLUDED_RECORDED]],
            "head_moved": target.head_moved,
            # None: no pull request known. False: the PR has moved past this commit.
            "pr_head_matches": (pr_head == target.sha) if pr_head else None,
        },
        # The tree of that commit (see post_session.commit_tree); absent when git could not tell.
        **({"tree_oid": tree_oid} if tree_oid else {}),
        "raw_output_stored": False,
        "verification": block,
    }


__all__ = [
    "BINDING_CLEAN_HEAD",
    "BINDING_RERUN",
    "CIResult",
    "CIRun",
    "EXCLUDE_CONFIGURED",
    "EXCLUDE_GATE",
    "GATE_CHECK_NAME",
    "CITarget",
    "OUTCOME_CANCELLED",
    "OUTCOME_FAILED",
    "OUTCOME_PASSED",
    "OUTCOME_PENDING",
    "OUTCOME_UNAVAILABLE",
    "PROVIDER_GITHUB",
    "RECORDED_OUTCOMES",
    "REFUSAL_DIRTY_TREE",
    "REFUSAL_NOT_DESCENDED",
    "REFUSAL_NO_COMMIT",
    "REFUSAL_SESSION_CHANGES_NOT_COMMITTED",
    "REFUSAL_TEXT",
    "build_ci_attestation",
    "classify_check_runs",
    "fetch_github_check_runs",
    "fetch_github_pr_head",
    "fetch_ignored_check_names",
    "git_is_ancestor",
    "resolve_ci_target",
]
