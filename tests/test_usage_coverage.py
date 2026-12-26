"""A release check independent of a receipt's verification verdict."""
import json

import pytest
from click.testing import CliRunner

from openshard.cli import usage_cmd
from tests.test_capture_to_sync import EVENTS, capture


def test_summary_is_private_and_fails_on_verified_missing_usage():
    rows = [
        {"agent": "Codex", "cost_usd": 0, "status": "Verified", "task": "sensitive"},
        {"agent": "Codex", "model": "gpt-6.3-astra", "cost_usd": 0.13, "tokens_input": 20, "tokens_output": 0},
    ]
    args = ["coverage", "--from-file", "-", "--json", "--require", "cost", "--require", "tokens"]
    result = CliRunner().invoke(usage_cmd.usage_group, args, input=json.dumps({"receipts": rows}))
    assert result.exit_code == 1 and "sensitive" not in result.output
    report = json.loads(result.output)
    assert report["missing_required"] == 1
    assert report["fields"] == {"agent": 2, "model": 1, "effort": 0, "tokens": 1, "cost": 1}


def test_later_usage_fills_missing_receipt_fields_and_incomplete_fails():
    later = {"model": {"id": "gpt-6.2-sol", "effort": "high"},
             "cost": {"status": "estimated", "usd": 0.20},
             "tokens": {"status": "reconciled", "input": 100, "output": 10}}
    row = {"receipt": {"agent": "Codex"}, "usage_current": {"usage": later}}
    args = ["coverage", "--from-file", "-", "--require", "tokens", "--require", "model",
            "--require", "cost", "--require", "effort"]
    run = CliRunner()
    assert run.invoke(usage_cmd.usage_group, args, input=json.dumps([row])).exit_code == 0
    later["tokens"]["complete"] = False
    for body in ([row], [], {"receipts": [False]}):
        assert run.invoke(usage_cmd.usage_group, args, input=json.dumps(body)).exit_code != 0


@pytest.mark.parametrize("agent", EVENTS)
def test_local_usage_coverage_per_agent(tmp_path, monkeypatch, agent):
    root = tmp_path / "repo"
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "OPENSHARD_REPO_ROOT"):
        monkeypatch.delenv(name, raising=False)
    row = capture(root, agent)
    monkeypatch.setattr(usage_cmd, "_history", lambda limit=None: (root, [row]))
    result = CliRunner().invoke(usage_cmd.usage_group, ["coverage", "--json", "--require", "tokens"])
    expected = agent in ("codex", "claude_code", "opencode", "hermes")
    assert result.exit_code == (0 if expected else 1), result.output
    assert json.loads(result.output)["fields"]["tokens"] == int(expected)
