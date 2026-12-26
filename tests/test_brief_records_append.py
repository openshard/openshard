"""A long-lived reader only compares the lines a grown history still starts with, and answers the same."""

from __future__ import annotations

import json
import random
from pathlib import Path
from unittest.mock import patch

import pytest

from openshard.history import brief_records
from openshard.history.brief_records import BriefRecords, whole_record
from openshard.history.store import load_history

ENDS = [b"\n"] * 12 + [b"\r\n", b"\r", b"\x0b", "\u2028".encode(), b"\n\n", b""]


def _line(rng: random.Random) -> bytes:
    kind = rng.randrange(12)
    if kind == 0:
        return rng.choice([b"", b"  ", b"junk", b"[1]", b"{}", b'{"task": "cut', b"\xef\xbb\xbf{}"])
    record = {"shard_id": f"s{rng.randrange(6)}", "task": "caf\u00e9 \u2028 " + "x" * rng.randrange(4), "run_id": rng.randrange(3)}
    return (rng.choice([b"", b"", b" "]) + json.dumps(record, ensure_ascii=kind > 2).encode())


def _changed(rng: random.Random, parts: list[bytes]) -> list[bytes]:
    parts, at = list(parts), rng.randrange(len(parts) + 1)
    change = rng.randrange(8)
    if change < 4:
        parts.append(_line(rng) + rng.choice(ENDS))
    elif change == 4:
        parts.insert(at, _line(rng) + rng.choice(ENDS))
    elif change == 5 and at < len(parts):
        parts[at] = _line(rng) + rng.choice(ENDS)
    elif change == 6 and at < len(parts):
        del parts[at]
    elif change == 7 and parts:
        parts[-1] = parts[-1][: rng.randrange(len(parts[-1]) + 1)]
    return parts


def _opened(records: list[dict]) -> list[dict]:
    return [whole_record(r) for r in records]


def test_every_reload_gives_what_a_fresh_read_gives(tmp_path) -> None:
    rng, runs = random.Random(23), tmp_path / "runs.jsonl"
    for _ in range(60):
        end = rng.choice([b"\n", b"\r\n"])
        kept, parts = BriefRecords(), [_line(rng) + end for _ in range(rng.randrange(8))]
        for _ in range(25):
            runs.write_bytes(b"".join(parts))
            try:
                expected = load_history(runs)
            except UnicodeDecodeError:  # a character cut in half: neither reads it, and the reader recovers
                with pytest.raises(UnicodeDecodeError):
                    kept.load(runs)
            else:
                got = kept.load(runs)
                assert _opened(got) == expected
                assert got == BriefRecords().load(runs)
            parts = _changed(rng, parts)


def _write(runs: Path, count: int, end: str = "\n") -> None:
    runs.write_bytes("".join(json.dumps({"shard_id": f"s{n}", "task": "t"}) + end for n in range(count)).encode())


@pytest.mark.parametrize("end", ["\n", "\r\n"])
def test_only_what_was_added_is_split_and_digested(tmp_path, end) -> None:
    runs, kept = tmp_path / "runs.jsonl", BriefRecords()
    _write(runs, 50, end)
    first = kept.load(runs)
    _write(runs, 52, end)
    with patch.object(brief_records.hashlib, "sha256", wraps=brief_records.hashlib.sha256) as digest:
        again = kept.load(runs)
    assert digest.call_count == 2
    assert len(again) == 52 and all(a is b for a, b in zip(first, again, strict=False))


def test_a_deleted_history_is_forgotten(tmp_path) -> None:
    runs, kept = tmp_path / "runs.jsonl", BriefRecords()
    _write(runs, 3)
    assert len(kept.load(runs)) == 3
    runs.unlink()
    assert kept.load(runs) == []
    _write(runs, 2)
    assert len(kept.load(runs)) == 2
