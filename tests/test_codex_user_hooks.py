"""Install once, capture every repository and worktree: Codex hooks in the user's own Codex folder."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from openshard.adapters import codex_user_hooks as cu
from openshard.adapters.codex_hooks_install import HOOK_EVENTS, HOOKS_RELPATH, install_codex_hooks
from openshard.cli.entrypoint import _try_fast_path
from openshard.cli.main import cli
from tests.capture_fixtures import _make_repo
from tests.test_codex_trust import SNAKE


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    folder = tmp_path / "codex-home"
    folder.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(folder))
    return folder


@pytest.fixture
def delivered(monkeypatch) -> list[dict]:
    """Every payload handed to the capture service, with the agent and spawn choice it came with."""
    got: list[dict] = []

    def take(stream, *, env, event_override, agent, spawn):
        assert "CLAUDE_PROJECT_DIR" not in env
        got.append({**json.loads(stream.read()), "agent": agent, "spawn": spawn})
        return "forwarded"

    monkeypatch.setattr("openshard.adapters.claude_capture_client.run_hook_via_service", take)
    return got


def _event(cwd: Path, event: str = "SessionStart") -> io.BytesIO:
    return io.BytesIO(json.dumps({"hook_event_name": event, "session_id": "s-1", "cwd": str(cwd)}).encode())


def _record(home: Path, repo: Path, *, trusted: bool, approved: tuple[str, ...]) -> None:
    lines = [f"[projects.'{repo.resolve()}']", 'trust_level = "trusted"'] if trusted else []
    for event in approved:
        lines += [f"[hooks.state.'{(repo / HOOKS_RELPATH).resolve()}:{SNAKE[event]}:0:0']", 'trusted_hash = "sha256:a"']
    (home / "config.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_install_keeps_other_hooks_is_idempotent_and_uninstall_removes_only_ours(home):
    path = home / "hooks.json"
    own = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}
    path.write_text(json.dumps(own), encoding="utf-8")
    assert cu.install_codex_user_hooks().status in ("installed", "updated")
    hooks = json.loads(path.read_text(encoding="utf-8"))["hooks"]
    commands = {event: [h["command"] for g in hooks[event] for h in g["hooks"]] for event in hooks}
    assert set(commands) == set(HOOK_EVENTS)
    assert commands["Stop"] == ["echo mine", "openshard hooks codex --scope user"]
    assert commands["SessionEnd"] == ["openshard hooks codex --scope user --no-spawn"]
    assert cu.install_codex_user_hooks().status == "already_installed"
    assert cu.uninstall_codex_user_hooks().status == "removed"
    left = json.loads(path.read_text(encoding="utf-8"))["hooks"]
    assert [h["command"] for groups in left.values() for g in groups for h in g["hooks"]] == ["echo mine"]


def test_a_file_that_is_not_json_is_left_alone(home):
    (home / "hooks.json").write_text("{ not json", encoding="utf-8")
    assert cu.install_codex_user_hooks().status == "error"
    assert (home / "hooks.json").read_text(encoding="utf-8") == "{ not json"


def test_a_worktree_of_a_set_up_repository_is_delivered(tmp_path, home, delivered):
    repo = _make_repo(tmp_path / "repo")
    install_codex_hooks(repo_root=repo)
    _record(home, repo, trusted=True, approved=HOOK_EVENTS)
    tree = tmp_path / "tree"
    subprocess.run(["git", "worktree", "add", "-q", str(tree), "-b", "side"], cwd=repo, check=True)
    assert not (tree / HOOKS_RELPATH).exists()
    assert cu.run_codex_user_hook(_event(tree)) == "forwarded"
    assert [(d["cwd"], d["agent"]) for d in delivered] == [(str(tree), "codex")]


@pytest.mark.parametrize(("trusted", "approved", "stands_aside"), [
    (True, HOOK_EVENTS, True),
    (True, (), False),
    (True, HOOK_EVENTS[:2], False),
    (False, (), False),
])
def test_it_stands_aside_only_for_hooks_codex_will_run(tmp_path, home, delivered, trusted, approved, stands_aside):
    repo = _make_repo(tmp_path / "repo")
    install_codex_hooks(repo_root=repo)
    _record(home, repo, trusted=trusted, approved=approved)
    outcome = cu.run_codex_user_hook(_event(repo))
    assert outcome == ("skipped: this repository has its own Openshard hooks" if stands_aside else "forwarded")
    assert len(delivered) == (0 if stands_aside else 1)


def test_a_folder_that_is_not_a_repository_and_the_home_directory_are_skipped(tmp_path, home, delivered, monkeypatch):
    folder = tmp_path / "Downloads"
    folder.mkdir()
    person = _make_repo(tmp_path / "person")
    monkeypatch.setattr(Path, "home", lambda: person)
    assert cu.run_codex_user_hook(_event(folder)) == "skipped: not inside a git repository"
    assert cu.run_codex_user_hook(_event(person)).startswith("skipped: ")
    assert cu.run_codex_user_hook(io.BytesIO(b"nope")).startswith("skipped: ")
    assert delivered == []


def test_codexs_own_folder_wins_over_a_surrounding_claude_session(tmp_path, home, delivered):
    repo, other = _make_repo(tmp_path / "repo"), tmp_path / "elsewhere"
    other.mkdir()
    assert cu.run_codex_user_hook(_event(repo), env={"CODEX_HOME": str(home), "CLAUDE_PROJECT_DIR": str(other)}) == "forwarded"
    assert delivered[0]["cwd"] == str(repo)


@pytest.mark.parametrize("fast", [True, False])
def test_the_installed_command_reaches_it_on_both_paths(tmp_path, home, delivered, monkeypatch, fast):
    repo = _make_repo(tmp_path / "repo")
    args = ["hooks", "codex", "--scope", "user", "--no-spawn"]
    if fast:
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(_event(repo, "SessionEnd")))
        assert _try_fast_path(args)
    else:
        assert CliRunner().invoke(cli, args, input=_event(repo, "SessionEnd").read()).exit_code == 0
    assert [(d["hook_event_name"], d["spawn"]) for d in delivered] == [("SessionEnd", False)]


def test_cli_says_the_hooks_need_approving(home):
    result = CliRunner().invoke(cli, ["capture", "install", "codex", "--global"])
    assert result.exit_code == 0, result.output
    assert "until you approve these hooks" in result.output and "/hooks" in result.output
    again = json.loads(CliRunner().invoke(cli, ["capture", "install", "codex", "--global", "--json"]).output)
    assert again["status"] == "already_installed" and "/hooks" in again["next_step"]
    assert CliRunner().invoke(cli, ["capture", "uninstall", "codex", "--global"]).exit_code == 0
