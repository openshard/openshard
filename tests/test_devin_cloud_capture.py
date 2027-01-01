"""Regression coverage using anonymized payloads from a live Devin cloud plugin."""

import io
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from openshard.adapters import claude_capture_client as client
from openshard.adapters.claude_hooks import handle_hook
from openshard.adapters.devin_cloud import route_documents
from openshard.adapters.more_agent_hooks import extract_devin_payload
from openshard.cli.main import cli
from openshard.history.receipt_card import build_card, plain_text
from openshard.history.shard_contract import build_shard_receipt
from tests.capture_fixtures import _make_repo


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path / "first checkout")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENSHARD_HOME", str(tmp_path / "local capture"))
    fixture = Path(__file__).parent / "fixtures" / "devin_cloud_hooks.jsonl"
    documents = [json.loads(line.replace("@repo@", json.dumps(str(repo))[1:-1]))
                 for line in fixture.read_text(encoding="utf-8").splitlines()]
    return repo, documents


def test_cloud_tool_and_stop_routing(cloud, tmp_path, monkeypatch):
    repo, documents = cloud
    other = _make_repo(tmp_path / "second checkout")

    def fold(raw, env, *, agent, event_override, **kwargs):
        return handle_hook(json.loads(raw), env=env, agent=agent, event_override=event_override).action

    monkeypatch.setattr(client, "_run_hook_raw", fold)
    for document in documents:
        raw = io.BytesIO(json.dumps(document).encode())
        client.run_observing_hook("devin", raw)

    path = repo / ".openshard" / "runs.jsonl"
    record = json.loads(path.read_text().splitlines()[-1])
    assert record["capture"]["agent"] == "devin"
    assert record["capture"]["prompt_count"] == 0
    assert record["capture"]["command_failure_count"] == 1
    assert record["capture"]["tool_failure_count"] == 0
    assert [(row["status"], row["exit_code"]) for row in record["verification"]["checks"]] == [
        ("passed", 0), ("failed", 1), ("passed", 0),
    ]
    for name in ("slugify.py", "tests/test_slugify.py"):
        assert name in json.dumps(record)
    assert "[redacted]" not in path.read_text()
    assert not (tmp_path / ".openshard").exists()
    assert not (other / ".openshard" / "runs.jsonl").exists()


def test_deferred_prompt_uses_only_a_bounded_excerpt(cloud, tmp_path):
    repo, (_, _, passing, _, _, stop, prompt) = cloud
    home = tmp_path / "capture"
    prompt["prompt"] = "Check slug behavior. " * 100 + "private tail"
    assert route_documents(json.dumps(prompt).encode(), home, None, None) == []
    state = next(home.rglob("*.json"))
    assert "private tail" not in state.read_text()
    passing["prompt_id"] = stop["prompt_id"] = prompt["prompt_id"]
    pending, tool = route_documents(json.dumps(passing).encode(), home, None, None)
    assert json.loads(pending)["prompt"].startswith("Check slug behavior.")
    assert json.loads(tool)["cwd"] == str(repo)
    assert len(route_documents(json.dumps(stop).encode(), home, None, None)) == 1
    assert not state.exists()


def test_cloud_route_requires_evidence_and_scopes_stop_to_prompt(cloud, tmp_path):
    repo, (_, patch, passing, _, _, stop, next_prompt) = cloud
    other = _make_repo(tmp_path / "second checkout")
    home = tmp_path / "local capture"

    def route(data):
        return [json.loads(raw)["cwd"] for raw in route_documents(json.dumps(data).encode(), home, None, None)]

    patch["tool_input"]["input"] += f"\n*** Add File: {other / 'outside.py'}"
    assert route(patch) == []
    assert route(passing) == [str(repo)]
    assert route({**passing, "tool_input": {"command": "pytest"}}) == []
    assert route({**passing, "tool_input": {**passing["tool_input"], "workdir": str(other)}}) == [str(other)]
    assert route(stop) == sorted([str(repo), str(other)])
    assert route({**stop, "prompt_id": next_prompt["prompt_id"]}) == []


@pytest.mark.parametrize("output", [
    "1 passed in 0.01s\n\n\nExit code: 0",
    "Output from command in shell 123abc:\nExit code: 0\n1 passed in 0.01s",
    "Command running in background with ID: 123abc",
])
def test_cloud_missing_exec_trailer_leaves_result_unknown(cloud, output):
    _, (_, _, passing, *_) = cloud
    passing["tool_response"]["output"] = output
    payload = extract_devin_payload(passing)
    assert payload is not None
    assert payload.command_exit_code is None
    assert payload.test_summary is None


def test_cloud_receipt_explains_a_missing_exit_code(cloud):
    repo, (_, _, passing, _, _, stop, _) = cloud
    passing["tool_response"]["output"] = "1 passed in 0.01s"
    for event in (passing, stop):
        handle_hook({**event, "cwd": str(repo)}, agent="devin", env={})
    path = repo / ".openshard" / "runs.jsonl"
    entry = json.loads(path.read_text().splitlines()[-1])
    assert entry["verification"]["checks"][0]["status"] == "unknown"
    assert "no attributable exit code" in entry["verification"]["reason"]
    receipt = build_shard_receipt(entry, index=0)
    assert "no attributable exit code" in plain_text(build_card(receipt))


def test_cloud_guidance_without_devin_cli(cloud, monkeypatch):
    repo, _ = cloud
    monkeypatch.setenv("PATH", "")
    runner = CliRunner()
    doctor = runner.invoke(cli, ["doctor", "--repo-path", str(repo)])
    assert doctor.exit_code == 0, doctor.output
    assert "Devin cloud" in doctor.output and "Devin Receipt in this checkout: not observed" in doctor.output
    setup = runner.invoke(cli, ["setup", "--agent", "--repo-path", str(repo)])
    assert setup.exit_code == 0, setup.output
    assert "fresh cloud session" in json.loads(setup.output)["devin_cloud"]["guidance"]
