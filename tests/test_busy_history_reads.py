"""Windows denies readers while the history file is being replaced: busy must never read as "no Receipts".

Seen on main (Windows, Python 3.11): a Receipt that one read had just returned
was missing from the next. The denial is simulated here so every system runs it.
"""
from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from openshard.history.jsonl_store import count_lines, history_file_lock
from openshard.history.store import load_history, newest_record, settled_read
from openshard.routing.adaptive.history_evidence import load_history_evidence
from openshard.tui.state import load_last_run_entry
from tests import capture_fixtures

RECORD = {"receipt_id": "a" * 32, "task": "Fix a thing", "execution_model": "m"}


@pytest.fixture
def runs(tmp_path: Path) -> Path:
    path = tmp_path / ".openshard" / "runs.jsonl"
    path.parent.mkdir()
    path.write_text(json.dumps(RECORD) + "\n", encoding="utf-8")
    return path


@contextmanager
def _being_replaced(runs: Path, monkeypatch, seconds: float = 0.2):
    """A writer holds the history lock, and opening *runs* is denied until just before it lets go."""
    real_open, busy, started = Path.open, threading.Event(), threading.Event()

    def opened(self, *args, **kwargs):
        if self == runs and busy.is_set():
            raise PermissionError(13, "Permission denied", str(self))
        return real_open(self, *args, **kwargs)

    def write():
        with history_file_lock(runs):
            busy.set()
            started.set()
            time.sleep(seconds)
            busy.clear()

    monkeypatch.setattr(Path, "open", opened)
    writer = threading.Thread(target=write)
    writer.start()
    assert started.wait(10)
    try:
        yield
    finally:
        writer.join()


@pytest.mark.parametrize("read", [
    pytest.param(lambda p: len(load_history(p)), id="receipt-list"),
    pytest.param(lambda p: 1 if newest_record(p) else 0, id="newest-receipt"),
    pytest.param(lambda p: 1 if load_last_run_entry(p.parent.parent) else 0, id="terminal-app"),
    pytest.param(lambda p: load_history_evidence(p).entries_scanned, id="model-choice"),
    pytest.param(lambda p: settled_read(p, count_lines), id="osn-run-number"),
    pytest.param(lambda p: len(capture_fixtures._lines(p.parent.parent)), id="test-helper"),
])
def test_a_history_being_replaced_is_waited_for(runs, monkeypatch, read):
    with _being_replaced(runs, monkeypatch):
        assert read(runs) == 1


def test_the_test_helper_reports_a_file_that_stays_denied():
    def denied():
        raise PermissionError("still held")

    with pytest.raises(PermissionError):
        capture_fixtures._when_not_busy(denied, timeout=0.02)


def test_looking_for_past_results_creates_no_history(tmp_path):
    load_history_evidence(tmp_path / ".openshard" / "runs.jsonl")
    assert not (tmp_path / ".openshard").exists()
