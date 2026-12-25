#!/usr/bin/env python3
"""Has this exact pull request commit already passed its tests?

Editing a pull request's title or description starts the Fast PR Gate again.
The code did not change, so when the previous gate run on the same commit and
pull request finished with every job green, its result still holds and only the
description needs checking again. Anything short of that proof (a failed,
cancelled, unfinished or missing run, a changed base branch, an API error)
prints nothing, and the workflow runs the tests as usual.

Standard library only: the plan job runs it before anything is installed.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from collections.abc import Callable
from typing import Any

GATE_JOB = "Fast PR Gate"  # re-evaluated on every run, so its old result is ignored
PLAN_JOB = "Plan"


def reusable_run(event: dict[str, Any], run_id: int, fetch: Callable[[str], dict[str, Any]]) -> str | None:
    """URL of the previous green run for the same commit and pull request, or None."""
    if event.get("action") != "edited" or "base" in (event.get("changes") or {}):
        return None
    pr = event["pull_request"]
    listed = fetch(f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={pr['head']['sha']}&per_page=100")
    earlier = [
        run for run in listed["workflow_runs"]
        if run["id"] != run_id and any(p["number"] == pr["number"] for p in run.get("pull_requests") or [])
    ]
    for run in sorted(earlier, key=lambda run: run["run_number"], reverse=True):
        if run["status"] != "completed":
            return None
        page = fetch(f"actions/runs/{run['id']}/jobs?per_page=100")
        if run["conclusion"] == "cancelled" and page["total_count"] == 0:
            continue  # an edit replaced by a newer edit while it waited: it says nothing
        results = [(job["name"], job["conclusion"]) for job in page["jobs"] if job["name"] != GATE_JOB]
        green = (PLAN_JOB, "success") in results and all(c in ("success", "skipped") for _, c in results)
        return str(run["html_url"]) if green and page["total_count"] == len(page["jobs"]) else None
    return None


def _fetch(path: str) -> dict[str, Any]:
    request = urllib.request.Request(
        f"{os.environ['GITHUB_API_URL']}/repos/{os.environ['GITHUB_REPOSITORY']}/{path}",
        headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def main() -> int:
    try:
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as fh:
            event = json.load(fh)
        url = reusable_run(event, int(os.environ["GITHUB_RUN_ID"]), _fetch)
    except Exception as exc:  # no proof of an earlier pass: run the tests
        print(f"could not look up an earlier run: {exc!r}", file=sys.stderr)
        url = None
    if url:
        print(url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
