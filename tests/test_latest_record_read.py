"""Commands that show only the newest Receipt parse only that record of ``runs.jsonl``.

``history.store.newest_record`` and ``load_history(...)[-1]`` must name the
same record for any file, or ``openshard last`` and ``openshard history``
would disagree about which Receipt is the latest.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.history import jsonl_store, store
from openshard.history.feedback import build_feedback_record, log_feedback_record
from openshard.history.jsonl_store import history_file_lock, upsert_jsonl
from openshard.history.receipt_signing import receipt_projection
from openshard.history.shard_hash import INTEGRITY_AS_STORED_FIELD, compute_shard_hash
from openshard.history.store import latest_record, load_history, newest_record


def _rec(n: int, *, shard: bool = True, **extra) -> dict:
    entry = {
        "schema_version": "1.2", "timestamp": f"2026-10-18T10:00:{n % 60:02d}Z", "task": f"task {n}",
        "executor": "native", "receipt_id": "rcpt_" + hashlib.md5(str(n).encode()).hexdigest(), "summary": "done",
        **({"shard_id": f"shard-20261018-{n:04d}"} if shard else {}), **extra,
    }
    entry["content_hash"] = compute_shard_hash(entry)
    return entry


A, B = json.dumps(_rec(1)), json.dumps(_rec(2))
BARE = json.dumps(_rec(3, shard=False))
TAMPERED = B.replace("task 2", "task two")

HISTORIES = {
    "empty": "",
    "one": A + "\n",
    "no_final_newline": A + "\n" + B,
    "crlf": A + "\r\n" + B + "\r\n",
    "cr_only": A + "\r" + B + "\r",
    "trailing_blank_lines": A + "\n" + B + "\n\n  \n\t\n",
    "trailing_malformed": A + "\n" + B + '\n{not json\n[1, 2]\n"text"\nnull\n{"task": "torn',
    "only_malformed": "{not json\n[1]\n",
    "padded": A + "\n" + B + " " * 3000 + "\n",
    "no_shard_id": A + "\n{bad\n" + BARE + "\n",
    "empty_shard_id": A + "\n" + json.dumps(_rec(4, shard=False, shard_id="")) + "\n",
    "odd_shard_id": A + "\n" + json.dumps(_rec(4, shard=False, shard_id=7)) + "\n",
    "empty_object": A + "\n{}\n",
    "tampered": A + "\n" + TAMPERED + "\n",
    "no_hash": A + "\n" + json.dumps({"task": "old", "shard_id": "s", "raw_prompt": "x"}) + "\n",
    "stored_integrity_marker": A + "\n" + json.dumps({**_rec(5), INTEGRITY_AS_STORED_FIELD: "valid"}) + "\n",
    "duplicate_ids": A + "\n" + B + "\n" + A + "\n",
    "bom": "\ufeff" + A + "\n",
    "bom_on_last": A + "\n\ufeff" + B + "\n",
    "nul_padding": A + "\n" + B + "\n" + "\0" * 40,
    "non_ascii": A + "\n" + json.dumps(_rec(6, note="caf\u00e9 \u6f22\u5b57 \U0001f600"), ensure_ascii=False) + "\n",
}
# Characters str.splitlines() ends a line at, besides \n and \r.
for _ch in "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029":
    _name = f"sep_{ord(_ch):x}"
    HISTORIES[f"{_name}_inside_a_string"] = A + "\n" + json.dumps(_rec(7, x="Q")).replace("Q", f"a{_ch}b") + "\n"
    HISTORIES[f"{_name}_between_records"] = A + "\n" + B + _ch + json.dumps(_rec(8)) + "\n"
    HISTORIES[f"{_name}_then_junk"] = A + "\n" + B + _ch + "junk\n"
    HISTORIES[f"{_name}_around"] = A + "\n" + _ch + B + _ch + "\n" + _ch + "\n"


def _write(tmp_path: Path, content: str | bytes) -> Path:
    runs = tmp_path / ".openshard" / "runs.jsonl"
    runs.parent.mkdir(parents=True, exist_ok=True)
    runs.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return runs


def _assert_same_as_whole_load(runs: Path) -> None:
    whole = load_history(runs, coerce=False)
    numbered = newest_record(runs, numbered=True)
    got = newest_record(runs)
    if not whole:
        assert got is None and numbered is None
        return
    assert numbered == (len(whole) - 1, whole[-1])
    assert got is not None
    index, record = got
    assert record == whole[-1] and list(record) == list(whole[-1])
    if index is None:
        assert record["shard_id"]
        assert receipt_projection(record, None, []) == receipt_projection(record, len(whole) - 1, [])
    else:
        assert index == len(whole) - 1


@pytest.mark.parametrize("name", list(HISTORIES))
def test_newest_record_is_the_last_one_load_history_returns(tmp_path, name) -> None:
    _assert_same_as_whole_load(_write(tmp_path, HISTORIES[name]))


def test_newest_record_matches_on_random_histories(tmp_path) -> None:
    rng = random.Random(7)
    pieces = [A, B, BARE, TAMPERED, "{}", "[1]", "junk", "", "  ", "\u00e9", "\ufeff", A[:40], B[40:]]
    seps = ["\n"] * 6 + ["\r\n", "\r", "\x0b", "\x0c", "\x1c", "\x85", "\u2028", " "]
    for _ in range(400):
        text = "".join(rng.choice(pieces) + rng.choice(seps) for _ in range(rng.randrange(8)))
        _assert_same_as_whole_load(_write(tmp_path, text))


@pytest.mark.parametrize("block", [1, 2, 3, 7, 64])
def test_a_block_that_ends_anywhere_reads_the_same(tmp_path, monkeypatch, block) -> None:
    """Records, characters and damage cut by the end of a block, in the read from the end and the damage check."""
    contents = [text.encode("utf-8") for text in HISTORIES.values() if isinstance(text, str) and len(text) < 2000]
    contents += [A.encode() + bad + b"\n" + B.encode() + b"\n" for bad in (b"\xff", b"\xe6\xbc", b"\xed\xa0\x80")]
    contents += [A.encode() + b"\n" + B.encode() + b"\n\xe6\xbc"]
    for content in contents:
        runs = _write(tmp_path, content)
        monkeypatch.setattr(store, "_SCAN_BLOCK_BYTES", block)
        monkeypatch.setattr(jsonl_store, "_SCAN_BLOCK_BYTES", block)
        try:
            load_history(runs)
        except UnicodeDecodeError:
            for numbered in (False, True):
                with pytest.raises(UnicodeDecodeError):
                    newest_record(runs, numbered=numbered)
        else:
            _assert_same_as_whole_load(runs)


def test_a_huge_line_anywhere(tmp_path) -> None:
    huge = json.dumps(_rec(4, note="x" * 3_000_000))
    for lines in ([A, huge], [huge, A], [A, huge[:-1]]):
        _assert_same_as_whole_load(_write(tmp_path, "\n".join(lines) + "\n"))


@pytest.mark.parametrize("at", ["before", "inside", "after"])
def test_bytes_that_are_not_utf8_raise_as_a_whole_load_does(tmp_path, at) -> None:
    """Also far before the newest record: damage is not passed over in silence."""
    a, b = A.encode(), B.encode()
    runs = _write(tmp_path, {"before": b"\xff\n" + a + b"\n" + b, "inside": a + b"\n" + b[:-1] + b"\xff}\n",
                             "after": a + b"\n" + b + b"\n\xed\xa0\x80\n"}[at])
    for read in (load_history, newest_record):
        with pytest.raises(UnicodeDecodeError):
            read(runs)


def test_an_older_line_that_breaks_the_json_parser_does_not_hide_the_newest(tmp_path) -> None:
    """The one input where the two differ: a whole load raises RecursionError on such a line."""
    assert newest_record(_write(tmp_path, '{"a":' * 200_000 + "\n" + B + "\n")) == (None, json.loads(B))


def test_latest_record_still_always_gives_the_index(tmp_path) -> None:
    assert latest_record(_write(tmp_path, A + "\n" + B + "\n"), coerce=False) == (1, json.loads(B))


def test_a_missing_or_unreadable_history_is_none_and_creates_nothing(tmp_path) -> None:
    assert newest_record(tmp_path / ".openshard" / "runs.jsonl") is None
    assert not (tmp_path / ".openshard").exists()
    (tmp_path / "d" / "runs.jsonl").mkdir(parents=True)  # a directory where the file should be
    assert newest_record(tmp_path / "d" / "runs.jsonl") is None


def test_the_read_holds_the_lock_and_goes_ahead_without_it_after_the_wait(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(store, "_READ_LOCK_TIMEOUT_SECONDS", 0.05)
    runs = _write(tmp_path, A + "\n" + B + "\n")
    held: list[bool] = []
    real = store._from_the_end

    def spy(fh):
        held.append(jsonl_store._intra_process_lock(jsonl_store._lock_path_for(runs)).locked())
        return real(fh)

    monkeypatch.setattr(store, "_from_the_end", spy)
    assert newest_record(runs) == (None, json.loads(B))
    assert held == [True]
    with history_file_lock(runs):
        assert newest_record(runs) == (None, json.loads(B))


@pytest.mark.parametrize(("content", "numbered"), [(BARE, False), (B, True)])
def test_the_index_and_the_record_come_from_one_read(tmp_path, content, numbered) -> None:
    runs = _write(tmp_path, A + "\n" + content + "\n")
    with patch.object(store, "settled_read", wraps=store.settled_read) as read:
        assert newest_record(runs, numbered=numbered) == (1, json.loads(content))
    assert read.call_count == 1


def test_an_interrupted_overwrite_is_redone_before_the_read(tmp_path) -> None:
    runs = _write(tmp_path, A + "\n" + B + " " * 200 + "\n")
    line = (json.dumps(_rec(2, note="n")).encode().ljust(len(B) + 200) + b"\n")
    st = os.stat(runs)
    meta = {"offset": len(A) + 1, "length": len(line), "sha256": hashlib.sha256(line).hexdigest(),
            "dev": st.st_dev, "ino": st.st_ino}
    jsonl_store._redo_path(runs).write_bytes(json.dumps(meta).encode() + b"\n" + line)
    got = newest_record(runs)
    assert got is not None and got[1]["note"] == "n"
    assert not jsonl_store._redo_path(runs).exists()


def test_a_record_another_writer_updated_or_appended_is_seen(tmp_path) -> None:
    runs = _write(tmp_path, A + "\n" + B + "\n")
    changed = _rec(2, note="longer than before")
    upsert_jsonl(runs, changed, lambda r: r.get("receipt_id") == changed["receipt_id"], key=changed["receipt_id"])
    assert newest_record(runs) == (None, changed)
    jsonl_store.append_jsonl(runs, _rec(9))
    assert newest_record(runs) == (None, _rec(9))


# ---------------------------------------------------------------------------
# The commands
# ---------------------------------------------------------------------------

COMMANDS = [
    "last", "last --more", "last --full", "last --json", "trust last", "trust last --json", "proof last",
    "proof last --json", "shard verify last", "verify --dry-run", "verify --dry-run --json",
    "verify --signature", "verify --signature --json", "ci check", "ci check --json", "reflect last",
    "reflect last --json", "pr comment", "pr comment --json", "candidates-last", "diff-last", "apply-last --dry-run",
    "resume-last", "eval create-from-last", "eval create-from-last --json",
]


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.mark.parametrize("command", COMMANDS)
def test_a_command_on_the_newest_receipt_parses_one_record(repo: Path, command: str) -> None:
    _write(repo, "".join(json.dumps(_rec(n)) + "\n" for n in range(40)))
    with patch.object(store, "_parse_record", wraps=store._parse_record) as parsed:
        result = CliRunner().invoke(cli, command.split())
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert parsed.call_count == 1


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("name", ["empty", "only_malformed", "trailing_malformed", "no_shard_id", "tampered"])
def test_a_command_prints_what_a_whole_load_gives(repo: Path, command: str, name: str) -> None:
    def whole(path: Path, *, numbered: bool = False) -> tuple[int, dict] | None:
        return latest_record(path, coerce=False)

    _write(repo, HISTORIES[name])
    now = CliRunner().invoke(cli, command.split())
    with patch.object(store, "newest_record", whole):
        before = CliRunner().invoke(cli, command.split())
    assert (now.output, now.exit_code) == (before.output, before.exit_code)


@pytest.mark.parametrize("flag", ["--more", "--full"])
def test_feedback_filed_under_the_records_position_is_still_shown(repo: Path, flag: str) -> None:
    """``feedback.jsonl`` names a run by its position, whatever ``shard_id`` the record stores."""
    entry = _rec(5, shard_id="shard-20261018-0777")
    _write(repo, A + "\n{bad\n" + json.dumps(entry) + "\n")
    log_feedback_record(build_feedback_record(entry, 1, "accepted", "clean result"))
    assert "clean result" in CliRunner().invoke(cli, ["last", flag]).output
    assert newest_record(repo / ".openshard" / "runs.jsonl", numbered=True) == (1, entry)


def test_a_record_without_a_shard_id_is_still_numbered_by_its_position(repo: Path) -> None:
    _write(repo, HISTORIES["no_shard_id"])  # the second well-formed record
    out = json.loads(CliRunner().invoke(cli, ["last", "--json"]).output)
    assert out["shard_id"] == "shard-20261018-0002"
