"""Receipts on a temporary cloud machine are lost with it: OpenShard must say so."""

from __future__ import annotations

import json
import subprocess

import pytest
from click.testing import CliRunner

from openshard.adapters import temporary_machine
from openshard.cli.main import cli

CLOUD = {"CLAUDE_CODE_REMOTE": "true"}


def test_laptop_gets_no_warning() -> None:
    assert temporary_machine.warning({}) is None


@pytest.mark.parametrize(
    ("env", "name"),
    [
        ({"CLAUDE_CODE_REMOTE": "true"}, "Claude Code on the web"),
        ({"REPLICAS_WORKSPACE_ID": "ws_1"}, "Replicas"),
        ({"E2B_SANDBOX": "true"}, "E2B"),
    ],
)
def test_temporary_machine_without_a_link_is_warned(env: dict[str, str], name: str) -> None:
    text = temporary_machine.warning(env)
    assert text is not None
    assert name in text
    assert "will be lost" in text


def test_remote_capture_link_silences_the_warning() -> None:
    env = {
        **CLOUD,
        "OPENSHARD_REMOTE_CAPTURE_URL": "https://capture.example",
        "OPENSHARD_REMOTE_TOKEN": "t",
    }
    assert temporary_machine.warning(env) is None


def test_platform_connection_silences_the_warning(tmp_path) -> None:
    from openshard.sync.config import API_KEY_ENV, ENDPOINT_ENV, ORG_ENV

    env = {**CLOUD, ENDPOINT_ENV: "https://platform.example", ORG_ENV: "org_1", API_KEY_ENV: "k"}
    assert temporary_machine.warning(env) is None


def test_remote_capture_switched_off_still_warns() -> None:
    env = {
        **CLOUD,
        "OPENSHARD_REMOTE_CAPTURE_URL": "https://capture.example",
        "OPENSHARD_REMOTE_TOKEN": "t",
        "OPENSHARD_REMOTE_CAPTURE": "off",
    }
    assert temporary_machine.warning(env) is not None


def _repo(tmp_path, monkeypatch):
    """A repository holding one imported Receipt."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    state = tmp_path / ".openshard"
    state.mkdir()
    entry = {
        "schema_version": "1.2",
        "timestamp": "2026-12-10T21:48:16Z",
        "task": "a task",
        "executor": "claude_code_import",
        "import_source": "claude_code",
    }
    (state / "runs.jsonl").write_text(json.dumps(entry) + "\n")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_history_warns_on_a_temporary_machine(tmp_path, monkeypatch) -> None:
    _repo(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    result = CliRunner().invoke(cli, ["history"])
    assert result.exit_code == 0, result.output
    assert "will be lost" in result.stderr
    assert "will be lost" not in result.stdout


def test_history_json_stays_clean_on_a_temporary_machine(tmp_path, monkeypatch) -> None:
    _repo(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    result = CliRunner().invoke(cli, ["history", "--json"])
    json.loads(result.stdout)


def test_history_is_quiet_on_a_laptop(tmp_path, monkeypatch) -> None:
    _repo(tmp_path, monkeypatch)
    result = CliRunner().invoke(cli, ["history"])
    assert "will be lost" not in result.output


def test_last_warns_on_a_temporary_machine(tmp_path, monkeypatch) -> None:
    _repo(tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    result = CliRunner().invoke(cli, ["last"])
    assert result.exit_code == 0, result.output
    assert "will be lost" in result.stderr
