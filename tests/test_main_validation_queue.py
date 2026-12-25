"""Full Main Validation: a started run finishes, and at most the newest push waits behind it."""

from __future__ import annotations

from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def test_pushes_to_main_share_one_queue_and_never_cancel_a_started_run():
    concurrency = yaml.safe_load((WORKFLOWS / "main.yml").read_text(encoding="utf-8"))["concurrency"]
    # A group per commit would run every push's whole matrix side by side.
    assert concurrency["group"] == "main-${{ github.ref }}"
    assert concurrency["cancel-in-progress"] is False


def test_a_replaced_commit_can_never_be_released():
    """Skipping a commit's own validation is only safe because the tag needs the current head of main."""
    steps = yaml.safe_load((WORKFLOWS / "cut-release-tag.yml").read_text(encoding="utf-8"))["jobs"]["tag"]["steps"]
    guard = next(s for s in steps if s.get("id") == "current")
    assert 'if [ "$RELEASE_SHA" != "$main_sha" ]' in guard["run"]
    tag = next(s for s in steps if s.get("id") == "tag")
    assert "steps.current.outputs.eligible == 'true'" in tag["if"]
