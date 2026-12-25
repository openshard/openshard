"""A Claude project thread's Receipt is titled with the person's request, not the relay around it."""

from openshard.adapters.claude_hooks import sanitize_task_excerpt
from openshard.history.task_title import derive_task_title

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
        '<wake reason="mention" current-time="2026-12-25T10:30:52Z">\n<project id="chan_01" type="project">\n'
        '<thread ts="cmsg_01">\n<message trigger="true" from="{}" trust="principal" author="Sam">'
        "Add a retry to the upload</message>\n</thread>\n</project>\n</wake>"
    )
    assert _title(wake.format("human")) == "Add retry to the upload"
    assert _title(wake.format("agent")) != "Add retry to the upload"


def test_ordinary_text_is_unchanged():
    assert sanitize_task_excerpt("Explain how the relay from the server works") == (
        "Explain how the relay from the server works"
    )
