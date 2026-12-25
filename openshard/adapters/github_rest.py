"""Read-only pull-request lookups through the ``gh`` CLI, with a REST fallback.

``gh pr list`` and ``gh pr view`` use GitHub's GraphQL API, which Claude's
cloud sessions refuse (HTTP 403), so a Receipt made there never found its
pull request. When they fail, the same question is asked once over REST
(``gh api``). Each call has a short timeout and nothing here raises.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import quote

from openshard.adapters.claude_git_outcome import _sha_or_none
from openshard.util.git import NO_WINDOW_KW, run_git

GH_TIMEOUT_SECONDS = 5.0
_REMOTE_RE = re.compile(r"github\.com[:/]+([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$")
_PR_URL_RE = re.compile(r"^https://github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})/pull/(\d{1,9})/?$")


def _get(exe: str, path: str, cwd: Path | None, timeout: float) -> Any:
    try:
        proc = subprocess.run(
            [exe, "api", "--method", "GET", path], cwd=str(cwd) if cwd else None, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=False, **NO_WINDOW_KW,
        )
        return json.loads(proc.stdout or "") if proc.returncode == 0 else None
    except Exception:
        return None


def pull_requests_for_branch(exe: str, repo_root: Path, branch: str, *, timeout: float = GH_TIMEOUT_SECONDS) -> list[dict] | None:
    """Rows shaped like ``gh pr list --json number,url,headRefOid``; None when GitHub gave no answer."""
    match = _REMOTE_RE.search((run_git(repo_root, ["remote", "get-url", "origin"]) or "").strip())
    if match is None:
        return None
    owner, repo = match.groups()
    rows = _get(exe, f"repos/{owner}/{repo}/pulls?head={owner}:{quote(branch, safe='')}&state=all&per_page=5",
                repo_root, timeout)
    if not isinstance(rows, list):
        return None
    out = []
    for row in rows:
        head = row.get("head") if isinstance(row, dict) else None
        if isinstance(head, dict):
            out.append({"number": row.get("number"), "url": row.get("html_url"), "headRefOid": head.get("sha")})
    return out


def pull_request_state(exe: str, url: str, cwd: Path | None, *, timeout: float = GH_TIMEOUT_SECONDS) -> str | None:
    """``OPEN``, ``MERGED`` or ``CLOSED``, as ``gh pr view --json state`` names them; None when unknown."""
    match = _PR_URL_RE.match(url)
    row = _get(exe, "repos/{}/{}/pulls/{}".format(*match.groups()), cwd, timeout) if match else None
    if not isinstance(row, dict) or row.get("state") not in ("open", "closed"):
        return None
    if row["state"] == "open":
        return "OPEN"
    return "MERGED" if isinstance(row.get("merged_at"), str) else "CLOSED"


def _gh_rows(exe: str, repo_root: Path, branch: str) -> Any:
    try:
        proc = subprocess.run(
            [exe, "pr", "list", "--head", branch, "--state", "all",
             "--json", "number,url,headRefOid", "--limit", "5"],
            cwd=str(repo_root), capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=GH_TIMEOUT_SECONDS, check=False, **NO_WINDOW_KW,
        )
        return json.loads(proc.stdout or "") if proc.returncode == 0 else None
    except Exception:
        return None


def gh_pull_request(repo_root: Path, branch: str, session_commits: set[str]) -> dict | None:
    """The pull request whose head is one of *session_commits*, as the GitHub CLI reports it.

    Only a PR whose head commit *is* a commit this session created counts.
    No ``gh``, no auth, no network, no match -> None. Never raises.
    """
    exe = shutil.which("gh")
    if exe is None:
        return None
    rows = _gh_rows(exe, repo_root, branch)
    if rows is None:
        rows = pull_requests_for_branch(exe, repo_root, branch)
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        head, url, number = _sha_or_none(row.get("headRefOid")), row.get("url"), row.get("number")
        if head in session_commits and isinstance(url, str) and re.match(r"^https://[^\s]{1,2040}$", url):
            return {
                "url": url, "number": number if isinstance(number, int) and not isinstance(number, bool) else None,
                "head": head, "source": "gh_observed",
            }
    return None


__all__ = ["gh_pull_request", "pull_request_state", "pull_requests_for_branch"]
