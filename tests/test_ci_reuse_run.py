"""A title or description edit reuses a green run on the same commit, and nothing weaker."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("reuse_run", ROOT / "scripts" / "ci" / "reuse_run.py")
assert _spec and _spec.loader
reuse_run = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reuse_run)

GREEN = {"Plan": "success", "Lint + types": "success", "Tests (macOS smoke)": "skipped", "Fast PR Gate": "success"}


def _event(**changes):
    return {"action": "edited", "changes": {"body": {"from": "old"}}, "pull_request": {"number": 7, "head": {"sha": "a" * 40}},
            **changes}


def _run(number: int, jobs: dict[str, str], *, status="completed", conclusion="success", pr=7):
    return {"id": number, "run_number": number, "status": status, "conclusion": conclusion,
            "html_url": f"https://runs/{number}", "pull_requests": [{"number": pr}], "jobs": jobs}


def _reuse(*runs, event=None):
    def fetch(path):
        if path.startswith("actions/workflows/"):
            assert "head_sha=" + "a" * 40 in path
            return {"workflow_runs": [{k: v for k, v in r.items() if k != "jobs"} for r in runs]}
        [run] = [r for r in runs if path.startswith(f"actions/runs/{r['id']}/jobs")]
        jobs = [{"name": n, "conclusion": c} for n, c in run["jobs"].items()]
        return {"total_count": len(jobs), "jobs": jobs}

    return reuse_run.reusable_run(event or _event(), 99, fetch)


def test_a_green_run_on_the_same_commit_is_reused():
    assert _reuse(_run(1, GREEN)) == "https://runs/1"


def test_a_run_that_only_failed_on_its_description_is_reused():
    assert _reuse(_run(1, {**GREEN, "Fast PR Gate": "failure"}, conclusion="failure")) == "https://runs/1"


@pytest.mark.parametrize("result", ["failure", "cancelled", "abandoned", "timed_out", None])
def test_any_job_that_did_not_pass_runs_the_tests_again(result):
    assert _reuse(_run(1, {**GREEN, "Lint + types": result}, conclusion="failure")) is None


def test_only_the_newest_run_counts():
    failed = _run(2, {**GREEN, "Lint + types": "failure"}, conclusion="failure")
    assert _reuse(_run(1, GREEN), failed) is None


def test_an_edit_replaced_while_it_waited_is_looked_past():
    replaced = _run(2, {}, conclusion="cancelled")
    assert _reuse(_run(1, GREEN), replaced) == "https://runs/1"
    assert _reuse(replaced) is None


def test_nothing_is_reused_without_a_finished_run_of_this_pull_request():
    assert _reuse() is None
    assert _reuse(_run(99, GREEN)) is None  # this very run
    assert _reuse(_run(1, GREEN, pr=8)) is None
    assert _reuse(_run(1, GREEN, status="in_progress", conclusion=None)) is None


@pytest.mark.parametrize("event", [
    _event(action="synchronize"),
    _event(action="reopened"),
    _event(changes={"base": {"ref": {"from": "main"}}}),
])
def test_other_events_and_a_new_base_branch_always_run_the_tests(event):
    assert _reuse(_run(1, GREEN), event=event) is None


def test_an_edit_never_cancels_the_run_it_wants_to_reuse():
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    assert ci["concurrency"]["cancel-in-progress"] == "${{ github.event.action != 'edited' }}"
    plan = ci["jobs"]["plan"]
    assert plan["name"] == reuse_run.PLAN_JOB and ci["jobs"]["gate"]["name"] == reuse_run.GATE_JOB
    [select] = [s for s in plan["steps"] if s.get("id") == "plan"]
    assert select["if"] == "${{ !steps.reuse.outputs.url }}"
