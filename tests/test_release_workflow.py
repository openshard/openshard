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
