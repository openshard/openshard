"""A step Devin gives no folder for is never put in a guessed repository, and never left out in silence."""

import json

from openshard.history.receipt_card import build_card, plain_text
from openshard.history.shard_contract import build_shard_receipt
from tests.capture_fixtures import _make_repo
from tests.test_devin_cloud_capture import _route, cloud  # noqa: F401


def test_an_unplaced_command_makes_the_receipt_incomplete(cloud):  # noqa: F811
    repo, (_, _, passing, failing, _, stop, _) = cloud
    failing["tool_input"].pop("workdir")
    entry, = _route(repo, passing, failing, stop)
    verification, completeness = entry["verification"], entry["capture"]["completeness"]
    assert completeness["status"] == "incomplete"
    assert "did not say where 1 step ran" in completeness["reasons"][0]["detail"]
    assert verification["complete"] is False
    assert "test_punctuation" not in json.dumps(entry)
    assert verification["incomplete_reasons"] == ["capture_events_lost"]
    assert "did not say where 1" in plain_text(build_card(build_shard_receipt(entry, index=0)))


def test_the_next_turn_starts_clean(cloud):  # noqa: F811
    repo, (_, _, passing, failing, _, stop, prompt) = cloud
    failing["tool_input"].pop("workdir")
    _route(repo, passing, failing, stop)
    later = {"prompt_id": prompt["prompt_id"]}
    entry = _route(repo, prompt, {**passing, **later}, {**stop, **later})[-1]
    assert entry["capture"]["completeness"]["status"] == "complete"
    assert entry["verification"]["status"] == "passed"


def test_a_patch_across_two_repositories_is_admitted(cloud, tmp_path):  # noqa: F811
    repo, (_, patch, passing, _, _, stop, _) = cloud
    other = _make_repo(tmp_path / "second checkout")
    patch["tool_input"]["input"] += f"\n*** Add File: {other / 'outside.py'}"
    entry, = _route(repo, passing, patch, stop)
    assert entry["capture"]["completeness"]["status"] == "incomplete"


def test_work_known_to_be_elsewhere_or_not_work_is_no_loss(cloud, tmp_path):  # noqa: F811
    repo, (_, _, passing, _, _, stop, _) = cloud
    elsewhere = {**passing, "tool_input": {"workdir": str(tmp_path), "command": "ls"}}
    search = {**passing, "tool_name": "web_search", "tool_input": {"query": "pytest"}}
    entry, = _route(repo, passing, elsewhere, search, stop)
    assert entry["capture"]["completeness"]["status"] == "complete"
