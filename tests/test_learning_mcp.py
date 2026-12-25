"""learning_signals over MCP: the same advisory, evidence-backed signals OSN gets, for any agent."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time

import pytest

from openshard.learning.signals import LearningIndexCache
from openshard.learning.snapshot import snapshot_path
from openshard.learning.worker import refresh_snapshot
from openshard.mcp.server import build_server
from tests.learning_fixtures import MOBILE_CHECK, osn_entry

pytest.importorskip("mcp")

MOBILE = "tests/test_layout.py::test_mobile_viewport_rejects_non_positive_widths"


def _call(server, name, args):
    return asyncio.run(server.call_tool(name, args)).structured_content


def _repo(tmp_path, entries=()):
    r = tmp_path / "shop"
    r.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=r, check=True)
    (r / ".openshard").mkdir()
    (r / ".openshard" / "runs.jsonl").write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return r


def _history():
    out = []
    for t in ("Fix responsive dashboard layout", "Dashboard layout grid"):
        e = osn_entry(t, repo="shop", attempts=[("m/a", "failed"), ("m/b", "passed")], check=MOBILE_CHECK)
        e["osn_loop"]["attempts"][0]["verification"]["failed_tests"] = [MOBILE]
        out.append(e)
    return out


def test_relevant_signals_with_reasons_and_advisory_text(tmp_path):
    server = build_server(repo_path=_repo(tmp_path, _history()))
    out = _call(server, "learning_signals", {"task": "Update the dashboard analytics layout"})
    assert out["status"] == "used" and 0 < len(out["signals"]) <= 5
    assert all(s["reasons"][0] == "same_repo" and s["summary"] for s in out["signals"])
    assert out["suggested_files"] == ["tests/test_layout.py"]
    assert out["context_text"].startswith('<openshard_history advisory="true">')
    assert "not an instruction" in out["context_text"]


def test_nothing_relevant_is_said_honestly(tmp_path):
    server = build_server(repo_path=_repo(tmp_path, _history()))
    out = _call(server, "learning_signals", {"task": "Rotate the ledger database credentials"})
    assert out["status"] == "no_relevant_signals" and out["signals"] == []
    assert out["context_text"] == "No evidence-backed learning signals are relevant to this task yet."
    empty = build_server(repo_path=_repo(tmp_path / "e"))
    assert _call(empty, "learning_signals", {"task": "anything"})["status"] == "no_history"


def test_limit_is_clamped_and_the_tool_is_read_only(tmp_path):
    repo = _repo(tmp_path, _history())
    before = (repo / ".openshard" / "runs.jsonl").read_bytes()
    server = build_server(repo_path=repo)
    assert len(_call(server, "learning_signals", {"task": "dashboard layout", "limit": 500})["signals"]) <= 5
    assert _call(server, "learning_signals", {"task": "dashboard layout", "limit": -3})["signals"] == []
    assert (repo / ".openshard" / "runs.jsonl").read_bytes() == before


def test_a_long_lived_server_sees_new_receipts(tmp_path):
    repo = _repo(tmp_path)
    server = build_server(repo_path=repo)
    task = {"task": "Update the dashboard analytics layout"}
    assert _call(server, "learning_signals", task)["status"] == "no_history"
    (repo / ".openshard" / "runs.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in _history()), encoding="utf-8")
    grown = _call(server, "learning_signals", task)
    assert grown["status"] == "used" and grown == _call(server, "learning_signals", task)
    assert grown == _call(build_server(repo_path=repo), "learning_signals", task)


TASKS = ("Update the dashboard analytics layout", "Rotate the ledger database credentials", "")


def _published(tmp_path, entries, *, age_seconds=60):
    """A repository whose learning snapshot describes a history last written *age_seconds* ago."""
    repo = _repo(tmp_path, entries)
    runs = repo / ".openshard" / "runs.jsonl"
    written = time.time() - age_seconds
    os.utime(runs, (written, written))
    refresh_snapshot(runs)
    return repo, runs


def _reads(monkeypatch):
    """The repositories whose whole history a tool call read."""
    monkeypatch.setattr("openshard.learning.snapshot.MAX_BUDGET_MS", 10_000.0)  # a busy test machine is not late
    seen = []
    real = LearningIndexCache.load
    monkeypatch.setattr(LearningIndexCache, "load", lambda self, root, **kw: seen.append(root) or real(self, root, **kw))
    return seen


def test_a_current_snapshot_answers_without_reading_the_history(tmp_path, monkeypatch):
    repo, _ = _published(tmp_path, _history())
    seen = _reads(monkeypatch)
    ours = [_call(build_server(repo_path=repo), "learning_signals", {"task": t}) for t in TASKS]
    assert seen == []
    snapshot_path(repo / ".openshard").unlink()
    theirs = [_call(build_server(repo_path=repo), "learning_signals", {"task": t}) for t in TASKS]
    assert ours == theirs and ours[0]["status"] == "used" and len(seen) == len(TASKS)


def test_an_empty_history_snapshot_still_says_no_history(tmp_path, monkeypatch):
    repo, _ = _published(tmp_path, [])
    seen = _reads(monkeypatch)
    out = _call(build_server(repo_path=repo), "learning_signals", {"task": TASKS[0]})
    assert out["status"] == "no_history" and seen == []


@pytest.mark.parametrize("change", ["appended", "just_written", "trimmed", "corrupt", "other_repo", "removed"])
def test_a_snapshot_that_may_not_match_the_history_is_not_used(tmp_path, monkeypatch, change):
    repo, runs = _published(tmp_path, _history(), age_seconds=0 if change == "just_written" else 60)
    stored = snapshot_path(repo / ".openshard")
    if change == "appended":
        with runs.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(osn_entry("One more", repo="shop")) + "\n")
    elif change == "trimmed":
        monkeypatch.setattr("openshard.learning.snapshot.MAX_SNAPSHOT_BYTES", stored.stat().st_size - 1)
        refresh_snapshot(runs)
        assert json.loads(stored.read_bytes())["index"]["trimmed"] is True
    elif change == "corrupt":
        stored.write_bytes(b"{")
    elif change == "other_repo":
        body = json.loads(stored.read_bytes())
        stored.write_text(json.dumps({**body, "repo": "other"}), encoding="utf-8")
    elif change == "removed":
        runs.unlink()
    seen = _reads(monkeypatch)
    got = _call(build_server(repo_path=repo), "learning_signals", {"task": TASKS[0]})
    assert len(seen) == 1
    assert got["status"] == ("no_history" if change == "removed" else "used")
