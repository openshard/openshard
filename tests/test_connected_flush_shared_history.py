"""The sessions of one connected flush share one parse of a history, and deliver exactly what separate parses would."""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from openshard.adapters.claude_hooks import handle_claude_hook
from openshard.connected import config as cconfig
from openshard.history import jsonl_store, store
from openshard.history.receipt_identity import new_receipt_id
from openshard.history.shard_hash import compute_shard_hash
from openshard.history.store import PassRecords, amend_latest_record, load_history
from openshard.remote import collector, spool
from openshard.remote import config as rconfig
from openshard.sync import client as sync_client
from openshard.sync import config as sconfig
from openshard.sync.transport import (
    KIND_CONFLICT,
    KIND_CREATED,
    KIND_DUPLICATE,
    KIND_REJECTED,
    KIND_UNAUTHORIZED,
    KIND_UNAVAILABLE,
    SendResult,
)
from tests.capture_fixtures import _make_repo
from tests.test_connected_capture import _connected_env
from tests.test_verification_sync import _rerun

RUNS = Path(".openshard") / "runs.jsonl"
SESSIONS = 4


def _sid(n: int) -> str:
    return f"{n:08d}-3434-4565-8787-909090909090"


def _session(repo: Path, n: int, *, end: bool) -> None:
    def hook(event: str, **extra) -> None:
        handle_claude_hook({"session_id": _sid(n), "cwd": str(repo), "hook_event_name": event, **extra},
                           env={"CLAUDE_PROJECT_DIR": str(repo)})

    hook("SessionStart", source="startup")
    hook("UserPromptSubmit", prompt=f"task {n}")
    hook("PostToolUse", tool_name="Bash", tool_input={"command": "python -m pytest -q"})
    hook("Stop")
    if end:
        hook("SessionEnd", reason="clear")


@pytest.fixture(scope="module")
def built() -> dict[str, Path]:
    return {}


@pytest.fixture
def world(built, tmp_path_factory, monkeypatch) -> Path:
    """``live`` and an identical ``saved``: a repository with one session still open, the rest ended, one verified later.

    Built by the first test that asks: a module-scoped build would run outside ``conftest``'s isolation.
    """
    if "top" not in built:
        top = tmp_path_factory.mktemp("world")
        _use(top, monkeypatch)
        root = _make_repo(top / "live" / "repo")
        for n in range(SESSIONS):
            _session(root, n, end=n != 1)
        _rerun(root, load_history(root / RUNS)[0])
        with (root / RUNS).open("a", encoding="utf-8") as handle:
            handle.write("\n{not json\n[1, 2]\n")
        shutil.copytree(top / "live", top / "saved")
        built["top"] = top
    _use(built["top"], monkeypatch)
    return built["top"]


def _use(top: Path, monkeypatch) -> None:
    for name in (rconfig.URL_ENV, rconfig.TOKEN_ENV, rconfig.DISABLE_ENV, cconfig.CREDENTIAL_MODE_ENV,
                 cconfig.DISABLE_ENV, sconfig.ENDPOINT_ENV, sconfig.ORG_ENV, sconfig.API_KEY_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENSHARD_HOME", str(top / "live" / "home"))
    monkeypatch.setenv("OPENSHARD_REMOTE_NO_SPAWN", "1")
    _connected_env(monkeypatch)


def _restore(top: Path) -> Path:
    """The world as it was built, at the same paths. A flush writes nowhere else."""
    for part in ("repo/.openshard", "home"):
        shutil.rmtree(top / "live" / part)
        shutil.copytree(top / "saved" / part, top / "live" / part)
    collector._looked.clear()
    return top / "live" / "repo"


@pytest.fixture
def repo(world: Path) -> Path:
    return _restore(world)


@pytest.fixture
def clock(monkeypatch):
    """Lets a test say how long ago the files were changed: a change time cannot be set, so the clock moves."""
    ahead = [60]
    now = time.time_ns
    monkeypatch.setattr(store, "time", SimpleNamespace(time_ns=lambda: now() + ahead[0] * 10**9))
    return ahead


class Platform:
    """Answers every send from *script* (the last answer repeats) and runs *during* once, inside the nth send."""

    def __init__(self, script=(), during=None, at: int = 1) -> None:
        self.script, self.during, self.at, self.log = list(script), during, at, []

    def _answer(self, kind: str, *body) -> SendResult:
        self.log.append((kind, *json.loads(json.dumps(body))))
        if len(self.log) == self.at and self.during:
            self.during()
        if not self.script:
            return SendResult(KIND_CREATED if kind != "events" else KIND_DUPLICATE, 201)
        answer = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def send_events(self, batch: dict) -> SendResult:
        return self._answer("events", {k: v for k, v in batch.items()})

    def send(self, envelope: dict) -> SendResult:
        # Signing stamps the time of day, so only whether a seal went along is compared.
        return self._answer("receipt", envelope["receipt"], "seal" in envelope)

    def send_evidence(self, receipt_id: str, envelope: dict) -> SendResult:
        return self._answer("evidence", receipt_id, envelope)

    def send_usage(self, receipt_id: str, envelope: dict) -> SendResult:
        return self._answer("usage", receipt_id, envelope)


_TIMES = {"last_attempt_at", "last_contact_at", "synced_at", "updated_at", "attempted_at", "recorded_at",
          "backoff_until", "evidence_at", "at"}


def _timeless(value):
    if isinstance(value, dict):
        return {k: _timeless(v) for k, v in value.items() if k not in _TIMES}
    return [_timeless(v) for v in value] if isinstance(value, list) else value


def _final(repo: Path) -> dict:
    """Every spool state (times of day left out), what is still queued, the outbox and the history, as a pass left them."""
    return {
        "states": [_timeless(spool.read_state(e)) for e in spool.connected_envs()],
        "queued": [spool.pending_count(e) for e in spool.connected_envs()],
        "outbox": _timeless(sync_client._outbox.load_outbox(repo)),
        "history": (repo / RUNS).read_bytes() if (repo / RUNS).exists() else None,
    }


def _append(repo: Path) -> None:
    """Another process adds a finished Receipt."""
    lines = [json.loads(line) for line in (repo / RUNS).read_text("utf-8").splitlines() if line.startswith("{\"")]
    record = {**lines[0], "receipt_id": "rcpt_" + "e" * 32}
    record["content_hash"] = compute_shard_hash(record)
    with (repo / RUNS).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


def _amend(repo: Path) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(store, "_utc_now_iso", lambda: "2026-12-25T00:00:00+00:00")
        amend_latest_record(repo / RUNS, "note", lambda rec: rec.__setitem__("note", "reviewed"))


def _same_size_rewrite(repo: Path) -> None:
    """The nastiest rewrite: same path, inode, size and mtime, different content. Only the change time tells."""
    path = repo / RUNS
    stat, data = path.stat(), path.read_bytes()
    with path.open("r+b") as handle:
        handle.write(data.replace(b"claude_code", b"CLAUDE_CODE"))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))


def _replace_file(repo: Path) -> None:
    path = repo / RUNS
    lines = path.read_bytes().splitlines(keepends=True)
    path.with_name("new").write_bytes(b"".join(reversed(lines)))
    os.replace(path.with_name("new"), path)


CHANGES = {
    "nothing": lambda repo: None,
    "append": _append,
    "amend": _amend,
    "same-size rewrite": _same_size_rewrite,
    "replaced": _replace_file,
    "truncated": lambda repo: (repo / RUNS).write_bytes((repo / RUNS).read_bytes()[:-200]),
    "deleted": lambda repo: (repo / RUNS).unlink(),
    "not text": lambda repo: (repo / RUNS).write_bytes(b"\xff\xfe\n" + (repo / RUNS).read_bytes()),
}
ANSWERS = {
    "accepted": (),
    "dropped": (SendResult(KIND_DUPLICATE, 200), SendResult(KIND_CREATED, 201), SendResult(KIND_UNAVAILABLE, None)),
    "one timeout": (SendResult(KIND_DUPLICATE, 200), SendResult(KIND_UNAVAILABLE, None), SendResult(KIND_CREATED, 201)),
    "refused": (SendResult(KIND_DUPLICATE, 200), SendResult(KIND_REJECTED, 400), SendResult(KIND_CONFLICT, 409),
                SendResult(KIND_CREATED, 201)),
    "raises": (SendResult(KIND_DUPLICATE, 200), SendResult(KIND_CREATED, 201), OSError("reset"),
               SendResult(KIND_CREATED, 201)),
    "revoked": (SendResult(KIND_DUPLICATE, 200), SendResult(KIND_CREATED, 201), SendResult(KIND_UNAUTHORIZED, 401)),
}


def _outcome(repo: Path, answers, change, at: int) -> tuple:
    """Two passes; the change lands inside send *at* of the first."""
    platform = Platform(ANSWERS[answers], during=lambda: CHANGES[change](repo), at=at)
    now = time.time()
    reports = [collector.flush(client=platform, now=now, heartbeat=True).to_dict() for _ in range(2)]
    return platform.log, reports, _final(repo)


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("answers", ANSWERS)
def test_a_shared_pass_delivers_what_separate_parses_do(world, repo, monkeypatch, clock, answers, change):
    deliver = collector._deliver
    outcomes = []
    # Windows has no change time, so there a rewrite that also puts the old mtime back shows only while it is fresh.
    first = 0 if change == "same-size rewrite" and sys.platform == "win32" else 60
    for seconds_old, forget in ((first, False), (0, False), (60, True)):
        clock[0] = seconds_old  # settled: the read is skipped too; just written: only the parsing is
        if forget:  # every session parses for itself
            monkeypatch.setattr(collector, "_deliver", lambda *args: deliver(*args[:4]))
        outcomes.append(_outcome(_restore(world), answers, change, at=5))
    settled, fresh, alone = outcomes
    assert settled == alone
    assert fresh == alone
    assert any(kind == "receipt" for kind, *_ in alone[0])


def _count(monkeypatch, name: str) -> list:
    """Every argument *store.<name>* gets from a flush's own loads of the history."""
    seen: list = []
    real, load = getattr(store, name), sync_client.load_history

    def counting(arg):
        seen.append(arg)
        return real(arg)

    def recording(*args, **kwargs):
        monkeypatch.setattr(store, name, counting)
        try:
            return load(*args, **kwargs)
        finally:
            monkeypatch.setattr(store, name, real)

    monkeypatch.setattr(sync_client, "load_history", recording)
    return seen


def test_each_line_is_parsed_once_however_many_sessions_there_are(repo, monkeypatch):
    parsed = _count(monkeypatch, "_parse_record")
    collector.flush(client=Platform(), heartbeat=True)
    lines = (repo / RUNS).read_text("utf-8").splitlines()
    records = [line for line in parsed if line.startswith('{"')]
    assert sorted(records) == sorted(line for line in lines if line.startswith('{"'))


def test_a_settled_history_is_read_once(repo, monkeypatch, clock):
    read = _count(monkeypatch, "_read_settled")
    collector.flush(client=Platform(), heartbeat=True)
    assert len(read) == 1


def test_the_next_pass_starts_from_nothing(repo, monkeypatch, clock):
    read = _count(monkeypatch, "_read_settled")
    for _ in range(2):
        collector.flush(client=Platform(), deliver=True)
    assert len(read) == 2


def test_no_user_of_a_shared_record_changes_it(repo, monkeypatch, clock):
    handed: list[tuple[list[dict], str]] = []
    load = sync_client.load_history

    def recording(*args, **kwargs):
        entries = load(*args, **kwargs)
        handed.append((entries, json.dumps(entries)))
        return entries

    monkeypatch.setattr(sync_client, "load_history", recording)
    collector.flush(client=Platform(), heartbeat=True)
    assert len(handed) > SESSIONS
    assert all(json.dumps(entries) == before for entries, before in handed)
    assert len({id(entries) for entries, _ in handed}) == len(handed)  # a list of its own each time


class TestPassRecords:
    def _file(self, tmp_path: Path, *names: str) -> Path:
        path = tmp_path / "runs.jsonl"
        path.write_text("".join(json.dumps({"receipt_id": new_receipt_id(), "task": n}) + "\n" for n in names))
        return path

    def test_a_file_written_a_moment_ago_is_read_every_time(self, tmp_path, monkeypatch):
        path, held = self._file(tmp_path, "a"), PassRecords()
        load_history(path, reuse=held)
        before = path.stat()
        path.write_text(path.read_text().replace('"a"', '"b"'))
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert load_history(path, reuse=held)[0]["task"] == "b"

    def test_an_interrupted_write_is_still_redone(self, tmp_path, clock):
        path, held = self._file(tmp_path, "a", "b"), PassRecords()
        load_history(path, reuse=held)
        data = path.read_bytes()
        line = data.splitlines(keepends=True)[1]
        changed = line.replace(b'"b"', b'"c"')

        class Crash(Exception):
            pass

        def crash(*_a, **_k):
            raise Crash

        real_open = Path.open
        with pytest.raises(Crash), pytest.MonkeyPatch.context() as patch:
            patch.setattr(Path, "open", lambda self, *a, **k: crash() if self == path else real_open(self, *a, **k))
            jsonl_store._overwrite_line(path, len(data) - len(line), changed)
        assert path.read_bytes() == data and jsonl_store._redo_path(path).exists()
        assert [r["task"] for r in load_history(path, reuse=held)] == ["a", "c"]

    def test_a_failed_read_is_not_remembered(self, tmp_path, clock):
        path, held = self._file(tmp_path, "a"), PassRecords()
        path.write_bytes(b"\xff\n")
        for _ in range(2):
            with pytest.raises(UnicodeDecodeError):
                load_history(path, reuse=held)

    def test_it_holds_one_history_at_a_time(self, tmp_path, clock):
        (tmp_path / "x").mkdir()
        first, second, held = self._file(tmp_path, "a", "b"), self._file(tmp_path / "x", "c"), PassRecords()
        for path, tasks in ((first, ["a", "b"]), (second, ["c"]), (first, ["a", "b"])):
            assert [r["task"] for r in load_history(path, reuse=held)] == tasks
            assert len(held) == len(tasks)

