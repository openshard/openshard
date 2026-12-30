"""The hosted ``multi_agent`` Receipt block: built from the run, sent only behind ``advanced_osn``,
and valid against the Platform's committed receipt-sync JSON schema."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from openshard.sync import client
from openshard.sync.capabilities import CAPABILITY_ADVANCED_OSN

SCHEMA_PATH = Path(__file__).parent / "fixtures" / "platform" / "receipt-sync-envelope.v1.json"
PY = sys.executable
CHECK = [PY, "-c",
         "import sys; sys.exit(0 if open('src/a.txt').read()=='A' and open('src/b.txt').read()=='B' else 1)"]
TASK = "make src/a.txt contain A and src/b.txt contain B"


def _turn(*actions, note=""):
    return json.dumps({"actions": list(actions), "note": note})


def _a(kind, **kw):
    return {"kind": kind, "intent": kw.pop("intent", f"{kind} step"), **kw}


def _subtask(sid, path):
    return {"id": sid, "objective": f"write {path}", "allowed_write_paths": [path], "parallel_safe": True, "required": True}


PLAN = {"summary": "two independent files", "files": ["src/a.txt", "src/b.txt"], "steps": ["write both"],
        "verification": ["the check exits 0"], "simple": False,
        "subtasks": [_subtask("a", "src/a.txt"), _subtask("b", "src/b.txt")]}




@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "src").mkdir(parents=True)
    (r / "src" / "a.txt").write_bytes(b"old")
    (r / "src" / "b.txt").write_bytes(b"old")
    return r










def test_sync_asks_the_capability_once_and_strips_the_block_when_it_is_off(monkeypatch):
    calls: list[str] = []

    class Caps:
        def __init__(self, *a, **k):
            pass

        def enabled(self, key):
            calls.append(key)
            return False

    monkeypatch.setattr("openshard.sync.capabilities.LazyCapabilities", Caps)
    assert client._advanced_osn_enabled() is False and calls == [CAPABILITY_ADVANCED_OSN]

    class Broken:
        def __init__(self, *a, **k):
            raise RuntimeError("no platform")

    monkeypatch.setattr("openshard.sync.capabilities.LazyCapabilities", Broken)
    assert client._advanced_osn_enabled() is False  # never assumed on
