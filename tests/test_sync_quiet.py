"""The sync timer does not re-read a repository that is still as its last pass left it.

Only a repository with nothing sent, waiting or stopped is skipped, and only until
one of the files a pass reads changes. ``openshard sync now`` always looks.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from openshard.adapters.cursor_usage import ENV_ADMIN_API_KEY, ENV_API_KEY
from openshard.history import store
from openshard.sync import client, config, outbox
from openshard.sync.quiet import QuietRepos
from openshard.sync.transport import KIND_UNAVAILABLE, RecordingPlatformTransport, SendResult
from tests.test_cursor_usage import _cursor_session
from tests.test_sync_flush_reuse import _append_copy, _record_usage, env, repo  # noqa: F401
from tests.test_verification_sync import ENDPOINT, KEY, RUNS, _rerun


@pytest.fixture
def reads(monkeypatch) -> list:
    """How often the history was read. Files count as settled at once."""
    monkeypatch.setattr(store, "_SETTLED_SECONDS", 0.0)
    calls: list = []
    real = client.load_history
    monkeypatch.setattr(client, "load_history", lambda *a, **k: calls.append(a) or real(*a, **k))
    return calls


@pytest.fixture
def timer(repo, env, reads):  # noqa: F811
    """``timer()`` runs one pass and returns (its report, whether the history was read)."""
    quiet, sender = QuietRepos(), RecordingPlatformTransport()

    def tick(**kwargs):
        reads.clear()
        report = client.flush_if_changed(repo, quiet, **{"env": env, "transport": sender, **kwargs})
        return report, bool(reads)

    tick.sender = sender
    return tick


def _settle(timer) -> None:
    """Send what there is, then one pass that finds nothing to do."""
    assert timer()[0].created == 1
    report, read = timer()
    assert (report.sent, report.pending, report.stopped, read) == (0, 0, None, True)


def test_an_unchanged_repository_is_not_read_again(repo, env, timer):  # noqa: F811
    _cursor_session(repo, ended=True)
    _settle(timer)
    report, read = timer()
    assert not read
    assert report.to_dict() == client.flush(repo, env=env, transport=timer.sender).to_dict()


def test_every_kind_of_new_work_is_still_sent(repo, timer):  # noqa: F811
    entry = _cursor_session(repo, ended=True)
    _settle(timer)
    assert not timer()[1]

    _append_copy(repo, entry)
    assert timer()[0].created == 1
    timer()
    assert not timer()[1]

    _rerun(repo, entry)
    assert timer()[0].evidence_recorded == 1
    timer()
    assert not timer()[1]

    _record_usage(repo, entry)
    assert timer()[0].usage_recorded == 1
    timer()
    assert not timer()[1]

    outbox.outbox_path(repo).unlink()
    assert timer()[0].sent == 2


def test_a_file_written_a_moment_ago_is_looked_at_again(repo, timer, monkeypatch):  # noqa: F811
    _cursor_session(repo, ended=True)
    monkeypatch.setattr(store, "_SETTLED_SECONDS", 3600.0)
    _settle(timer)
    assert timer()[1] and timer()[1]


def test_an_open_session_is_not_skipped_and_is_sent_once_quiet(repo, timer):  # noqa: F811
    _cursor_session(repo, ended=False)
    now = datetime.now(UTC)
    report, _ = timer(now=now)
    assert (report.in_progress, report.sent) == (1, 0)
    assert timer(now=now)[1]
    later = now + timedelta(seconds=client.QUIESCENT_SECONDS + 60)
    assert timer(now=later)[0].created == 1


def test_a_failed_pass_is_not_remembered(repo, env, timer):  # noqa: F811
    _cursor_session(repo, ended=True)
    down = RecordingPlatformTransport([SendResult(KIND_UNAVAILABLE)])
    assert timer(transport=down)[0].stopped == "paused: unavailable"
    assert timer(now=datetime.now(UTC) + timedelta(days=1))[0].created == 1


def test_another_link_or_another_day_is_looked_at(repo, env, timer):  # noqa: F811
    _cursor_session(repo, ended=True)
    _settle(timer)
    assert not timer()[1]
    assert timer(now=datetime.now(UTC) + timedelta(days=1))[1]
    config.save_link(endpoint=ENDPOINT, organisation_id="11111111-2222-4333-8444-555555555555",
                     api_key=KEY, env=env)
    assert timer()[0].created == 1


@pytest.mark.parametrize("name", ["OPENSHARD_CODEX_USAGE", ENV_API_KEY, ENV_ADMIN_API_KEY])
def test_a_repository_that_may_poll_a_provider_is_never_skipped(repo, env, timer, monkeypatch, name):  # noqa: F811
    _cursor_session(repo, ended=True)
    _settle(timer)
    monkeypatch.setattr(client, "_poll_usage", lambda *a: None)
    polling = {**env, name: "1"}
    assert timer(env=polling)[1] and timer(env=polling)[1]


def test_the_timer_skips_and_sync_now_does_not(repo, env, reads):  # noqa: F811
    _cursor_session(repo, ended=True)
    sender = RecordingPlatformTransport()
    for _ in range(2):
        client.flush_repos([repo], env=env, transport=sender)
    reads.clear()
    client.flush_repos([repo], env=env, transport=sender)
    assert reads == []
    client.flush(repo, env=env, transport=sender)
    assert reads
    assert (repo / RUNS).is_file()
