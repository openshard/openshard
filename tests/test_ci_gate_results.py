"""The last step of each CI gate: every job that ran must have passed, whatever GitHub calls the other results."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the gate steps are bash on ubuntu-latest")

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def _gate(workflow: str, job: str, step: str, tmp_path: Path, **results: str) -> subprocess.CompletedProcess:
    jobs = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"]
    [script] = [s["run"] for s in jobs[job]["steps"] if s.get("name") == step]
    needs = {name.replace("_", "-"): {"result": result, "outputs": {}} for name, result in results.items()}
    env = {**os.environ, "RESULTS": json.dumps(needs, indent=2), "TIER": "full", "PLAN_RESULT": "success",
           "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md")}
    return subprocess.run(["bash", "-e", "-c", script], env=env, capture_output=True, text=True, check=False)


def _pr(tmp_path: Path, **results: str) -> subprocess.CompletedProcess:
    return _gate("ci.yml", "gate", "Every job passed or was intentionally skipped", tmp_path, plan="success", **results)


def _main(tmp_path: Path, **results: str) -> subprocess.CompletedProcess:
    return _gate("main.yml", "summary", "Every job passed", tmp_path, lint="success", **results)


@pytest.mark.parametrize("mac", ["success", "skipped"])
def test_the_pr_gate_is_green_when_the_mac_test_passed_or_was_not_needed(tmp_path, mac):
    result = _pr(tmp_path, test="success", test_macos=mac)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "gate green" in result.stdout


# "abandoned": no runner picked the job up. It was seen on #750, with the gate green.
@pytest.mark.parametrize("mac", ["abandoned", "cancelled", "failure", "something_new"])
def test_the_pr_gate_is_red_when_the_mac_test_did_not_finish(tmp_path, mac):
    result = _pr(tmp_path, test="success", test_macos=mac)
    assert result.returncode == 1
    assert f"::error::test-macos did not pass (result: {mac})" in result.stdout
    assert "gate green" not in result.stdout


def test_the_main_gate_needs_every_job_to_pass(tmp_path):
    assert _main(tmp_path, test_full_matrix="success").returncode == 0
    for result in ("abandoned", "cancelled", "failure", "skipped"):
        assert _main(tmp_path, test_full_matrix=result).returncode == 1, result
