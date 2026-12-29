"""Regression coverage for Claude capture self-healing.

The direct HTTP hook remains the fast path.  The async command watchdog is
only a safety net: it must do nothing when the HTTP path is healthy, and it
must recover the event when the service/config cannot be trusted.
"""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from openshard.adapters import capture_auth
from openshard.adapters import claude_capture_client as client
from openshard.adapters.claude_hooks_install import (
    HTTP_EVENTS,
    WATCHDOG_COMMAND,
    build_hook_config,
    capability_state,
    installed_hook_port,
)
from tests.capture_fixtures import _make_repo, _payload


def _write_claude_settings(repo: Path, port: int, env: dict, *, capability: str | None = None) -> Path:
    token = capture_auth.load_token(env) or capture_auth.ensure_token(env)
    assert token is not None
    if capability is None:
        capability = capture_auth.repo_capability(token, repo, "claude_code")
    path = repo / ".claude" / "settings.local.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"hooks": build_hook_config(port, capability=capability)}),
        encoding="utf-8",
    )
    return path


def test_watchdog_is_noop_when_http_path_is_healthy(service, capture_env, repo):
    env = {**capture_env, "CLAUDE_PROJECT_DIR": str(repo)}
    _write_claude_settings(repo, service.port, env)

    with patch.object(client, "_run_hook_raw", side_effect=AssertionError("must not duplicate a healthy HTTP event")):
        label = client.run_claude_watchdog(
            io.BytesIO(_payload("PostToolUse", repo, tool_name="Bash", tool_input={"command": "echo ok"})),
            env=env,
        )

    assert label == "healthy"


def _linked_worktree(repo: Path, path: Path) -> Path:
    git = ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "Start"], cwd=repo, check=True)
    subprocess.run([*git, "worktree", "add", "-q", str(path), "-b", "linked"], cwd=repo, check=True)
    return path


def test_watchdog_is_noop_in_a_worktree_that_runs_the_main_checkouts_hooks(service, capture_env, repo, tmp_path):
    """Claude Code loads the main checkout's hooks in a linked worktree; forwarding too counted every event twice."""
    _write_claude_settings(repo, service.port, capture_env)
    linked = _linked_worktree(repo, tmp_path / "linked")
    env = {**capture_env, "CLAUDE_PROJECT_DIR": str(linked)}

    with patch.object(client, "_run_hook_raw", side_effect=AssertionError("the HTTP hook already recorded this event")):
        label = client.run_claude_watchdog(
            io.BytesIO(_payload("PostToolUse", linked, tool_name="Bash", tool_input={"command": "echo ok"})),
            env=env,
        )

    assert label == "healthy"


def test_a_worktree_session_heals_the_main_checkouts_hooks_it_runs_on(service, capture_env, repo, tmp_path):
    stale_port = service.port + 1 if service.port < 65535 else service.port - 1
    path = _write_claude_settings(repo, stale_port, capture_env)
    linked = _linked_worktree(repo, tmp_path / "linked")
    env = {**capture_env, "CLAUDE_PROJECT_DIR": str(linked)}

    client._heal_claude_hook_config(_payload("SessionStart", linked, source="startup"), env, desired_port=service.port)

    assert installed_hook_port(json.loads(path.read_text(encoding="utf-8"))) == service.port
    assert not (linked / ".claude").exists()


def test_watchdog_recovers_when_service_is_unavailable(capture_env, repo):
    env = {**capture_env, "CLAUDE_PROJECT_DIR": str(repo)}
    _write_claude_settings(repo, client.resolve_port(env), env)

    with patch.object(client, "health", return_value=None), \
         patch.object(client, "_run_hook_raw", return_value="record_created") as recover:
        label = client.run_claude_watchdog(
            io.BytesIO(_payload("UserPromptSubmit", repo, prompt="keep this event")),
            env=env,
        )

    assert label == "record_created"
    recover.assert_called_once()


def test_watchdog_recovers_when_http_hook_points_at_stale_port(service, capture_env, repo):
    env = {**capture_env, "CLAUDE_PROJECT_DIR": str(repo)}
    stale_port = service.port + 1 if service.port < 65535 else service.port - 1
    _write_claude_settings(repo, stale_port, env)

    with patch.object(client, "_run_hook_raw", return_value="forwarded") as recover, \
         patch.object(client, "_heal_claude_hook_config") as heal:
        label = client.run_claude_watchdog(
            io.BytesIO(_payload("Stop", repo)),
            env=env,
        )

    assert label == "forwarded"
    recover.assert_called_once()
    heal.assert_called_once()


def test_watchdog_recovers_when_http_capability_is_stale(service, capture_env, repo):
    env = {**capture_env, "CLAUDE_PROJECT_DIR": str(repo)}
    _write_claude_settings(repo, service.port, env, capability="stale-capability")

    with patch.object(client, "_run_hook_raw", return_value="forwarded") as recover:
        label = client.run_claude_watchdog(
            io.BytesIO(_payload("PostToolUseFailure", repo, tool_name="Bash", tool_input={"command": "false"})),
            env=env,
        )

    assert label == "forwarded"
    recover.assert_called_once()


def test_watchdog_forwards_when_the_session_left_its_project_and_the_service_cannot_follow(capture_env, repo, tmp_path):
    """An older service resolves the root from cwd alone and refuses the project's capability there."""
    env = {**capture_env, "CLAUDE_PROJECT_DIR": str(repo)}
    port = client.resolve_port(env)
    _write_claude_settings(repo, port, env)
    elsewhere = _make_repo(tmp_path / "elsewhere")
    old_service = {"ok": True, "credential": "accepted", "version": "0.4.9", "port": port}

    with patch.object(client, "health", return_value=old_service), \
         patch.object(client, "_run_hook_raw", return_value="forwarded") as recover, \
         patch.object(client, "_heal_claude_hook_config"):
        label = client.run_claude_watchdog(
            io.BytesIO(_payload("PostToolUse", elsewhere, tool_name="Bash", tool_input={"command": "pytest"})),
            env=env,
        )

    assert label == "forwarded"
    recover.assert_called_once()


def test_watchdog_stays_quiet_when_the_service_resolves_the_project_itself(service, capture_env, repo, tmp_path):
    env = {**capture_env, "CLAUDE_PROJECT_DIR": str(repo)}
    _write_claude_settings(repo, service.port, env)
    elsewhere = _make_repo(tmp_path / "elsewhere")

    with patch.object(client, "_run_hook_raw", side_effect=AssertionError("the HTTP hook already recorded this event")):
        label = client.run_claude_watchdog(
            io.BytesIO(_payload("PostToolUse", elsewhere, tool_name="Bash", tool_input={"command": "pytest"})),
            env=env,
        )

    assert label == "healthy"


def test_watchdog_forwards_when_the_http_request_resolves_no_repository(service, capture_env, repo, tmp_path):
    """A cwd outside every repository: the service would ignore the HTTP copy, so the command copy must record it."""
    env = {**capture_env, "CLAUDE_PROJECT_DIR": str(repo)}
    _write_claude_settings(repo, service.port, env)

    with patch.object(client, "_run_hook_raw", return_value="forwarded") as recover, \
         patch.object(client, "_claude_repo_root", side_effect=lambda raw, e: repo if e.get("CLAUDE_PROJECT_DIR") else None):
        label = client.run_claude_watchdog(
            io.BytesIO(_payload("PostToolUse", repo, tool_name="Bash", tool_input={"command": "pytest"})),
            env=env,
        )

    assert label == "forwarded"
    recover.assert_called_once()


def test_session_start_heals_stale_port_for_next_session(service, capture_env, repo):
    env = {**capture_env, "CLAUDE_PROJECT_DIR": str(repo)}
    stale_port = service.port + 1 if service.port < 65535 else service.port - 1
    path = _write_claude_settings(repo, stale_port, env)

    client._heal_claude_hook_config(
        _payload("SessionStart", repo, source="startup"),
        env,
        desired_port=service.port,
    )

    settings = json.loads(path.read_text(encoding="utf-8"))
    assert installed_hook_port(settings) == service.port
    assert capability_state(settings, repo, env=env) == "ok"
    for event in HTTP_EVENTS:
        hooks = settings["hooks"][event][0]["hooks"]
        assert hooks[0]["type"] == "http"
        assert hooks[1]["command"] == WATCHDOG_COMMAND
        assert hooks[1]["async"] is True


def test_session_start_upgrades_healthy_legacy_http_layout(service, capture_env, repo):
    """A user upgrading from the HTTP-only layout gets the watchdog next session."""
    env = {**capture_env, "CLAUDE_PROJECT_DIR": str(repo)}
    path = _write_claude_settings(repo, service.port, env)
    settings = json.loads(path.read_text(encoding="utf-8"))
    for event in HTTP_EVENTS:
        settings["hooks"][event][0]["hooks"] = settings["hooks"][event][0]["hooks"][:1]
    path.write_text(json.dumps(settings), encoding="utf-8")

    client._heal_claude_hook_config(
        _payload("SessionStart", repo, source="startup"),
        env,
        desired_port=service.port,
    )

    healed = json.loads(path.read_text(encoding="utf-8"))
    assert installed_hook_port(healed) == service.port
    assert capability_state(healed, repo, env=env) == "ok"
    for event in HTTP_EVENTS:
        hooks = healed["hooks"][event][0]["hooks"]
        assert len(hooks) == 2
        assert hooks[1]["command"] == WATCHDOG_COMMAND
        assert hooks[1]["async"] is True


def test_watchdog_command_has_a_fast_entrypoint(monkeypatch):
    """The async safety net must not import the full CLI on every event."""
    import sys

    from openshard.cli import entrypoint

    called = []

    def fake_watchdog(stream, *, env=None):
        called.append(stream)
        return "healthy"

    monkeypatch.setattr(client, "run_claude_watchdog", fake_watchdog)
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))

    assert entrypoint._try_fast_path(["hooks", "claude-watchdog"]) is True
    assert len(called) == 1
