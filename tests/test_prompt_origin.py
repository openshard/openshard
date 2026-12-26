"""A message another agent sent is not the person stepping in (docs/steering-capture.md, "Who wrote a prompt")."""

import json
from pathlib import Path

import pytest

from openshard.adapters.claude_hooks import handle_claude_hook
from openshard.adapters.prompt_origin import prompt_origin
from openshard.history.steering import steering_evidence, summary_line
from openshard.sync import envelope
from tests.capture_fixtures import _make_repo

NOTE = "<note>\nNo, redo the changelog instead\n</note>\n"
CITED = '<cited id="cmsg_01" author="user" name="Sam">\nFix the login page\n</cited>\n'
OPEN = '<coordinator-relay>\n<relay from="{}" session="session_01" reason="message">\n'
END = "</relay>\n</coordinator-relay>"
COORDINATOR = (
    "<system-reminder>\nA message from this project’s coordinator session. Inside, "
    '<cited author="user"> entries are messages from members.\n\n'
    + OPEN.format("coordinator") + NOTE + END + "\n</system-reminder>"
)
THREAD = (
    "[MESSAGE FROM NON-USER SOURCE - NOT USER INPUT]\n<system-note>Thread state: quiet.</system-note>\n\n"
    "A message from another thread of this project.\n\n" + OPEN.format("thread") + NOTE + END
)
PEER = '<cross-session-message from="worker">Rebase first</cross-session-message>'
BARE = OPEN.format("coordinator") + NOTE + END


@pytest.mark.parametrize("prompt", [COORDINATOR, THREAD, PEER, BARE, f'<wake reason="external-event">\n{BARE}\n</wake>'])
def test_a_message_another_agent_wrote_is_an_agents(prompt):
    assert prompt_origin(prompt) == "agent"


@pytest.mark.parametrize("prompt", [
    None,
    "",
    "Fix the login page",
    OPEN.format("coordinator") + CITED + NOTE + END,
    BARE + '\n<wake reason="mention">\n<message trigger="true" from="human">Fix the login page</message>\n</wake>',
    f"Why does this relay fail?\n{BARE}",
])
def test_anything_carrying_a_persons_words_is_not(prompt):
    assert prompt_origin(prompt) is None


def _hook(repo: Path, event: str, **fields) -> None:
    payload = {"hook_event_name": event, "session_id": "s-1", "cwd": str(repo), "transcript_path": "", **fields}
    handle_claude_hook(payload, env={"CLAUDE_PROJECT_DIR": str(repo)})


def _session(repo: Path, *prompts: str) -> dict:
    _hook(repo, "SessionStart", source="startup", model="claude-opus-5-6")
    for prompt in prompts:
        _hook(repo, "UserPromptSubmit", prompt=prompt)
        _hook(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={})
        _hook(repo, "Stop")
    return json.loads((repo / ".openshard" / "runs.jsonl").read_text().splitlines()[-1])


@pytest.fixture
def session_receipts(monkeypatch):
    monkeypatch.setenv("OPENSHARD_TURN_RECEIPTS", "0")


def test_only_the_persons_messages_count_as_stepping_in(tmp_path, session_receipts):
    entry = _session(_make_repo(tmp_path / "factory"), "Fix the login page", COORDINATOR, "No, use the old colour")
    evidence = steering_evidence(entry)
    assert [e.get("origin") for e in evidence["events"]] == [None, "agent", None]
    facts = evidence["autonomy"]
    assert facts["human_inputs_by_kind"]["follow_up"] == 1
    assert facts["intents"] == {"correction": 1}
    assert summary_line(evidence) == "1 correction · 1 message from another agent"  # a next ask, not mid-task


def test_a_task_another_agent_started_has_no_person_in_it(tmp_path):
    entry = _session(_make_repo(tmp_path / "factory"), COORDINATOR)
    evidence = steering_evidence(entry)
    assert evidence["autonomy"]["human_inputs"] == 0
    sent = envelope.build_envelope(entry, 0, core_version="9.9.9")["receipt"]["steering"]
    assert sent["events"][0]["origin"] == "agent"
    assert "changelog" not in json.dumps(sent)


# T3 Code's own lines (withMessageSenderNote in its packages/contracts/src/orchestrationV2.ts, 64a13e6e).
T3_AGENT = '[T3 Code: the agent in T3 thread "t-1" sent this message, not the user.]\n\n'
T3_LINKED = '[T3 Code: the agent in T3 thread "r" on linked environment "e" sent this message, not the user.]\n\n'
T3_SCHEDULE = '[T3 Code: scheduled task "s" sent this prompt, not the user typing in this chat.]\n\n'
T3_TOOLS = "[T3 Code: this message came through T3 Code's tools, not from the user typing in this chat.]\n\n"


@pytest.mark.parametrize("line", [T3_AGENT, T3_LINKED])
def test_a_message_from_a_t3_code_agent_is_an_agents(line):
    assert prompt_origin(line + "Rebase first") == "agent"


@pytest.mark.parametrize("prompt", [
    T3_SCHEDULE + "Update the changelog",  # a person may have set the schedule up
    T3_TOOLS + "Update the changelog",  # a person's `t3 thread start` gets this line too
    "Why does T3 Code add this line?\n" + T3_AGENT + "Rebase first",
    T3_AGENT + "Rebase first\n\nUser message:\nNo, leave the branch alone",
    "[T3 Code: the agent is slow today] Fix the login page",
])
def test_t3_code_lines_that_do_not_prove_an_agent_wrote_it(prompt):
    assert prompt_origin(prompt) is None


@pytest.mark.parametrize("line", [T3_AGENT, T3_LINKED, T3_SCHEDULE, T3_TOOLS])
def test_a_t3_code_line_is_not_the_task(tmp_path, line):
    entry = _session(_make_repo(tmp_path / "factory"), line + "Fix the login page on Safari")
    assert entry["task_title"] == "Fix login page on Safari"
    assert "T3 Code" not in json.dumps(entry)


def test_a_t3_code_agents_message_is_not_the_person_stepping_in(tmp_path, session_receipts):
    entry = _session(_make_repo(tmp_path / "factory"), "Fix the login page", T3_AGENT + "No, use the old colour")
    evidence = steering_evidence(entry)
    assert [(e.get("origin"), e.get("intent")) for e in evidence["events"]] == [(None, None), ("agent", "correction")]
    assert evidence["autonomy"]["human_inputs_by_kind"]["follow_up"] == 0
