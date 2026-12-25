"""A session of any length delivers every Receipt it made, and says so when one cannot go."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.connected import config as cconfig
from openshard.history.store import load_history
from openshard.remote import collector, spool
from openshard.sync.transport import KIND_UNAVAILABLE, SendResult
from openshard.util.trouble import recent_trouble, trouble_lines
from tests.test_connected_capture import (  # noqa: F401 - home and repo are fixtures
    FakeConnectedPlatform,
    _connected_env,
    _hook,
    home,
    repo,
)

RUNS = Path(".openshard") / "runs.jsonl"


def _turns(root: Path, count: int, *, first: bool = True) -> None:
    if first:
        _hook(root, "SessionStart", source="startup")
    for n in range(count):
        _hook(root, "UserPromptSubmit", prompt=f"turn {n}")
        _hook(root, "PostToolUse", tool_name="Bash", tool_input={"command": "python -m pytest -q"})
        _hook(root, "Stop")


def _made(root: Path) -> list[str]:
    return [e["receipt_id"] for e in load_history(root / RUNS)]


def _scope() -> dict[str, str]:
    (scoped,) = spool.connected_envs()
    return scoped


def _as_left_by_an_older_version() -> None:
    """The state 0.6.2 left behind: ten links, the later Receipts nowhere, nothing said."""
    path = spool.spool_dir(_scope()) / spool.STATE_FILENAME
    state = json.loads(path.read_text(encoding="utf-8"))
    state["links"] = state["links"][:10]
    for key in ("links_whole", "links_over", "deliver_asked"):
        state.pop(key, None)
    state["deliver"] = False
    path.write_text(json.dumps(state), encoding="utf-8")


def _sent(fake: FakeConnectedPlatform) -> list[str]:
    return [envelope["receipt"]["receipt_id"] for envelope in fake.receipts]


class _FailsOnce(FakeConnectedPlatform):
    def __init__(self, at: int) -> None:
        super().__init__()
        self.at, self.calls = at, 0

    def send(self, envelope: dict) -> SendResult:
        self.calls += 1
        return SendResult(KIND_UNAVAILABLE, 503) if self.calls == self.at else super().send(envelope)


@pytest.fixture(autouse=True)
def _fresh(home, monkeypatch):  # noqa: F811
    _connected_env(monkeypatch)


def _flush_until_drained(fake: FakeConnectedPlatform, monkeypatch, passes: int = 6) -> None:
    from openshard.sync import transport

    for _ in range(passes):
        transport.clear_backoff()  # the wait after a failure is not what is tested here
        collector.flush(client=fake, heartbeat=True)


def test_sixty_receipts_arrive_in_order_though_one_send_failed(repo, monkeypatch):  # noqa: F811
    _turns(repo, 60)
    made = _made(repo)
    assert len(made) == 60
    fake = _FailsOnce(at=30)
    _flush_until_drained(fake, monkeypatch)
    assert _sent(fake) == made
    assert max(len(b["links"]) for b in fake.batches) == spool.BATCH_LINKS
    assert fake.batches[-1]["links"][-1]["receipt_id"] == made[-1]
    assert recent_trouble() == []


def test_a_session_stuck_at_ten_catches_up_by_itself(repo, monkeypatch):  # noqa: F811
    _turns(repo, 14)
    made = _made(repo)
    _as_left_by_an_older_version()
    fake = FakeConnectedPlatform()
    collector.flush(client=fake)  # nothing asked for it, and no new turn was needed
    assert _sent(fake) == made
    _turns(repo, 1, first=False)
    _flush_until_drained(fake, monkeypatch, passes=2)
    assert _sent(fake) == _made(repo)


def test_catching_up_takes_only_this_sessions_receipts(repo, monkeypatch):  # noqa: F811
    _turns(repo, 12)
    mine = _made(repo)
    with (repo / RUNS).open("a", encoding="utf-8") as handle:
        other = json.loads((repo / RUNS).read_text(encoding="utf-8").splitlines()[-1])
        other["receipt_id"], other["capture"]["session_id"] = "rcpt_" + "a" * 32, "99999999-0000-4000-8000-000000000000"
        handle.write(json.dumps(other) + "\n")
    _as_left_by_an_older_version()
    fake = FakeConnectedPlatform()
    collector.flush(client=fake)
    assert _sent(fake) == mine


def test_catching_up_never_sends_another_organisations_receipts(repo, monkeypatch):  # noqa: F811
    _turns(repo, 12)
    before = _made(repo)
    _as_left_by_an_older_version()
    monkeypatch.setenv(cconfig.ORG_ENV, "22222222-2222-4222-8222-222222222222")
    _turns(repo, 2, first=False)
    after = _made(repo)[len(before):]
    fake = FakeConnectedPlatform()
    _flush_until_drained(fake, monkeypatch, passes=2)
    assert after and _sent(fake) == after
    from tests.test_connected_capture import ORG

    monkeypatch.setenv(cconfig.ORG_ENV, ORG)
    first = FakeConnectedPlatform()
    _flush_until_drained(first, monkeypatch, passes=2)
    assert not set(_sent(first)) & set(after)


def test_a_receipt_past_the_limit_is_reported_once_per_receipt(repo, monkeypatch):  # noqa: F811
    monkeypatch.setattr(spool, "MAX_LINKS", 3)
    _turns(repo, 5)
    state = spool.read_state(_scope()) or {}
    assert len(state["links"]) == 3
    assert state["links_over"] == 2
    (line,) = trouble_lines(recent_trouble())
    assert "later Receipts" in line and "2 times" in line and "start a new session" in line
    shown = CliRunner().invoke(cli, ["remote", "status"])
    assert "2 Receipt(s) past the 3 one session can send" in shown.output
