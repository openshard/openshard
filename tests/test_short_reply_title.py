"""A short reply never names a Receipt; the next real request does (history/short_reply.py)."""

import json
import subprocess

import pytest

from openshard.adapters.claude_hooks import handle_hook, naming_excerpt
from openshard.history.short_reply import is_short_reply
from openshard.history.task_title import derive_task_title

CARD = 'Chose "Merge it" on the decision card asking "Merge PR 39 today?"'


@pytest.mark.parametrize("text", [
    "Yea", "yes", "Yes!", "Much better", "go ahead", "Go ahead then", "ok, thanks", "Looks good 👍", "Yes to both", "to both",
    "A) Yes B) Yes C) Yes", "please do it", "II - yea    JJ - yea", "L, P and Q - go ahead", "1. yes\n2. no", "that’s perfect", "continue", CARD,
    "Sam chose “Yes, build it” on your decision card",
])
def test_a_reply_asks_for_nothing(text):
    assert is_short_reply(text)
    assert naming_excerpt(text) is None


@pytest.mark.parametrize("text", [
    "Fix it", "Yes, fix the footer", "Go through the logs", "Good error messages for login", "Continue the migration", "Merge it",
    "Do both pages", "No tests ran, why?", "A", "3", "", "👍", "Right-align the price", "Better names", "Now what?", "Go tests",
    CARD + "\nAlso fix the footer",
])
def test_anything_else_is_kept(text):
    assert not is_short_reply(text)


def test_a_reply_before_a_request_does_not_take_the_name():
    assert derive_task_title("Much better. Now fix the footer spacing") == "Fix footer spacing"
    assert derive_task_title("Much better") == "Much better"  # nothing else to use: older records read as they did


def test_a_relayed_yes_is_named_by_the_note_that_explains_it():
    relay = ('<relay from="coordinator" session="s">\n<cited author="user" name="Sam">{}</cited>\n'
             '<note>Update the changelog for the release</note>\n</relay>')
    assert naming_excerpt(relay.format("Yes")) == "Update the changelog for the release"
    assert naming_excerpt(relay.format("Fix the login page")) == "Fix the login page"


def _run(tmp_path, monkeypatch, agent, *prompts):
    home = tmp_path / "home"
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(home))
    monkeypatch.setenv("OPENSHARD_HOME", str(home / "os"))
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (["init", "-q"], ["-c", "user.name=a", "-c", "user.email=a@b", "-c", "commit.gpgsign=false",
                                  "commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", *args], cwd=repo, check=True)

    def hook(event, **fields):
        handle_hook({"hook_event_name": event, "session_id": "0b6d3c8e-6f0e-4d53-9d0f-0a6e6f0f1a11", "cwd": str(repo), **fields},
                           env={"CLAUDE_PROJECT_DIR": str(repo), "HOME": str(home), "OPENSHARD_HOME": str(home / "os")}, agent=agent)

    hook("SessionStart", source="startup")
    for prompt in prompts:
        hook("UserPromptSubmit", prompt=prompt)
        hook("PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={"stdout": "x", "stderr": "", "interrupted": False})
        hook("Stop")
    return [json.loads(line) for line in (repo / ".openshard" / "runs.jsonl").read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("agent", ["claude_code", "codex"])
def test_the_next_real_request_names_the_task(tmp_path, monkeypatch, agent):
    rows = _run(tmp_path, monkeypatch, agent, "Yea", CARD, "Fix the footer spacing", "Much better")
    assert [r["capture"]["task_source"] for r in rows] == [
        "not_captured", "task_title_and_turn", "first_user_prompt_excerpt", "task_title_and_turn"]
    assert rows[1]["task_title"] == "Untitled task · turn 2"
    assert rows[2]["task_title"] == "Fix footer spacing"
    assert rows[3]["task_title"] == "Fix footer spacing · turn 4"
    assert "Merge it" not in json.dumps(rows) and "Much better" not in json.dumps(rows)
    kinds = [e["kind"] for r in rows for e in r["capture"]["steering"]["events"]]
    assert kinds == ["initial_prompt", "follow_up", "follow_up", "follow_up"]
