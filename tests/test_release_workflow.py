"""Nothing reaches PyPI before every check of the tagged commit has passed."""

from __future__ import annotations

from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def test_publishing_waits_for_the_tag_check_lint_the_full_suite_and_the_build():
    jobs = yaml.safe_load((WORKFLOWS / "release.yml").read_text(encoding="utf-8"))["jobs"]
    assert set(jobs["publish"]["needs"]) == {"verify", "lint", "test", "build"}
    assert "if" not in jobs["publish"]  # an `if` could run it after a failed check
    assert jobs["test"]["uses"] == "./.github/workflows/full-suite.yml"
    assert "publish" in jobs["github-release"]["needs"]


def test_paid_mac_machines_are_for_releases_and_runs_started_by_hand():
    def suite_job(name):
        jobs = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"]
        return next(j for j in jobs.values() if j.get("uses") == "./.github/workflows/full-suite.yml")

    suite = yaml.safe_load((WORKFLOWS / "full-suite.yml").read_text(encoding="utf-8"))
    # YAML reads the bare key `on` as True.
    assert suite[True]["workflow_call"]["inputs"]["macos-runner"]["default"] == "macos-latest"
    assert "inputs.macos-runner" in suite["jobs"]["test"]["runs-on"]
    main = yaml.safe_load((WORKFLOWS / "main.yml").read_text(encoding="utf-8"))
    # Paid Macs on main only when a person ticks the box: off by default, and a push has no inputs.
    assert main[True]["workflow_dispatch"]["inputs"]["paid-macs"]["default"] is False
    assert suite_job("main.yml")["with"]["macos-runner"] == (
        "${{ inputs.paid-macs && 'blacksmith-6vcpu-macos-latest' || 'macos-latest' }}"
    )
    assert suite_job("release.yml")["with"]["macos-runner"] == "blacksmith-6vcpu-macos-latest"
