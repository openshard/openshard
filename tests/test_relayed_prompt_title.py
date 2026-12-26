"""A Claude project thread's Receipt is titled with the person's request, not the relay around it."""

import json

import pytest

from openshard.adapters.claude_hooks import handle_claude_hook, sanitize_task_excerpt
from openshard.adapters.claude_session_fidelity import prompt_source
from openshard.history.task_title import derive_task_title
from tests.capture_fixtures import _make_repo

PREAMBLE = "A message from this project's coordinator session, a Claude session.\n<coordinator-relay>\n"
RELAY = '<relay from="coordinator" session="session_01" current-time="2026-12-25T10:06:24Z" reason="spawn">\n'
FRAMING = "The messages below are picked by the coordinator session and not necessarily consecutive.\n"
CITED = '<cited id="cmsg_01" author="user" name="Sam" at="2026-12-25T10:05:00Z">\nFix the login page on Safari\n</cited>\n'
NOTE = "<note>\nUpdate the changelog for the release\n</note>\n"
END = "</relay>\n</coordinator-relay>"


def _title(prompt: str) -> str:
    return derive_task_title(sanitize_task_excerpt(prompt))


def test_the_persons_own_words_are_the_task():
    assert _title(PREAMBLE + RELAY + FRAMING + CITED + NOTE + END) == "Fix login page on Safari"


def test_a_relay_with_only_a_note_uses_the_note():
    assert _title(RELAY + "The note below was written by the coordinator session.\n" + NOTE + END) == (
        "Update changelog for the release"
    )


def test_another_claudes_cited_words_are_not_the_persons():
    cited = CITED.replace('author="user"', 'author="coordinator"').replace("Safari", "Firefox")
    assert "Firefox" not in _title(RELAY + cited + NOTE + END)


def test_a_persons_later_message_in_a_wake_is_the_task():
    wake = (
        '<wake reason="mention" current-time="2026-12-25T10:30:52Z">\n<thread ts="cmsg_01">\n'
        '<message from="agent" trust="relay">Fix missing data on Receipts</message>\n'
        '<message trigger="true" from="human" trust="principal" author="Sam">Add a retry to the upload</message>\n'
        "</thread>\n</wake>"
    )
    assert _title(wake) == "Add retry to the upload"


@pytest.mark.parametrize("ask,title", [
    (NOTE, "Update changelog for the release"), (CITED + NOTE, "Fix login page on Safari")])
def test_a_relay_inside_a_reminder_still_names_the_task(ask, title):
    assert _title("<system-reminder>\n" + PREAMBLE + RELAY + ask + END + "\n</system-reminder>") == title


def test_a_reminder_never_outranks_what_was_typed():
    reminder = "<system-reminder>\n" + RELAY + NOTE + END + "\n</system-reminder>"
    assert _title(reminder + "\nFix the login page") == "Fix login page"
    assert sanitize_task_excerpt("<system-reminder>Today is Friday.</system-reminder>") is None


def test_ordinary_text_is_unchanged():
    assert sanitize_task_excerpt("Explain how the relay from the server works") == (
        "Explain how the relay from the server works"
    )


STATUS = (
    '<wake reason="thread-computer-status" current-time="2026-12-25T10:50:01Z">\n<project id="chan_1" type="project">\n'
    '<message from="system" trust="relay">The computer for this thread is connected.</message>\n</project>\n</wake>'
)
REMINDER = "<system-reminder>\n[SYSTEM NOTIFICATION - NOT USER INPUT]\nOne unread notification.\n</system-reminder>"
PERSON = '<wake reason="mention">\n<message from="human" author="Sam">Add a retry to the upload</message>\n</wake>'


@pytest.mark.parametrize("prompt", [STATUS, REMINDER, STATUS + "\n" + REMINDER])
def test_a_status_event_is_not_a_prompt(prompt):
    assert prompt_source(prompt) == "agent_notification"


@pytest.mark.parametrize("prompt", [
    PERSON,
    RELAY + CITED + NOTE + END,
    "<wake reason=\"external-event\">\n" + RELAY + NOTE + END + "\n</wake>",
    STATUS + "\nFix the login page",
    "<system-reminder>Today is Friday.</system-reminder>",
    REMINDER + "\nFix the login page",
])
def test_a_request_is_still_a_prompt(prompt):
    assert prompt_source(prompt) is None


def _hook(repo, event, **fields):
    payload = {"hook_event_name": event, "session_id": "s-1", "cwd": str(repo), "transcript_path": "", **fields}
    handle_claude_hook(payload, env={"CLAUDE_PROJECT_DIR": str(repo)})


def test_a_thread_woken_by_a_status_event_is_titled_by_the_request_that_follows(tmp_path):
    repo = _make_repo(tmp_path / "factory")
    _hook(repo, "SessionStart", source="startup", model="claude-opus-5-6")
    _hook(repo, "UserPromptSubmit", prompt=STATUS)
    _hook(repo, "UserPromptSubmit", prompt=PERSON)
    _hook(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={})
    _hook(repo, "Stop")
    entries = [json.loads(line) for line in (repo / ".openshard" / "runs.jsonl").read_text().splitlines()]
    assert entries[-1]["task_title"] == "Add retry to the upload"
    assert entries[-1]["capture"]["prompt_count"] == 1
    # Claude Code named no transcript, so the Receipt says why it has no tokens or cost.
    assert entries[-1]["capture"]["tokens_not_recorded_reason"] == "transcript_unavailable"
    assert entries[-1]["capture"]["cost_not_recorded_reason"] == "transcript_unavailable"
    assert "estimated_cost" not in entries[-1]
