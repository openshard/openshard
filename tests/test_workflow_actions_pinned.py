"""Every outside action a workflow runs is one exact commit, so a moved tag cannot change what CI or a release runs."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
FILES = [*sorted((ROOT / ".github" / "workflows").glob("*.yml")), ROOT / "action.yml"]


def _uses(node: object) -> list[str]:
    if isinstance(node, dict):
        own = [node["uses"]] if isinstance(node.get("uses"), str) else []
        return own + [found for value in node.values() for found in _uses(value)]
    if isinstance(node, list):
        return [found for value in node for found in _uses(value)]
    return []


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_outside_actions_are_pinned_and_say_which_version(path):
    text = path.read_text(encoding="utf-8")
    for action in _uses(yaml.safe_load(text)):
        if action.startswith("./"):
            continue
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", action), f"{action}: use the full commit, not a tag or branch"
        # The version beside it is what a person reads when updating.
        assert re.search(re.escape(action) + r"  # v\d+\.\d+\.\d+\s*$", text, re.M), f"{action}: name its version"


def test_the_check_sees_the_actions():
    assert sum(len(_uses(yaml.safe_load(p.read_text(encoding="utf-8")))) for p in FILES) > 40
