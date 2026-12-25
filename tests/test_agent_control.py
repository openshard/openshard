"""``openshard control``: organisation rules answered before Claude Code acts (docs/agent-control.md)."""

import io
import json
from dataclasses import replace

import jsonschema
import pytest
from click.testing import CliRunner

from openshard.adapters import agent_control
from openshard.adapters.claude_hooks import handle_claude_hook
from openshard.cli.control_cmd import HOOK_COMMAND, configure, control_group, installed
from openshard.history.receipt_render import render_compact_shard_receipt
from openshard.history.shard_contract import build_shard_receipt
from openshard.history.store import load_history
from openshard.policy import agent_policy
from openshard.policy.agent_gate import evaluate_tool_call
from openshard.sync import envelope
from openshard.sync.policies import (
    OrganisationPermissions,
    OrganisationPolicyState,
    PolicyUnavailable,
)
from tests.capture_fixtures import _make_repo
from tests.test_steering_capture import SCHEMA

ORG = "11111111-2222-3333-4444-555555555555"
RULES = OrganisationPermissions(("infra/prod/**",), ("migrations/**",), ("terraform apply", "git push"))
MODELS = {"allowed_models": [], "blocked_models": [], "allowed_providers": [], "blocked_providers": [],
          "max_cost_class": None, **{f"allow_{k}": True for k in (
              "specialist", "experimental", "watchlist", "deprecated", "open_weight", "fallback", "openrouter_wide")}}
STATE = OrganisationPolicyState(ORG, 3, "sha256:" + "a" * 64, {
    "schema_version": 1, "models": MODELS,
    "budgets": {"max_spend_usd": None, "max_attempts": None, "max_commands": None, "max_writes": None},
    "permissions": RULES.to_dict()}, "fresh")


@pytest.fixture
def repo(tmp_path):
    return _make_repo(tmp_path / "widget")


@pytest.fixture
def env(tmp_path, repo, monkeypatch):
    values = {"OPENSHARD_HOME": str(tmp_path / "home"), "OPENSHARD_PLATFORM_ENDPOINT": "https://platform.example.test",
              "OPENSHARD_PLATFORM_ORG_ID": ORG, "OPENSHARD_PLATFORM_API_KEY": "osk_" + "a" * 24,
              "CLAUDE_PROJECT_DIR": str(repo)}
    monkeypatch.setattr(agent_policy, "fetch_organisation_policy", lambda link, **_: STATE)
    return values


def _answer(repo, env, tool="Bash", session="s-1", **tool_input):
    out = io.StringIO()
    payload = {"hook_event_name": "PreToolUse", "session_id": session, "cwd": str(repo), "tool_name": tool,
               "tool_input": tool_input}
    agent_control.run_hook(io.StringIO(json.dumps(payload)), out, env)
    return json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] if out.getvalue() else None


@pytest.mark.parametrize("command", [
    "terraform apply", "cd infra && terraform apply -auto-approve", "ls # now\nterraform apply",
    'bash -lc "cd infra; terraform apply"', "A=1 sudo -E terraform apply", "echo $(terraform apply)",
    "if true; then terraform apply; fi", "/usr/bin/git push origin main",
])
def test_a_blocked_command_is_refused_however_it_is_wrapped(repo, env, command):
    assert _answer(repo, env, command=command) == "deny"


@pytest.mark.parametrize("command", [
    "terraform plan", 'echo "terraform apply"', "git commit -m 'explain git push'",
    "cat > notes.md <<EOF\nterraform apply\nEOF", "git status",
])
def test_other_commands_get_no_answer_so_claudes_own_prompt_still_applies(repo, env, command):
    assert _answer(repo, env, command=command) is None


def test_a_command_that_cannot_be_read_asks_only_when_it_names_a_blocked_one(repo, env):
    assert _answer(repo, env, command="terraform apply 'oops") == "ask"
    assert _answer(repo, env, command="echo 'oops") is None


@pytest.mark.parametrize(("path", "answer"), [
    ("infra/prod/main.tf", "deny"), ("src/../infra/prod/main.tf", "deny"), ("INFRA/prod/main.tf", "deny"),
    ("migrations/0001.sql", "ask"), ("src/app.py", None), (".env", None),
])
def test_file_rules_follow_the_path_the_edit_lands_on(repo, env, path, answer):
    for tool in ("Edit", "Write"):
        assert _answer(repo, env, tool, file_path=str(repo / path)) == answer


def test_a_link_into_a_blocked_folder_is_refused(repo, env):
    (repo / "infra" / "prod").mkdir(parents=True)
    try:
        (repo / "shortcut").symlink_to(repo / "infra" / "prod", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks need a privilege here")
    assert _answer(repo, env, "Write", file_path=str(repo / "shortcut" / "main.tf")) == "deny"


def test_a_file_outside_any_repository_meets_no_repository_rule(tmp_path):
    assert evaluate_tool_call("Write", {"file_path": str(tmp_path / "infra/prod/x")}, tmp_path, RULES) is None


def test_no_platform_link_means_no_rules(repo, tmp_path):
    assert _answer(repo, {"OPENSHARD_HOME": str(tmp_path / "home")}, command="terraform apply") is None


def test_unknown_rules_ask_a_person_and_a_saved_copy_keeps_applying(env):
    with pytest.raises(PolicyUnavailable):
        agent_policy.current_policy(env, fetcher=lambda link: None, now=1000.0)
    assert agent_policy.current_policy(env, fetcher=lambda link: STATE, now=2000.0) == STATE
    calls = []
    offline = lambda link: calls.append(link)  # noqa: E731
    assert agent_policy.current_policy(env, fetcher=offline, now=2030.0) == STATE
    assert calls == []  # still fresh
    for now in (9000.0, 9030.0):
        assert agent_policy.current_policy(env, fetcher=offline, now=now) == replace(STATE, source="stale_cache")
    assert len(calls) == 1  # a Platform that is down is asked once a minute, not on every edit


def test_an_unreadable_payload_or_unknown_rules_ask(repo, env, monkeypatch):
    out = io.StringIO()
    agent_control.run_hook(io.StringIO("not json"), out, env)
    assert '"ask"' in out.getvalue()
    monkeypatch.setattr(agent_policy, "fetch_organisation_policy", lambda link, **_: None)
    assert _answer(repo, env, command="ls") == "ask"


def test_the_receipt_says_what_was_refused_without_the_path_or_command(repo, env):
    def hook(event, **fields):
        handle_claude_hook({"hook_event_name": event, "session_id": "s-1", "cwd": str(repo), "transcript_path": "",
                            **fields}, env={"CLAUDE_PROJECT_DIR": str(repo)})

    hook("SessionStart", source="startup", model="claude-opus-5-6")
    hook("UserPromptSubmit", prompt="Ship it")
    _answer(repo, env, command="terraform apply -var secret-word")
    _answer(repo, env, "Edit", file_path=str(repo / "migrations/secret-word.sql"))
    _answer(repo, env, session="s-2", command="terraform apply")
    hook("Stop")
    entries = load_history(repo / ".openshard" / "runs.jsonl", coerce=False)
    block = entries[-1]["capture"]["agent_control"]
    assert (block["denied"], block["asked"]) == (1, 1)
    assert block["decisions"][0]["policy_version"] == 3
    assert "secret-word" not in json.dumps(block)
    receipt = build_shard_receipt(entries[-1], index=0)
    assert receipt.policy_decisions == []  # Openshard did not control this run
    assert "1 step refused · 1 sent to a person to approve" in render_compact_shard_receipt(receipt)
    sent = envelope.build_envelope(entries[-1], 0, core_version="9.9.9")
    assert not list(jsonschema.Draft202012Validator(SCHEMA).iter_errors(sent))


def test_a_later_turn_does_not_repeat_an_earlier_turns_refusal(repo, env):
    from tests.capture_fixtures import next_second

    def hook(event, **fields):
        handle_claude_hook({"hook_event_name": event, "session_id": "s-1", "cwd": str(repo), "transcript_path": "",
                            **fields}, env={"CLAUDE_PROJECT_DIR": str(repo)})

    hook("SessionStart", source="startup", model="claude-opus-5-6")
    hook("UserPromptSubmit", prompt="Ship it")
    _answer(repo, env, command="terraform apply")
    hook("Stop")
    next_second()
    hook("UserPromptSubmit", prompt="Now the docs")
    hook("PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={})
    hook("Stop")
    captures = [e["capture"] for e in load_history(repo / ".openshard" / "runs.jsonl", coerce=False)]
    by_receipt = {c.get("turn_index", i): "agent_control" in c for i, c in enumerate(captures)}
    assert list(by_receipt.values())[0] is True and list(by_receipt.values())[-1] is False


def test_install_keeps_other_settings_and_uninstall_restores_them(repo, monkeypatch):
    path = repo / ".claude" / "settings.local.json"
    path.parent.mkdir()
    mine = {"permissions": {"allow": ["Bash(ls)"]},
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "mine"}]}]}}
    path.write_text(json.dumps(mine))
    assert configure(repo) is True and configure(repo) is False
    commands = [h["command"] for g in json.loads(path.read_text())["hooks"]["PreToolUse"] for h in g["hooks"]]
    assert commands == ["mine", HOOK_COMMAND] and installed(repo)
    assert configure(repo, remove=True) is True
    assert json.loads(path.read_text()) == mine
    monkeypatch.chdir(repo)
    assert "Claude Code: off" in CliRunner().invoke(control_group, ["status"]).output
