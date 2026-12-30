"""What older versions left behind keeps working: a hook in an agent's settings, and records of runs Openshard made."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest
from click.testing import CliRunner

from openshard.cli.main import cli


@pytest.mark.parametrize("agent", ["claude", "codex"])
@pytest.mark.parametrize("extra", [[], ["--hosted"]])
def test_an_installed_learning_hook_is_silent_and_never_stops_a_message(agent, extra, tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "openshard.cli.entrypoint", "learn", "hook", agent, *extra],
        input=json.dumps({"prompt": "hello"}), capture_output=True, text=True, cwd=tmp_path, timeout=60,
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert list(tmp_path.iterdir()) == []


def test_a_stored_native_run_still_shows_its_receipt_and_where_the_detail_is(tmp_path, monkeypatch):
    (tmp_path / ".openshard").mkdir()
    (tmp_path / ".openshard" / "runs.jsonl").write_text(json.dumps({
        "timestamp": "2026-12-01T10:00:00Z", "task": "add feature", "workflow": "native",
        "verification_attempted": True, "verification_passed": True, "files_updated": 2,
        "native_meta": {"backend": "builtin"},
    }) + "\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, ["last", "--full"])
    assert result.exit_code == 0, result.output
    assert "add feature" in result.output and "Verified    Passed" in result.output
    assert "This was an Openshard Native run. Its step-by-step detail is kept in .openshard/runs.jsonl." in result.output


@pytest.mark.parametrize("command", ["run", "osn", "plan", "tui", "models", "insights", "learn", "eval"])
def test_a_removed_command_says_so_instead_of_failing_oddly(command, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, [command])
    assert result.exit_code == 2 and f"No such command '{command}'" in result.output
