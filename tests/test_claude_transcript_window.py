"""A new turn's transcript readers skip the session's earlier turns, and nothing that could matter to this one.

The oracle everywhere is the full read: the same readers with skipping switched
off (a file no larger than ``_STEP_BYTES`` is always read from the start).
"""

from __future__ import annotations

import copy
import json
import os
import random
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from openshard.adapters import claude_hook_coverage as coverage
from openshard.adapters import claude_transcript_usage as usage
from openshard.adapters import claude_transcript_window as window
from openshard.adapters import steering
from openshard.adapters.claude_hooks import _transcript_usage, handle_claude_hook

SID = "7f1e2d3c-4b5a-4697-8877-665544332211"
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
FULL = 1 << 40


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _line(record: dict) -> bytes:
    return json.dumps(record, separators=(",", ":")).encode() + b"\n"


def _assistant(n: int, at: datetime | None, *, tool: bool = False, mid: str | None = None, out: int = 7) -> bytes:
    content: list = [{"type": "text", "text": f"step {n}"}]
    if tool:
        content.append({"type": "tool_use", "id": f"toolu_{n}", "name": "Bash", "input": {"command": "ls"}})
    record = {"type": "assistant", "sessionId": SID, "uuid": f"a{n}", "message": {
        "id": mid or f"msg_{n}", "role": "assistant", "model": "claude-opus-5-5", "content": content,
        "usage": {"input_tokens": 1 + n % 5, "output_tokens": out, "cache_read_input_tokens": n,
                  "cache_creation_input_tokens": 0}}}
    return _line({**record, **({"timestamp": _stamp(at)} if at is not None else {})})


def _result(n: int, at: datetime, text: str = "ok", error: bool = False) -> bytes:
    return _line({"type": "user", "sessionId": SID, "uuid": f"r{n}", "timestamp": _stamp(at), "message": {
        "role": "user", "content": [{"type": "tool_result", "tool_use_id": f"toolu_{n}", "is_error": error,
                                     "content": text}]}})


def _queue(operation: str, at: datetime) -> bytes:
    return _line({"type": "queue-operation", "operation": operation, "timestamp": _stamp(at), "sessionId": SID,
                  "content": "also check the logs"})


def _old(count: int, end: datetime) -> bytes:
    return b"".join(_assistant(i, end - timedelta(seconds=30 * (count - i)), tool=True)
                    + _result(i, end - timedelta(seconds=30 * (count - i) - 1), "x" * 400) for i in range(count))


@pytest.fixture(autouse=True)
def _fresh(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setattr(window, "_STEP_BYTES", 2_000)
    window._seen.clear()
    yield
    window._seen.clear()


@pytest.fixture
def transcript(tmp_path: Path) -> Path:
    path = tmp_path / "claude-config" / "projects" / "p" / f"{SID}.jsonl"
    path.parent.mkdir(parents=True)
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
                       cwd=root, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return root


def _hook(repo: Path, transcript: Path, event: str, **fields) -> None:
    handle_claude_hook({"session_id": SID, "transcript_path": str(transcript), "cwd": str(repo),
                        "permission_mode": "default", "hook_event_name": event, **fields},
                       env={"CLAUDE_PROJECT_DIR": str(repo)})


def _receipts(repo: Path) -> list[dict]:
    text = (repo / ".openshard" / "runs.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


# -- the cost: a turn reads its own part of the transcript -------------------------------------------------


def test_a_later_turn_does_not_read_the_earlier_ones_again(repo, transcript, monkeypatch):
    transcript.write_bytes(_old(600, datetime.now(UTC) - timedelta(minutes=5)))
    size = transcript.stat().st_size
    read = [0]
    real_open = Path.open

    def counting_open(self, *args, **kwargs):
        fh = real_open(self, *args, **kwargs)
        if self.name != transcript.name or (args and args[0] != "rb"):
            return fh

        class Counted:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                fh.close()

            def __getattr__(self, name):
                return getattr(fh, name)

            def read(self, *a):
                data = fh.read(*a)
                read[0] += len(data)
                return data

            def readline(self, *a):
                data = fh.readline(*a)
                read[0] += len(data)
                return data

        return Counted()

    _hook(repo, transcript, "SessionStart", source="startup")
    _hook(repo, transcript, "UserPromptSubmit", prompt="one")
    _hook(repo, transcript, "Stop", stop_hook_active=False)
    monkeypatch.setattr(Path, "open", counting_open)
    for prompt in ("two", "three", "four"):
        _hook(repo, transcript, "UserPromptSubmit", prompt=prompt)
        _hook(repo, transcript, "Stop", stop_hook_active=False)
    assert len(_receipts(repo)) == 4
    assert read[0] < size / 4  # three turns together; a full read is three times the file for each


# -- where a reader may start --------------------------------------------------------------------------------


def _checked(path: Path, since: datetime) -> int:
    """``start_offset``, having proved from the file itself that no skipped line could matter."""
    offset = window.start_offset(path, since)
    data = path.read_bytes()
    assert offset == 0 or data[offset - 1:offset] == b"\n"
    for raw in data[:offset].splitlines():
        try:
            record = json.loads(raw)
        except ValueError:
            continue
        at = usage._parse_utc(record.get("timestamp")) if isinstance(record, dict) else None
        assert at is None or at < since - timedelta(seconds=steering._QUEUE_MATCH_SECONDS + 1)
    return offset


def test_the_margin_covers_every_reader():
    assert window.WINDOW_MARGIN_SECONDS > 1.0 + steering._QUEUE_MATCH_SECONDS + 1.0


def test_no_window_or_no_file_is_a_full_read(transcript):
    assert window.start_offset(transcript, T0) == 0
    transcript.write_bytes(_old(50, T0 - timedelta(hours=1)))
    assert window.start_offset(transcript, None) == 0
    assert _checked(transcript, T0) == transcript.stat().st_size


@pytest.mark.parametrize("line", [
    b'{"type":"assistant","timestamp" : "%s"}\n' % _stamp(T0).encode(),
    b'{"type":"assistant","time\\u0073tamp":"%s"}\n' % _stamp(T0).encode(),
    b'{"type":"assistant","timestamp":"\\u0032026-12-01T12:00:00.000Z"}\n',
    b'{"type":"assistant","timestamp":"2026-12-01T14:00:00+02:00"}\n',
    b'{"type":"assistant","timestamp":"2026-12-01T12:00:00Z","timestamp":"2026-12-01T12:00:00Z"}\n',
    b'{"timestamp":"2026-01-01T12:00:00.000Z","type":"assistant","timestamp":"2026-12-01T12:00:00.000Z"}\n',
    b'{"timestamp": "cut off\n{"type":"assistant","timestamp":"2026-12-01T12:00:00.000Z"}\n',
    b'{"timestamp":\n{"type":"assistant","timestamp":"2026-12-01T12:00:00.000Z"}\n',
    b'garbage\r{"type":"assistant","timestamp":"2026-12-01T12:00:00.000Z"}\r\n',
])
def test_a_current_line_buried_in_old_ones_is_never_skipped(transcript, line):
    before = _old(40, T0 - timedelta(hours=2))
    transcript.write_bytes(before + line + _old(40, T0 - timedelta(hours=1)))
    assert 0 < _checked(transcript, T0) <= len(before)


def test_lines_no_reader_accepts_do_not_hold_the_window_back(transcript):
    odd = b'{"type":"assistant"}\n\n{"timestamp":17}\n{"timestamp":"soon"}\n{"timestamp":"2026-12-02T00:00:00"}\nnot json\n'
    transcript.write_bytes(_old(40, T0 - timedelta(hours=2)) + odd + _old(40, T0 - timedelta(hours=1)))
    assert _checked(transcript, T0) == transcript.stat().st_size


def test_an_impossible_date_is_not_taken_as_old(transcript):
    before = _old(40, T0 - timedelta(hours=2))
    transcript.write_bytes(before + b'{"timestamp":"2027-02-31T00:00:00.000Z"}\n' + _old(9, T0 - timedelta(hours=1)))
    assert _checked(transcript, T0) <= len(before)


def test_a_line_still_being_written_is_left_for_later(transcript):
    old = _old(40, T0 - timedelta(hours=1))
    whole = _assistant(77, T0 + timedelta(seconds=5))
    transcript.write_bytes(old + whole[:60])
    assert _checked(transcript, T0) == len(old)
    transcript.write_bytes(old + whole)
    assert _checked(transcript, T0) == len(old)


def test_a_replaced_truncated_or_rewritten_transcript_is_read_again(transcript, tmp_path):
    old = _old(60, T0 - timedelta(hours=1))
    current = _assistant(500, T0 + timedelta(seconds=1))

    def known() -> None:
        window._seen.clear()
        transcript.write_bytes(old)
        assert window.start_offset(transcript, T0) == len(old)

    known()  # truncated, then grown past the remembered end by the new turn
    transcript.write_bytes(old[: old.index(b"\n") + 1] + current + old)
    assert _checked(transcript, T0) <= old.index(b"\n") + 1
    known()  # one early line removed: everything after it moved
    cut = old.index(b"\n", 3_000) + 1
    transcript.write_bytes(old[:3_000][: old.rindex(b"\n", 0, 3_000) + 1] + old[cut:] + current * 9)
    assert _checked(transcript, T0) <= len(old)
    known()  # another file under the same name, sharing the first bytes
    other = tmp_path / "other.jsonl"
    other.write_bytes(old[:1_000][: old.rindex(b"\n", 0, 1_000) + 1] + current * 200)
    os.replace(other, transcript)
    assert _checked(transcript, T0) <= 1_000
    known()
    transcript.unlink()
    assert window.start_offset(transcript, T0) == 0


def test_remembered_transcripts_are_bounded(transcript, monkeypatch):
    monkeypatch.setattr(window, "_MAX_TRACKED", 3)
    for i in range(8):
        path = transcript.with_name(f"{i}.jsonl")
        path.write_bytes(_old(10, T0 - timedelta(hours=1)))
        assert window.start_offset(path, T0) > 0
    assert len(window._seen) == 3


def test_concurrent_folds_share_the_memory_safely(transcript, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(window, "_MAX_TRACKED", 2)  # evicted under each other's feet
    old = _old(40, T0 - timedelta(hours=1))
    paths = [transcript.with_name(f"{i}.jsonl") for i in range(4)]
    for path in paths:
        path.write_bytes(old + _assistant(900, T0 + timedelta(seconds=1)))
    with ThreadPoolExecutor(8) as pool:
        offsets = list(pool.map(lambda i: window.start_offset(paths[i % 4], T0), range(400)))
    assert set(offsets) <= {0, len(old)} | {offset for offset, _ in window._scan(paths[0]).marks if offset <= len(old)}
    assert len(window._seen) <= 2


# -- skipping changes nothing the readers return --------------------------------------------------------------


def _buf(transcript: Path, start: datetime) -> dict:
    at = start.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"agent": "claude_code", "session_id": SID, "transcript_path": str(transcript), "started_at": at,
            "start_source": "turn", "events": [], "steering": {"inherited_end": at}}


def _read_all(buf: dict) -> dict:
    found = {"usage": copy.deepcopy(_transcript_usage(buf)), "coverage": copy.deepcopy(coverage.refresh(buf))}
    steering.scan_logs(buf)
    found["steering"] = copy.deepcopy(buf["steering"])
    found["state"] = copy.deepcopy(buf.get("transcript_state"))
    return found


def _random_lines(rng: random.Random, start: int, count: int) -> list[bytes]:
    out = []
    for n in range(start, start + count):
        at = T0 + timedelta(seconds=n * 5 + rng.choice((0, 0, 0, 0.4, -3, -40, 25)))  # some out of order or late
        kind = rng.random()
        if kind < 0.45:
            out += [_assistant(n, at, tool=True), _result(n, at, "z" * rng.randrange(600), rng.random() < 0.1)]
        elif kind < 0.6:  # a streamed message re-reported, sometimes one from long ago
            mid = f"msg_{rng.randrange(max(0, n - 30), n + 1)}"
            out += [_assistant(n, at, mid=mid, out=o) for o in (3, 9)]
        elif kind < 0.7:
            out.append(_assistant(n, None))
        elif kind < 0.8:
            out.append(_queue(rng.choice(("enqueue", "dequeue")), at))
        elif kind < 0.86:
            out.append(_result(n, at, steering._CLAUDE_REJECTION + "."))
        elif kind < 0.92:
            out.append(_line({"type": "user", "timestamp": _stamp(at), "message": {
                "role": "user", "content": steering._CLAUDE_INTERRUPT}}))
        else:
            out.append(rng.choice((b"\n", b"{broken\n", b'{"type":"assistant","usage":\n', b'{"timestamp":"nope"}\n',
                                   b'{"type":"summary","summary":"compacted","leafUuid":"u"}\n', b"\xff\xfe\n")))
    return out


@pytest.mark.parametrize("seed", range(25))
def test_every_turn_reads_the_same_as_a_full_read(transcript, monkeypatch, seed):
    rng = random.Random(seed)
    transcript.touch()
    subagents = transcript.with_suffix("") / "subagents"
    subagents.mkdir(parents=True)
    position, skipped = 0, 0
    for turn in range(8):
        started = T0 + timedelta(seconds=position * 5)
        skip, full = _buf(transcript, started), _buf(transcript, started)
        change = rng.random()
        if change < 0.1:  # truncated between turns
            transcript.write_bytes(transcript.read_bytes()[: transcript.stat().st_size // 2])
        elif change < 0.2:  # an early line removed
            transcript.write_bytes(b"".join(transcript.read_bytes().splitlines(keepends=True)[3:]))
        elif change < 0.3:  # the service restarted
            window._seen.clear()
        for _fold in range(3):
            count = rng.randrange(1, 14)
            lines = _random_lines(rng, position, count)
            position += count
            cut = rng.randrange(1, 40) if rng.random() < 0.3 else 0
            data = b"".join(lines)
            with transcript.open("ab") as fh:
                fh.write(data[:-cut] if cut else data)
            with (subagents / f"agent-{turn % 3}.jsonl").open("ab") as fh:
                fh.write(b"".join(_random_lines(rng, position, 6)))
            monkeypatch.setattr(window, "_STEP_BYTES", FULL)
            expected = _read_all(full)
            monkeypatch.setattr(window, "_STEP_BYTES", 2_000)
            skipped += window.start_offset(transcript, started) > 0
            assert _read_all(skip) == expected
            if cut:
                with transcript.open("ab") as fh:
                    fh.write(data[-cut:])
    assert skipped > 8
