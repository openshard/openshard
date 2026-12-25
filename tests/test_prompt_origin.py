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
