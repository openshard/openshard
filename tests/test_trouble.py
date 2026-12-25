"""Background work that fails carries on, and says so in `openshard doctor`."""

import json
import threading
import time

import pytest
from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.remote import collector
from openshard.sync import client
from openshard.util import trouble


def _boom(*_args, **_kwargs):
    raise OSError("/home/ann/secret-project: disk full")


def test_a_failure_is_counted_without_its_message(tmp_path):
    env = {"OPENSHARD_HOME": str(tmp_path)}
    for _ in range(3):
        try:
            _boom()
        except OSError as exc:
            trouble.note_trouble("upload", exc, env)
    (row,) = trouble.recent_trouble(env)
    assert (row["count"], row["error"]) == (3, "OSError")
    assert "secret" not in (tmp_path / trouble.FILENAME).read_text()
    assert trouble.trouble_lines([row], now=row["last"] + 7300) == [
        "sending Receipts to the dashboard failed 3 times, last 2 hours ago (OSError)"]
    assert trouble.recent_trouble(env, now=time.time() + 8 * 86400) == []


@pytest.mark.parametrize("content", ["not json", "[]", '{"a": 1}'])
def test_a_damaged_file_is_started_again(tmp_path, content):
    (tmp_path / trouble.FILENAME).write_text(content)
    trouble.note_trouble("check", ValueError("x"), {"OPENSHARD_HOME": str(tmp_path)})
    assert [r["kind"] for r in trouble.recent_trouble({"OPENSHARD_HOME": str(tmp_path)})] == ["check"]


def test_the_line_named_is_our_own_code(tmp_path):
    env = {"OPENSHARD_HOME": str(tmp_path)}
    with trouble.carry_on("check", env):
        client.flush_repos(None, env=env)
    (row,) = trouble.recent_trouble(env)
    assert row["error"] == "TypeError" and row["at"].startswith("client.py:")


def test_nowhere_to_write_is_not_another_failure(tmp_path):
    (tmp_path / "file").write_text("x")
    trouble.note_trouble("check", ValueError("x"), {"OPENSHARD_HOME": str(tmp_path / "file")})


def test_many_failing_at_once_leave_a_whole_file(tmp_path):
    env = {"OPENSHARD_HOME": str(tmp_path)}
    threads = [threading.Thread(target=trouble.note_trouble, args=("capture", ValueError("x"), env)) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert trouble.recent_trouble(env)
    assert [p.name for p in tmp_path.iterdir()] == [trouble.FILENAME]


def test_one_bad_moment_does_not_stop_a_cloud_session_being_sent(monkeypatch, tmp_path):
    """An error outside ``flush`` used to end the sending thread for good, with nothing recorded."""
    stop, sent, reads = threading.Event(), [], []
    env = {"OPENSHARD_HOME": str(tmp_path)}

    # A service an earlier test stopped can still have its sending thread for a few
    # seconds. That thread meets these fakes too, with its own env: it must not count.
    def attachment(for_env):
        if for_env is not env:
            return None
        reads.append(1)
        return _boom() if len(reads) == 1 else object()

    def flush(for_env, **_kwargs):
        if for_env is env:
            sent.append(1)
            stop.set()
        return collector.RemoteFlushReport()

    monkeypatch.setattr(collector, "FLUSH_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(collector, "resolve_attachment", attachment)
    monkeypatch.setattr(collector, "flush", flush)
    thread = threading.Thread(target=collector.flush_periodically, args=(stop,), kwargs={"env": env})
    thread.start()
    thread.join(10)
    assert sent and not thread.is_alive()
    assert [r["kind"] for r in trouble.recent_trouble(env)] == ["cloud_capture"]


def test_one_repository_failing_does_not_stop_the_next(monkeypatch, tmp_path):
    env = {"OPENSHARD_HOME": str(tmp_path / "home")}
    roots = [tmp_path / "a", tmp_path / "b"]
    for root in roots:
        (root / client.HISTORY_RELPATH).parent.mkdir(parents=True)
        (root / client.HISTORY_RELPATH).write_text("")
    done = []
    monkeypatch.setattr(client, "flush", lambda root, **_: _boom() if root.name == "a" else done.append(root.name))
    client.flush_repos(roots, env=env)
    assert done == ["b"]
    assert trouble.recent_trouble(env)[0]["kind"] == "upload"


def test_doctor_shows_it_and_is_silent_when_nothing_failed(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    quiet = CliRunner().invoke(cli, ["doctor"])
    assert quiet.exit_code == 0 and "Failed in the background" not in quiet.output
    trouble.note_trouble("cloud_capture", OSError("x"))
    shown = CliRunner().invoke(cli, ["doctor"]).output
    assert "sending a cloud session failed once, last just now (OSError)" in shown
    as_json = json.loads(CliRunner().invoke(cli, ["doctor", "--json"]).output)
    assert as_json["trouble"][0]["count"] == 1
