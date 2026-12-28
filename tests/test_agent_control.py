"""``openshard control``: organisation rules answered before Claude Code acts (docs/agent-control.md)."""

import io
import json
import threading
import time
from dataclasses import replace
from pathlib import Path

import jsonschema
import pytest
from click.testing import CliRunner

from openshard.adapters import agent_control
from openshard.adapters.claude_hooks import handle_claude_hook, handle_hook
from openshard.cli.control_cmd import AGENTS, configure, control_group, installed
from openshard.history.agent_control import sync_block
from openshard.history.receipt_render import render_compact_shard_receipt
from openshard.history.shard_contract import build_shard_receipt
from openshard.history.store import load_history
from openshard.policy import agent_policy
from openshard.policy.agent_gate import TIME_LIMIT, evaluate_tool_call
from openshard.sync import envelope
from openshard.sync.config import save_link
from openshard.sync.policies import (
    OrganisationPermissions,
    OrganisationPolicyState,
    PolicyUnavailable,
    resolve_organisation_policy,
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


@pytest.mark.parametrize("command", [
    "cat <<EOF" + "\n" * 100_000 + "git push", "cat <<x\n" * 20_000 + "git push",
    "cat <<x\na\nx\n" * 20_000 + "git push", "cat <<< EOF\ngit push\nEOF", "cat <<EOF\nEOF\ngit push",
], ids=["blank lines", "unclosed", "closed", "here-string", "empty"])
def test_heredocs_do_not_hide_or_slow_down_a_blocked_command(command):
    started = time.process_time()
    assert evaluate_tool_call("Bash", {"command": command}, Path("/"), RULES).decision == "deny"
    assert time.process_time() - started < 5  # the agent gives the hook 10 seconds


MANY_RULES = replace(RULES, blocked_command_prefixes=(*(f"tool{i} do" for i in range(99)), "git push"))


@pytest.mark.parametrize("command", [
    ":\n" * 40_000, "\n".join(f"a{i}" for i in range(28_000)) + "\n", "bash -c '$(`" + ";a" * 95_000 + "`)'\n",
    "bash -c \"bash -c 'bash -c \\\"$(`" + ";a" * 95_000 + "`)\\\"'\"\n",
], ids=["one command repeated", "many commands", "nested", "nested deeper"])
def test_padding_never_gets_a_blocked_command_through_with_the_most_rules_allowed(command):
    started = time.monotonic()
    decision = evaluate_tool_call("Bash", {"command": command + "git push"}, Path("/"), MANY_RULES)
    assert decision is not None and decision.decision in ("deny", "ask")
    assert time.monotonic() - started < TIME_LIMIT + 3  # the agent gives the hook 10 seconds


@pytest.mark.parametrize(("tool", "command"), [
    ("Bash", "ls"), ("Bash", "cat <<EOF\nx\nEOF"), ("apply_patch", "*** Add File: src/a.py\n+x\n"),
])
def test_a_check_that_is_out_of_time_asks(repo, tool, command):
    assert evaluate_tool_call(tool, {"command": command}, repo, RULES) is None
    assert evaluate_tool_call(tool, {"command": command}, repo, RULES, time.monotonic() - 1).decision == "ask"


def test_a_patch_naming_many_files_is_answered_in_time(repo):
    started = time.monotonic()
    patch = "".join(f"*** Add File: d{i}/f\n+x\n" for i in range(150_000)) + "*** Add File: infra/prod/a.tf\n+x\n"
    assert evaluate_tool_call("apply_patch", {"command": patch}, repo, RULES).decision in ("deny", "ask")
    assert time.monotonic() - started < TIME_LIMIT + 3
    assert evaluate_tool_call("apply_patch", {"command": "*** Add File: " + "x/" * 500_000 + "\n"}, repo, RULES).decision == "ask"


def test_reading_the_rules_counts_towards_the_time(repo, env, monkeypatch):
    monkeypatch.setattr(agent_control, "TIME_LIMIT", 0.05)
    monkeypatch.setattr(agent_policy, "fetch_organisation_policy", lambda link, **_: time.sleep(0.2) or STATE)
    assert _answer(repo, env, command="ls") == "ask"


def test_a_network_that_never_answers_does_not_hold_up_the_check(repo, env, monkeypatch):
    never = threading.Event()
    monkeypatch.setattr(agent_policy, "FETCH_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(agent_policy, "fetch_organisation_policy", lambda link, **_: never.wait(30))
    started = time.monotonic()
    assert _answer(repo, env, command="ls") == "deny"  # no saved copy: the rules are unknown
    assert time.monotonic() - started < 5
    never.set()


def test_a_command_too_long_to_check_asks(repo, env):
    assert _answer(repo, env, command="echo " + "a" * 300_000) == "ask"
    assert _answer(repo, env, command="cat > a.txt <<EOF\n" + "a" * 300_000 + "\nEOF") is None
    assert evaluate_tool_call("Bash", {"command": "echo " + "a" * 300_000}, repo,
                              replace(RULES, blocked_command_prefixes=())) is None


def test_a_padded_patch_is_read_quickly(repo):
    started = time.process_time()
    patch = "\n" * 100_000 + "*** Update File: infra/prod/a.tf" + " " * 100_000 + "\n"
    assert evaluate_tool_call("apply_patch", {"command": patch}, repo, RULES).decision == "deny"
    assert time.process_time() - started < 5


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


def test_unknown_rules_are_never_no_rules_and_a_saved_copy_keeps_applying(env):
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


def test_an_unreadable_payload_asks_and_unknown_rules_stop_the_step(repo, env, monkeypatch):
    out = io.StringIO()
    agent_control.run_hook(io.StringIO("not json"), out, env)
    assert '"ask"' in out.getvalue()
    monkeypatch.setattr(agent_policy, "fetch_organisation_policy", lambda link, **_: None)
    assert _answer(repo, env, command="ls") == "deny"


@pytest.mark.parametrize("damaged", ['{"endpoint": "http', "{}", "", None], ids=["cut off", "no key", "empty", "a folder"])
def test_a_damaged_login_stops_the_agent_and_logging_in_again_frees_it(repo, tmp_path, monkeypatch, damaged):
    home = tmp_path / "home"
    home.mkdir()
    only_file = {"OPENSHARD_HOME": str(home)}
    monkeypatch.setattr(agent_policy, "fetch_organisation_policy", lambda link, **_: STATE)
    monkeypatch.chdir(repo)
    assert _answer(repo, only_file, command="ls") is None  # never logged in: no rules to apply
    if damaged is None:
        (home / "platform.json").mkdir()
    else:
        (home / "platform.json").write_text(damaged)
    assert _answer(repo, only_file, command="ls") == "deny"
    assert _codex(repo, only_file, monkeypatch, "ls")["permissionDecision"] == "deny"
    with pytest.raises(PolicyUnavailable):  # `openshard run` stops as well
        resolve_organisation_policy(only_file, fetcher=lambda link: STATE)
    monkeypatch.setenv("OPENSHARD_HOME", str(home))
    assert "Run `openshard login` again" in CliRunner().invoke(control_group, ["status"]).output
    if damaged is not None:
        save_link(endpoint="https://platform.example.test", organisation_id=ORG, api_key="osk_" + "a" * 24, env=only_file)
        assert _answer(repo, only_file, command="ls") is None


def test_a_wrong_key_in_the_environment_is_not_no_login(repo, env):
    assert _answer(repo, {**env, "OPENSHARD_PLATFORM_API_KEY": "wrong"}, command="ls") == "deny"


def test_the_agent_is_not_told_how_to_switch_the_rules_off(repo, env, monkeypatch):
    monkeypatch.setattr(agent_policy, "fetch_organisation_policy", lambda link, **_: None)
    for agent in AGENTS:
        reason = _codex(repo, env, monkeypatch, "ls", agent=agent)["permissionDecisionReason"]
        assert "openshard control status" in reason and "uninstall" not in reason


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
    assert sent["receipt"]["agent_control"] == {
        "version": 1, "enforced_by": "claude_code_pretooluse_hook", "denied": 1, "asked": 1,
        "rules": {"blocked_command": 1, "file_needs_approval": 1}, "policy_version": 3}


def test_only_known_codes_leave_the_machine():
    """The rows come from a file the agent can write."""
    row = {"rule": "secret-word", "reason": "secret-word", "policy_version": "secret-word"}
    block = {"version": 1, "enforced_by": "codex_pretooluse_hook", "denied": 1, "asked": 0, "decisions": [row, "x"]}
    assert sync_block(block) == {"version": 1, "enforced_by": "codex_pretooluse_hook", "denied": 1, "asked": 0,
                                 "rules": {}, "policy_version": None}
    for bad in ({**block, "enforced_by": "secret-word"}, {**block, "denied": "1"}, {**block, "denied": 0}, None):
        assert sync_block(bad) is None


def test_an_older_platform_still_gets_the_receipt():
    assert "agent_control" in envelope.OPTIONAL_RECEIPT_KEYS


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


def _codex(repo, env, monkeypatch, command, tool="Bash", session="c-1", agent="codex", **extra):
    monkeypatch.chdir(repo)
    out = io.StringIO()
    payload = {"hook_event_name": "PreToolUse", "session_id": session, "cwd": str(repo), "tool_name": tool,
               "tool_input": {"command": command}, **extra}
    codex_env = {k: v for k, v in env.items() if k != "CLAUDE_PROJECT_DIR"}
    agent_control.run_hook(io.StringIO(json.dumps(payload)), out, codex_env, agent=agent)
    return json.loads(out.getvalue())["hookSpecificOutput"] if out.getvalue() else None


def _patch(*lines):
    return "\n".join(["*** Begin Patch", *lines, "*** End Patch"])


@pytest.mark.parametrize(("patch", "refused"), [
    (_patch("*** Add File: infra/prod/a.tf", "+x"), True),
    (_patch("*** Update File: src/a.py", "*** Move to: infra/prod/a.py", "@@", "-a", "+b"), True),
    (_patch(*(f"*** Add File: src/{i}.py\n+x" for i in range(40)), "  *** Delete File: infra/prod/a.tf"), True),
    (_patch("*** Add File: migrations/1.sql", "+x"), True),  # needs approval, which Codex cannot ask for
    (_patch("*** Add File: notes.md", "+*** Add File: infra/prod/a.tf"), False),
    (_patch("*** Add File: src/ok.py", "+x"), False),
])
def test_codex_patches_are_refused_by_the_files_they_name(repo, env, monkeypatch, patch, refused):
    for tool, command in (("apply_patch", patch), ("Bash", f"apply_patch <<'EOF'\n{patch}\nEOF")):
        answer = _codex(repo, env, monkeypatch, command, tool)
        assert (answer or {}).get("permissionDecision") == ("deny" if refused else None)


def test_codex_is_never_answered_ask(repo, env, monkeypatch):
    """Codex ignores ``ask`` and runs the step, so an answer that needs a person is a refusal that says so."""
    assert _codex(repo, env, monkeypatch, "terraform apply")["permissionDecision"] == "deny"
    unclear = _codex(repo, env, monkeypatch, "terraform apply 'oops")
    assert unclear["permissionDecision"] == "deny" and "ask a person" in unclear["permissionDecisionReason"]
    monkeypatch.setattr(agent_policy, "current_policy", None)
    monkeypatch.setattr(agent_control, "current_policy", None)  # a fault in the check itself
    assert _codex(repo, env, monkeypatch, "ls")["permissionDecision"] == "deny"


def test_a_codex_receipt_names_the_codex_hook_and_counts_a_review_once(repo, env, monkeypatch):
    def hook(event, **fields):
        handle_hook({"hook_event_name": event, "session_id": "c-1", "cwd": str(repo), "transcript_path": "",
                            **fields}, agent="codex", env={})

    hook("SessionStart", source="startup", model="gpt-6")
    hook("UserPromptSubmit", prompt="Ship it")
    _codex(repo, env, monkeypatch, "terraform apply")
    _codex(repo, env, monkeypatch, "terraform apply", review_only=True)
    hook("Stop")
    block = load_history(repo / ".openshard" / "runs.jsonl", coerce=False)[-1]["capture"]["agent_control"]
    assert (block["enforced_by"], block["denied"], block["asked"]) == ("codex_pretooluse_hook", 1, 0)


@pytest.mark.parametrize(("agent", "other"), [("claude", "codex"), ("codex", "claude")])
def test_install_stops_the_step_when_the_check_itself_fails(repo, agent, other):
    assert configure(repo, agent) is True and configure(repo, agent) is False
    group = json.loads((repo / AGENTS[agent].settings).read_text())["hooks"]["PreToolUse"][0]
    assert group["hooks"][0]["onFailure"] == "block" and installed(repo, agent) and not installed(repo, other)
    assert configure(repo, agent, remove=True) is True and not installed(repo, agent)


def test_a_hook_from_an_older_openshard_is_pointed_out_and_replaced(repo, monkeypatch):
    monkeypatch.chdir(repo)
    configure(repo)
    path = repo / AGENTS["claude"].settings
    settings = json.loads(path.read_text())
    del settings["hooks"]["PreToolUse"][0]["hooks"][0]["onFailure"]
    path.write_text(json.dumps(settings))
    assert "Run `openshard control install claude` again" in CliRunner().invoke(control_group, ["status"]).output
    assert configure(repo) is True
    assert "Claude Code: on\n" in CliRunner().invoke(control_group, ["status"]).output
    assert len(json.loads(path.read_text())["hooks"]["PreToolUse"]) == 1


def test_install_keeps_other_settings_and_uninstall_restores_them(repo, monkeypatch):
    path = repo / ".claude" / "settings.local.json"
    path.parent.mkdir()
    mine = {"permissions": {"allow": ["Bash(ls)"]},
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "mine"}]}]}}
    path.write_text(json.dumps(mine))
    assert configure(repo) is True and configure(repo) is False
    commands = [h["command"] for g in json.loads(path.read_text())["hooks"]["PreToolUse"] for h in g["hooks"]]
    assert commands == ["mine", AGENTS["claude"].command] and installed(repo)
    assert configure(repo, remove=True) is True
    assert json.loads(path.read_text()) == mine
    monkeypatch.chdir(repo)
    assert "Claude Code: off" in CliRunner().invoke(control_group, ["status"]).output


def test_status_does_not_call_codex_on_until_codex_approved_the_hook(repo, tmp_path, monkeypatch):
    """Codex skips a hook nobody approved, so "on" would be false (seen live with 0.180.0)."""
    monkeypatch.chdir(repo)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    configure(repo, "codex")
    assert "Codex: installed, but not approved" in CliRunner().invoke(control_group, ["status"]).output
    (tmp_path / "codex").mkdir()
    key = f"{(repo / '.codex/hooks.json').resolve()}:pre_tool_use:0:0"
    (tmp_path / "codex/config.toml").write_text(f"[hooks.state.'{key}']\ntrusted_hash = 'sha256:ab'\n")
    assert "Codex: on" in CliRunner().invoke(control_group, ["status"]).output
