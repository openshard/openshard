"""A cloud thread's ask that no prompt hook carried still names its Receipt (adapters/opening_ask.py)."""

import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from openshard.adapters.claude_hooks import handle_claude_hook

SID = "0b6d3c8e-6f0e-4d53-9d0f-0a6e6f0f1a11"
STATUS = ('<wake reason="thread-computer-status" current-time="t">\n  <project id="c" type="project">\n'
          '    <thread ts="m"></thread>\n  </project>\n  <system-note>status=not_linked</system-note>\n</wake>')
RELAY = ('<relay from="coordinator" session="s" reason="message">\n  <note>\n      Fix the login page colours\n'
         '  </note>\n</relay>')
CITED = ('<relay from="coordinator" session="s">\n  <cited author="user" name="Sam">Update Sam&#39;s pricing table</cited>\n'
         '  <note>Go</note>\n</relay>')
HUMAN = ('<wake reason="mention" current-time="t">\n<project id="c" type="project"><thread ts="m">'
         '<message trigger="true" from="human" author="Sam" id="m">Check the billing totals</message>'
         '</thread></project></wake>')
TITLE = ('<wake reason="project-activity" current-time="t">\n  <project id="c" name="P" type="project">\n'
         '    <thread ts="m">\n      <message trigger="true" from="agent" trust="relay" role="initiator" id="m">'
         'Check task names on Sam&#39;s Receipts</message>\n    </thread>\n  </project>\n'
         '  <system-note>You are the session for this thread.</system-note>\n</wake>\n')
CONTEXT = "<session-context>\nBelow is context describing the project.\n</session-context>\n"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("OPENSHARD_HOME", str(home / "os"))
    root = tmp_path / "repo"
    root.mkdir()
    for args in (["init", "-q"], ["-c", "user.name=a", "-c", "user.email=a@b", "-c", "commit.gpgsign=false",
                                  "commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", *args], cwd=root, check=True)
    return root


def _transcript(repo, *messages, reply=True, before=0.0):
    path = repo.parent / "home" / ".claude" / "projects" / "-repo" / f"{SID}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    at = datetime.now(UTC) - timedelta(seconds=before)
    rows = [{"type": "user", "isMeta": meta, "message": {"role": "user", "content": text}} for text, meta in messages]
    if reply:
        rows.append({"type": "assistant", "message": {"role": "assistant", "content": []}})
        rows.append({"type": "user", "message": {"role": "user", "content": "Something typed much later"}})
    for i, row in enumerate(rows):
        row["timestamp"] = (at + timedelta(milliseconds=i)).isoformat().replace("+00:00", "Z")
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return str(path)


def _hook(repo, event, transcript="", **fields):
    home = str(repo.parent / "home")
    handle_claude_hook({"hook_event_name": event, "session_id": SID, "cwd": str(repo), "transcript_path": transcript,
                        **fields}, env={"CLAUDE_PROJECT_DIR": str(repo), "HOME": home, "OPENSHARD_HOME": home + "/os"})


def _turn(repo, prompt, transcript=""):
    _hook(repo, "UserPromptSubmit", transcript, prompt=prompt)
    _hook(repo, "PostToolUse", transcript, tool_name="Bash", tool_input={"command": "ls"},
          tool_response={"stdout": "x", "stderr": "", "interrupted": False})
    _hook(repo, "Stop", transcript)


def _rows(repo):
    return [json.loads(line) for line in (repo / ".openshard" / "runs.jsonl").read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("messages,task", [
    ([(CONTEXT + RELAY, True), (HUMAN, False), (STATUS, True)], "Check the billing totals"),
    ([(CONTEXT + CITED, True), (STATUS, True)], "Update Sam's pricing table"),
    ([(CONTEXT + RELAY, True), (STATUS, True)], "Fix the login page colours"),
    ([(CONTEXT + CITED, True), (TITLE, False), (STATUS, True)], "Check task names on Sam's Receipts"),
    ([(CONTEXT + RELAY, True), (HUMAN, False), (TITLE, False), (STATUS, True)], "Check the billing totals"),
])
def test_the_ask_in_the_transcript_names_the_receipt(repo, messages, task):
    path = _transcript(repo, *messages)
    _hook(repo, "SessionStart", path, source="startup")
    _turn(repo, STATUS, path)
    row = _rows(repo)[-1]
    assert row["task"] == task
    assert row["capture"]["task_source"] == "first_user_prompt_excerpt"
    assert row["capture"]["prompt_count"] == 1
    initial = [e for e in row["capture"]["steering"]["events"] if e["kind"] == "initial_prompt"]
    assert len(initial) == 1 and initial[0]["source"] == "transcript"
    assert initial[0]["turn_index"] == 1
    assert initial[0].get("origin") == ("agent" if task == "Fix the login page colours" else None)


@pytest.mark.parametrize("messages,options", [
    ([(CONTEXT, True), (STATUS, True)], {}),  # only the harness's own context
    ([(HUMAN, False), (STATUS, True)], {"reply": False}),  # not known to be complete
    ([(HUMAN, False), (STATUS, True)], {"before": 3600.0}),  # an hour before this Receipt: other work
])
def test_no_name_is_made_up(repo, messages, options):
    path = _transcript(repo, *messages, **options)
    _hook(repo, "SessionStart", path, source="startup")
    _turn(repo, STATUS, path)
    row = _rows(repo)[-1]
    assert row["capture"]["task_source"] == "not_captured"
    assert row["capture"]["prompt_count"] == 0


def test_without_a_transcript_the_first_real_prompt_names_the_task(repo):
    _hook(repo, "SessionStart", source="startup")
    for prompt in (STATUS, STATUS, HUMAN, "And add a secret-sounding follow-up"):
        _turn(repo, prompt)
    rows = _rows(repo)
    named = [r for r in rows if r["capture"]["task_source"] == "first_user_prompt_excerpt"]
    assert [r["task"] for r in named] == ["Check the billing totals"]
    assert "secret-sounding" not in json.dumps(rows)
    kinds = [e["kind"] for r in rows for e in r["capture"]["steering"]["events"]]
    assert kinds == ["initial_prompt", "follow_up"]
    assert rows[-1]["task_title"] == "Check billing totals · turn 4"


def test_a_prompt_with_no_words_of_its_own_leaves_the_name_to_the_next(repo):
    _hook(repo, "SessionStart", source="startup")
    empty = "<system-reminder>Today is Friday.</system-reminder>"
    for prompt in (empty, empty, HUMAN, "And add a follow-up"):
        _turn(repo, prompt)
    rows = _rows(repo)
    assert [r["capture"]["task_source"] for r in rows] == [
        "not_captured", "task_title_and_turn", "first_user_prompt_excerpt", "task_title_and_turn"]
    assert rows[2]["task"] == "Check the billing totals"
    assert rows[3]["task_title"].startswith("Check billing totals")
    kinds = [e["kind"] for r in rows for e in r["capture"]["steering"]["events"]]
    assert kinds == ["initial_prompt", "follow_up", "follow_up", "follow_up"]


def test_a_hooked_first_prompt_is_left_alone(repo):
    path = _transcript(repo, (HUMAN, False))
    _hook(repo, "SessionStart", path, source="startup")
    _turn(repo, "Rename the config file", path)
    _turn(repo, STATUS, path)
    assert _rows(repo)[0]["task"] == "Rename the config file"
    assert "billing" not in json.dumps(_rows(repo))


def test_a_prompt_sent_while_the_first_turn_is_working_keeps_one_receipt_per_turn(repo):
    # The ask found in the transcript and the queued prompt made two prompts at once, so the buffer passed for an
    # older session Receipt: it stayed open for the whole thread and was never sent.
    path = _transcript(repo, (CONTEXT + RELAY, True), (HUMAN, False), (STATUS, True))
    _hook(repo, "SessionStart", path, source="startup")
    _hook(repo, "UserPromptSubmit", path, prompt=STATUS)
    _hook(repo, "UserPromptSubmit", path, prompt="Also check the refunds")
    _hook(repo, "PostToolUse", path, tool_name="Bash", tool_input={"command": "ls"},
          tool_response={"stdout": "x", "stderr": "", "interrupted": False})
    _hook(repo, "Stop", path)
    _turn(repo, "Now fix the refunds page", path)
    rows = _rows(repo)
    assert [r["capture"].get("receipt_scope") for r in rows] == ["turn", "turn"]
    assert all(r["capture"].get("turn_sealed_at") for r in rows)
    assert rows[0]["task"] == "Check the billing totals"
    assert rows[0]["capture"]["prompt_count"] == 2
