"""Persistent connected capture: one account connection, many agent sessions."""
from __future__ import annotations

import io
import json
import subprocess
import threading
import time
import urllib.error
from pathlib import Path

import pytest

from openshard.adapters.claude_hooks import handle_claude_hook
from openshard.connected import config as cconfig
from openshard.history.store import load_history
from openshard.remote import collector, spool
from openshard.remote import config as rconfig
from openshard.sync import config as sconfig
from openshard.sync.transport import (
    KIND_CREATED,
    KIND_DUPLICATE,
    KIND_FORBIDDEN,
    KIND_UNAUTHORIZED,
    KIND_UNAVAILABLE,
    SendResult,
)
from tests.capture_fixtures import _git, _make_repo

ORG = "0f1e2d3c-4b5a-4697-8877-665544332211"
ENDPOINT = "https://platform.example.test"
OSC = "osc_AbCd1234_" + "c" * 43
OSK = "osk_AbCd1234_" + "k" * 43
OSR = "osr_AbCd1234_" + "r" * 43
OSA = "osa_AbCd1234_" + "a" * 43
OSM = "osm_AbCd1234_" + "m" * 43
OSF = "osf_AbCd1234_" + "f" * 43
CAPTURE_ID = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
SID = "12121212-3434-4565-8787-909090909090"


class FakeConnectedPlatform:
    def __init__(self, event_results: list[SendResult] | None = None) -> None:
        self.event_results = list(event_results or [SendResult(KIND_DUPLICATE, 200)])
        self.batches: list[dict] = []
        self.receipts: list[dict] = []
        self.evidence: list[tuple[str, dict]] = []

    def send_events(self, batch: dict) -> SendResult:
        self.batches.append(json.loads(json.dumps(batch)))
        return self.event_results.pop(0) if len(self.event_results) > 1 else self.event_results[0]

    def send(self, envelope: dict) -> SendResult:
        self.receipts.append(json.loads(json.dumps(envelope)))
        return SendResult(KIND_CREATED, 201)

    def send_evidence(self, receipt_id: str, envelope: dict) -> SendResult:
        self.evidence.append((receipt_id, json.loads(json.dumps(envelope))))
        return SendResult(KIND_CREATED, 201)


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    path = tmp_path / "home"
    monkeypatch.setenv("OPENSHARD_HOME", str(path))
    monkeypatch.setenv("OPENSHARD_REMOTE_NO_SPAWN", "1")
    # What this process remembers of earlier looks: one left due by another test adds a pass to this one.
    monkeypatch.setattr(collector, "_looked", {})
    monkeypatch.setattr(collector, "_look_due", {})
    for name in (
        rconfig.URL_ENV, rconfig.TOKEN_ENV, rconfig.DISABLE_ENV,
        cconfig.ENDPOINT_ENV, cconfig.ORG_ENV, cconfig.TOKEN_ENV,
        cconfig.CREDENTIAL_MODE_ENV, cconfig.SURFACE_ENV, cconfig.DISABLE_ENV,
        sconfig.ENDPOINT_ENV, sconfig.ORG_ENV, sconfig.API_KEY_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = _make_repo(tmp_path / "repo")
    _git(root, "remote", "add", "origin", "https://github.com/openshard/widget.git")
    return root


def _connected_env(monkeypatch, surface: str = "claude-code-web") -> None:
    monkeypatch.setenv(cconfig.ENDPOINT_ENV, ENDPOINT)
    monkeypatch.setenv(cconfig.ORG_ENV, ORG)
    monkeypatch.setenv(cconfig.TOKEN_ENV, OSC)
    monkeypatch.setenv(cconfig.SURFACE_ENV, surface)


def _proxy_env(monkeypatch, surface: str = "claude-code-web") -> None:
    """Claude Cloud: the osc_ token is in the provider's credential store, not the environment."""
    monkeypatch.setenv(cconfig.ENDPOINT_ENV, ENDPOINT)
    monkeypatch.setenv(cconfig.ORG_ENV, ORG)
    monkeypatch.setenv(cconfig.TOKEN_ENV, cconfig.PROXY_INJECTED_TOKEN)
    monkeypatch.setenv(cconfig.SURFACE_ENV, surface)


class _Response:
    """A minimal successful answer for the transport under test."""

    def __init__(self, status: int, body: bytes = b"{}") -> None:
        self.status = status
        self._body = body

    def read(self, _n: int = -1) -> bytes:
        return self._body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_exc) -> None:
        return None


def _http_error(status: int, code: str) -> urllib.error.HTTPError:
    body = json.dumps({"error": {"code": code, "message": code}}).encode("utf-8")
    return urllib.error.HTTPError(ENDPOINT, status, code, {}, io.BytesIO(body))  # type: ignore[arg-type]


def _capture_urlopen(monkeypatch, outcome):
    """Replace the call that opens the URL; record each Request; return the recorded list."""
    seen: list = []

    def fake(request, timeout=None):
        seen.append(request)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr("openshard.connected.transport.open_without_redirects", fake)
    return seen


def _hook(repo: Path, event: str, **extra) -> None:
    payload = {"session_id": SID, "cwd": str(repo), "hook_event_name": event, **extra}
    handle_claude_hook(payload, env={"CLAUDE_PROJECT_DIR": str(repo)})


def _work(repo: Path, *, end: bool = False) -> None:
    _hook(repo, "SessionStart", source="startup")
    _hook(repo, "UserPromptSubmit", prompt="make connected capture work")
    _hook(
        repo,
        "PostToolUse",
        tool_name="Bash",
        tool_input={"command": "python -m pytest -q"},
    )
    if end:
        _hook(repo, "SessionEnd", reason="other")


class TestConnectedConfig:
    def test_explicit_scoped_connection(self, home, monkeypatch):
        _connected_env(monkeypatch, "chatgpt-work")
        connection = cconfig.resolve_connection()
        assert connection is not None
        assert connection.endpoint == ENDPOINT
        assert connection.organisation_id == ORG
        assert connection.token == OSC
        assert connection.source == "env"

    def test_trusted_local_platform_link_is_automatically_a_connection(self, home):
        sconfig.save_link(endpoint=ENDPOINT, organisation_id=ORG, api_key=OSK)
        connection = cconfig.resolve_connection()
        assert connection is not None
        assert connection.source == "platform_link"
        assert connection.token == OSK

    def test_proxy_injected_marker_is_a_proxy_backed_connection(self, home, monkeypatch):
        _proxy_env(monkeypatch)
        connection = cconfig.resolve_connection()
        assert connection is not None
        assert connection.endpoint == ENDPOINT
        assert connection.organisation_id == ORG
        assert connection.token == "proxy-injected"
        assert connection.source == cconfig.SOURCE_PROXY == "proxy"
        assert connection.proxy_backed is True
        assert cconfig.available_hint() is True

    def test_real_tokens_are_not_proxy_backed(self, home, monkeypatch):
        _connected_env(monkeypatch)
        connection = cconfig.resolve_connection()
        assert connection is not None and connection.proxy_backed is False
        monkeypatch.delenv(cconfig.TOKEN_ENV)
        sconfig.save_link(endpoint=ENDPOINT, organisation_id=ORG, api_key=OSK)
        linked = cconfig.resolve_connection()
        assert linked is not None and linked.proxy_backed is False

    def test_opaque_hosted_vault_placeholder_can_be_proxy_backed(self, home, monkeypatch):
        _connected_env(monkeypatch, "codex-cloud")
        monkeypatch.setenv(cconfig.TOKEN_ENV, "vault-placeholder-opaque-123")
        monkeypatch.setenv(cconfig.CREDENTIAL_MODE_ENV, "proxy")
        connection = cconfig.resolve_connection()
        assert connection is not None
        assert connection.token == "vault-placeholder-opaque-123"
        assert connection.source == cconfig.SOURCE_PROXY
        assert connection.proxy_backed is True

    @pytest.mark.parametrize("bad", [OSC, OSK, "has whitespace", "line\nbreak", "\tbad", ""])
    def test_proxy_mode_rejects_real_tokens_and_unsafe_placeholders(self, home, monkeypatch, bad):
        _connected_env(monkeypatch, "codex-cloud")
        monkeypatch.setenv(cconfig.CREDENTIAL_MODE_ENV, "proxy")
        monkeypatch.setenv(cconfig.TOKEN_ENV, bad)
        assert cconfig.resolve_connection() is None

    @pytest.mark.parametrize("token", [
        "Proxy-Injected", "proxy_injected", "proxy-injected-1", "proxy", "injected",
        "bogus", "osc_short", "osk_" + "!" * 40, "Bearer " + OSC, "",
    ])
    def test_only_the_exact_marker_or_a_well_formed_token_is_accepted(self, home, monkeypatch, token):
        _connected_env(monkeypatch)
        monkeypatch.setenv(cconfig.TOKEN_ENV, token)
        assert cconfig.resolve_connection() is None

    def test_marker_tolerates_surrounding_whitespace_like_real_tokens(self, home, monkeypatch):
        _proxy_env(monkeypatch)
        monkeypatch.setenv(cconfig.TOKEN_ENV, "  proxy-injected\n")
        connection = cconfig.resolve_connection()
        assert connection is not None and connection.proxy_backed is True
        assert connection.token == "proxy-injected"

    def test_proxy_marker_still_yields_to_disable_switch(self, home, monkeypatch):
        _proxy_env(monkeypatch)
        monkeypatch.setenv(cconfig.DISABLE_ENV, "off")
        assert cconfig.resolve_connection() is None
        assert cconfig.available_hint() is False

    def test_remote_cloud_surface_is_inferred_without_per_run_setup(self, home, monkeypatch):
        _connected_env(monkeypatch)
        monkeypatch.delenv(cconfig.SURFACE_ENV)
        monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
        entry = {
            "capture": {"session_id": SID, "agent": "claude_code", "provider": "anthropic"},
            "repo_identity": "github.com/openshard/widget",
            "repo": "widget",
            "branch": "main",
        }
        session = cconfig.session_from_entry(entry, {"run_id": "run-1"})
        assert session is not None
        assert session.surface == "claude-code-web"
        assert session.external_session_id == SID


class TestProxyBackedTransport:
    """The marker travels through the unchanged transport; the Platform's answer is reported as is."""

    def _client(self, monkeypatch):
        from openshard.connected.transport import ConnectedCaptureClient

        _proxy_env(monkeypatch)
        connection = cconfig.resolve_connection()
        assert connection is not None and connection.proxy_backed
        session = cconfig.ConnectedSession("claude-code-web", SID, "claude_code", None, None, None, None)
        return ConnectedCaptureClient(connection, session, user_agent="openshard/test")

    def test_marker_is_sent_as_the_bearer_for_the_proxy_to_replace(self, home, monkeypatch):
        client = self._client(monkeypatch)
        seen = _capture_urlopen(monkeypatch, _Response(201, b'{"accepted":0}'))
        result = client.send_events({"source": "claude_hooks", "collector_id": "c1", "events": []})
        assert result.kind == KIND_CREATED
        assert len(seen) == 1
        assert seen[0].full_url == f"{ENDPOINT}/v1/orgs/{ORG}/connected-captures/events"
        assert seen[0].get_header("Authorization") == "Bearer proxy-injected"

    def test_missing_injection_is_reported_as_unauthorized_not_accepted(self, home, monkeypatch):
        client = self._client(monkeypatch)
        _capture_urlopen(monkeypatch, _http_error(401, "unauthenticated"))
        result = client.send_events({"source": "claude_hooks", "collector_id": "c1", "events": []})
        assert result.accepted is False
        assert result.kind == KIND_UNAUTHORIZED
        assert result.status == 401
        assert result.code == "unauthenticated"

    def test_wrong_injected_credential_is_reported_as_forbidden(self, home, monkeypatch):
        client = self._client(monkeypatch)
        _capture_urlopen(monkeypatch, _http_error(403, "forbidden"))
        result = client.send({"receipt_id": "rcpt_x"})
        assert result.accepted is False
        assert result.kind == KIND_FORBIDDEN
        assert result.status == 403


class TestConnectedCollector:
    def test_proxy_backed_session_streams_and_stops_honestly_when_nothing_is_injected(
        self, home, repo, monkeypatch,
    ):
        _proxy_env(monkeypatch)
        _work(repo)
        pending = spool.pending_count()
        assert pending > 0

        # The proxy did not replace the marker: the Platform refuses it.
        _capture_urlopen(monkeypatch, _http_error(401, "unauthenticated"))
        report = collector.flush(now=100.0)
        assert report.attached is True
        assert report.stopped == "unauthorized"
        assert report.events_sent == 0
        assert spool.pending_count() == pending
        state = spool.read_state()
        assert state is not None and state["stopped"] == "unauthorized"

    def test_proxy_backed_session_drains_through_the_proxy(self, home, repo, monkeypatch):
        _proxy_env(monkeypatch)
        _work(repo)
        pending = spool.pending_count()
        seen = _capture_urlopen(monkeypatch, _Response(201, b'{"accepted":1}'))
        report = collector.flush(now=100.0)
        assert report.stopped is None
        assert report.events_sent == pending
        assert spool.pending_count() == 0
        assert seen and all(r.get_header("Authorization") == "Bearer proxy-injected" for r in seen)


    def test_connected_session_spools_without_remote_create_or_attach(self, home, repo, monkeypatch):
        _connected_env(monkeypatch)
        assert rconfig.resolve_attachment() is None
        _work(repo)

        state = spool.read_state()
        assert state is not None
        assert state["capture_id"].startswith("connected-")
        assert state["connected"]["surface"] == "claude-code-web"
        assert state["connected"]["external_session_id"] == SID
        assert spool.pending_count() > 0

    def test_first_hook_already_names_the_repository_and_branch(self, home, repo, monkeypatch):
        """The hosted capture row is created from the first batch, before any fold has
        run, so the identity must travel with the SessionStart Event, not the Receipt."""
        _connected_env(monkeypatch)
        _hook(repo, "SessionStart", source="startup")

        state = spool.read_state()
        assert state is not None
        connected = state["connected"]
        assert connected["repo_identity"] == "github.com/openshard/widget"
        branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo, check=True,
                                capture_output=True, text=True).stdout.strip()
        assert connected["branch"] == branch
        assert spool.pending_count() > 0

    def test_offline_keeps_evidence_then_retry_drains_it(self, home, repo, monkeypatch):
        _connected_env(monkeypatch)
        _work(repo)
        before = spool.pending_count()
        assert before > 0

        fake = FakeConnectedPlatform([
            SendResult(KIND_UNAVAILABLE, None),
            SendResult(KIND_DUPLICATE, 200),
        ])
        first = collector.flush(client=fake, now=100.0)
        assert first.stopped == "unavailable"
        assert spool.pending_count() == before

        # Clear the deterministic retry timer rather than waiting in a unit test.
        state = spool.read_state()
        assert state is not None
        spool.update_state(None, state["capture_id"], backoff_until=None)
        second = collector.flush(client=fake, now=200.0)
        assert second.events_sent == before
        assert spool.pending_count() == 0

    def test_completed_connected_session_delivers_canonical_receipt(self, home, repo, monkeypatch):
        _connected_env(monkeypatch)
        _work(repo, end=True)
        entries = load_history(repo / ".openshard" / "runs.jsonl", coerce=True)
        assert entries and entries[-1]["receipt_id"].startswith("rcpt_")

        fake = FakeConnectedPlatform()
        report = collector.flush(client=fake, deliver=True)
        assert report.stopped is None
        assert fake.receipts
        assert fake.receipts[-1]["receipt"]["receipt_id"] == entries[-1]["receipt_id"]

    def test_explicit_manual_remote_capture_wins(self, home, repo, monkeypatch):
        _connected_env(monkeypatch)
        rconfig.save_attachment(
            capture_url=f"{ENDPOINT}/v1/remote-captures/{CAPTURE_ID}",
            token=OSR,
            organisation_id=ORG,
        )
        _work(repo)
        state = spool.read_state()
        assert state is not None
        assert state["capture_id"] == CAPTURE_ID
        assert "connected" not in state

    @pytest.mark.parametrize("secret", [OSC, OSA, OSM, OSF])
    def test_openshard_secret_is_withheld_before_spooling(self, home, secret):
        event = {
            "schema_version": 1,
            "event_id": "evt-connected-secret",
            "event_type": "tool.invoked",
            "occurred_at": "2026-10-01T00:00:00Z",
            "run_id": "run-1",
            "shard_id": "shard-20261001-0001",
            "attempt_number": 1,
            "actor": "codex_hooks",
            "source": "codex_hooks",
            "action": f"Bash used {secret}",
            "target": "python",
            "status": "unknown",
            "evidence": "agent_reported",
            "metadata": {},
            "raw_content_stored": False,
        }
        wire = spool.wire_event(event)
        assert wire is not None
        assert wire["action"] == "[withheld]"
        assert secret not in json.dumps(wire)
class TestConcurrentConnectedSessions:
    def test_switching_sessions_keeps_both_pending_journals(self, home, repo, monkeypatch):
        _connected_env(monkeypatch)
        _work(repo)
        first = spool.pending_count()
        other_sid = "abababab-3434-4565-8787-909090909090"
        for event, extra in [("SessionStart", {"source": "startup"}), ("UserPromptSubmit", {"prompt": "second task"}), ("PostToolUse", {"tool_name": "Bash", "tool_input": {"command": "python -m pytest -q"}})]:
            handle_claude_hook({"session_id": other_sid, "cwd": str(repo), "hook_event_name": event, **extra})
        assert spool.pending_count() > first
        fake = FakeConnectedPlatform()
        report = collector.flush(client=fake)
        assert report.events_sent > first
        assert len({batch["collector_id"] for batch in fake.batches}) == 2
        assert spool.pending_count() == 0

    def test_changing_organisation_never_sends_queued_session_to_new_account(self, home, repo, monkeypatch):
        _connected_env(monkeypatch)
        _work(repo)
        pending = spool.pending_count()
        monkeypatch.setenv(cconfig.ORG_ENV, "1f1e2d3c-4b5a-4697-8877-665544332211")
        fake = FakeConnectedPlatform()
        report = collector.flush(client=fake)
        assert report.stopped == "connection_changed"
        assert fake.batches == []
        assert spool.pending_count() == pending

    def test_delivery_requests_reach_every_session_for_the_repository(self, home, repo, monkeypatch):
        _connected_env(monkeypatch)
        _work(repo)
        handle_claude_hook({"session_id": "abababab-3434-4565-8787-909090909090", "cwd": str(repo), "hook_event_name": "SessionStart", "source": "startup"})
        assert collector.request_delivery(repo_root=repo)
        assert all((spool.read_state(env) or {}).get("deliver") for env in spool.connected_envs())

    def test_delivery_does_not_include_unrelated_receipts(self, home, repo, monkeypatch):
        _connected_env(monkeypatch)
        _work(repo, end=True)
        own = load_history(repo / ".openshard" / "runs.jsonl", coerce=True)[-1]
        foreign = dict(own, receipt_id="rcpt_" + "f" * 32, run_id="foreign-run")
        history = repo / ".openshard" / "runs.jsonl"
        with history.open("a") as stream:
            stream.write(json.dumps(foreign) + "\n")
        fake = FakeConnectedPlatform()
        collector.flush(client=fake, deliver=True)
        assert [r["receipt"]["receipt_id"] for r in fake.receipts] == [own["receipt_id"]]

    def test_status_reports_connected_sessions_without_claiming_manual_attachment(self, home, repo, monkeypatch):
        from click.testing import CliRunner

        from openshard.cli.main import cli

        _connected_env(monkeypatch)
        _work(repo)
        pending = spool.pending_count()
        result = CliRunner().invoke(cli, ["remote", "status", "--json"])
        assert result.exit_code == 0
        body = json.loads(result.output)
        assert body["status"] == "connected"
        assert body["connected"] is True and body["attachment"] is None
        assert len(body["sessions"]) == 1
        assert body["local"]["pending"] == pending
        assert OSC not in result.output
        assert body["connection_source"] == "env"
        plain = CliRunner().invoke(cli, ["remote", "status"])
        assert "Connected capture: 1 session(s)" in plain.output
        assert "credential: from env" in plain.output
        assert "not attached" not in plain.output

    def test_status_names_a_proxy_backed_credential_without_claiming_injection(self, home, repo, monkeypatch):
        from click.testing import CliRunner

        from openshard.cli.main import cli

        _proxy_env(monkeypatch)
        _work(repo)
        result = CliRunner().invoke(cli, ["remote", "status", "--json"])
        assert result.exit_code == 0
        body = json.loads(result.output)
        assert body["status"] == "connected"
        assert body["connection_source"] == "proxy"
        plain = CliRunner().invoke(cli, ["remote", "status"])
        assert "credential: from proxy" in plain.output
        assert "cannot see whether it did" in plain.output

    def test_legacy_connected_journal_survives_new_session_and_receives_delivery_request(self, home, repo, monkeypatch):
        import shutil

        _connected_env(monkeypatch)
        _work(repo)
        original = spool.connected_envs()[0]
        original_dir = spool.spool_dir(original)
        legacy = spool.session_env(None, "legacy")
        legacy_dir = spool.spool_dir(legacy)
        for name in (spool.STATE_FILENAME, spool.SPOOL_FILENAME):
            shutil.copyfile(original_dir / name, legacy_dir / name)
        shutil.rmtree(original_dir)
        first = spool.pending_count(legacy)
        handle_claude_hook({"session_id": "abababab-3434-4565-8787-909090909090", "cwd": str(repo), "hook_event_name": "SessionStart", "source": "startup"})
        assert spool.pending_count(legacy) == first
        assert len(spool.connected_envs()) == 1
        assert collector.request_delivery(repo_root=repo)
        assert (spool.read_state(legacy) or {})["deliver"] is True
        assert all((spool.read_state(env) or {}).get("deliver") for env in spool.connected_envs())
        fake = FakeConnectedPlatform()
        report = collector.flush(client=fake)
        assert report.events_sent > first
        assert len({batch["collector_id"] for batch in fake.batches}) == 2
        assert spool.pending_count() == 0


class TestMissingSessionEnd:
    def test_idle_session_delivers_partial_receipt_and_resume_preserves_it(self, home, repo, monkeypatch):
        from datetime import UTC, datetime, timedelta

        from openshard.adapters.claude_hooks import buffer_path, sweep_stale_buffers

        _connected_env(monkeypatch)
        _work(repo)
        fake = FakeConnectedPlatform()
        first = collector.flush(client=fake)
        assert first.receipts["in_progress"] == 1
        assert (spool.read_state(spool.connected_envs()[0]) or {})["deliver"] is True
        assert not fake.receipts
        later = datetime.now(UTC) + timedelta(hours=2)
        assert sweep_stale_buffers(repo, now=later)
        assert not buffer_path(repo, SID).exists()
        report = collector.flush(client=fake)
        assert report.receipts["created"] == 1
        original = load_history(repo / ".openshard" / "runs.jsonl", coerce=False)[0]
        assert original["capture"]["session_end_observed"] is False
        assert any(r["kind"] == "session_end_not_observed" for r in original["capture"]["completeness"]["reasons"])
        assert not any(e["event_type"] == "run.completed" for b in fake.batches for e in b["events"])
        _hook(repo, "UserPromptSubmit", prompt="more work")
        _hook(repo, "Stop")
        entries = load_history(repo / ".openshard" / "runs.jsonl", coerce=False)
        assert entries[0] == original
        assert entries[1]["receipt_id"] != original["receipt_id"]
        assert entries[1]["capture"]["resumed_from_receipt_id"] == original["receipt_id"]

    def test_detached_flusher_retries_event_backoff(self, monkeypatch):
        reports = iter([
            collector.RemoteFlushReport(attached=True, pending=1, stopped="unavailable"),
            collector.RemoteFlushReport(attached=True, pending=1, stopped="backoff"),
            collector.RemoteFlushReport(attached=True, events_sent=1),
        ])
        monkeypatch.setattr(collector, "flush", lambda env: next(reports))
        monkeypatch.setattr(collector.time, "sleep", lambda seconds: None)
        assert collector.run_background_flusher(settle_seconds=0).events_sent == 1

    def test_detached_flusher_retries_receipt_failure_without_pending_events(self, monkeypatch):
        reports = iter([
            collector.RemoteFlushReport(attached=True, receipts={"stopped": "paused: unavailable", "pending": 1}),
            collector.RemoteFlushReport(attached=True, receipts={"created": 1, "pending": 0}),
        ])
        monkeypatch.setattr(collector, "flush", lambda env: next(reports))
        monkeypatch.setattr(collector.time, "sleep", lambda seconds: None)
        assert collector.run_background_flusher(settle_seconds=0).receipts["created"] == 1


    def test_collector_does_not_keep_an_idle_session_live_with_heartbeats(self, home, repo, monkeypatch):
        _connected_env(monkeypatch)
        _work(repo)
        fake = FakeConnectedPlatform()
        collector.flush(client=fake)
        scoped = spool.connected_envs()[0]
        state = spool.read_state(scoped)
        report = collector.flush(client=fake, heartbeat=True, now=state["activity_at"] + 16 * 60)
        assert not report.heartbeat
        assert len(fake.batches) == 1


class _IdleService:
    """The service's flusher loop on a simulated clock, against a fake Platform."""

    def __init__(self, monkeypatch, client) -> None:
        self.now = time.time()
        self.last = self.now
        self.passes: list[float] = []
        self._woken = False
        service = self

        class Clock:
            @staticmethod
            def time() -> float:
                return service.now

        class Wake:
            def wait(self, seconds: float) -> bool:
                if not service._woken:
                    service.now += seconds
                return service._woken

            def set(self) -> None:
                service._woken = True

            def clear(self) -> None:
                service._woken = False

        class Stop:
            def is_set(self) -> bool:
                return False

            def wait(self, seconds: float) -> None:
                service.now += seconds

        real_flush = collector.flush

        def flush(env=None, **kwargs):
            if env is None:  # the loop's own pass, not one session's share of it
                self.passes.append(self.now)
            return real_flush(env, **{**kwargs, "client": client})

        self._stop = Stop()
        monkeypatch.setattr(collector, "time", Clock)
        monkeypatch.setattr(collector, "_wake", Wake())
        monkeypatch.setattr(collector, "flush", flush)

    def run(self, seconds: float) -> list[float]:
        """Tick for *seconds*; the gaps between the passes made, the first measured from the start."""
        start, seen = self.now, len(self.passes)
        while self.now < start + seconds:
            self.last = collector._flush_tick(self._stop, None, self.last)
        times = [start, *self.passes[seen:]]
        return [round(b - a) for a, b in zip(times, times[1:])]


class TestIdleService:
    """How often the capture service goes over its sessions when no Event arrives."""

    OTHER_SID = "abababab-3434-4565-8787-909090909090"
    QUIET = 20 * 60

    def _service(self, monkeypatch, repo, *, sessions: int = 1) -> tuple[_IdleService, FakeConnectedPlatform]:
        _connected_env(monkeypatch)
        _work(repo)
        if sessions == 2:
            handle_claude_hook({"session_id": self.OTHER_SID, "cwd": str(repo),
                                "hook_event_name": "SessionStart", "source": "startup"})
        fake = FakeConnectedPlatform()
        collector.flush(client=fake)
        assert spool.pending_count() == 0 and len(spool.connected_envs()) == sessions
        fake.batches.clear()
        return _IdleService(monkeypatch, fake), fake

    def _update(self, scoped, **fields) -> None:
        spool.update_state(scoped, (spool.read_state(scoped) or {})["capture_id"], **fields)

    def test_quiet_sessions_are_gone_over_once_a_minute_and_claim_no_contact(self, home, repo, monkeypatch):
        service, fake = self._service(monkeypatch, repo, sessions=2)
        for scoped in spool.connected_envs():
            self._update(scoped, last_contact_at="2026-01-01T00:00:00Z")
        service.now += self.QUIET
        service.last = service.now
        assert service.run(600) == [60] * 10
        assert fake.batches == []
        assert [(spool.read_state(e) or {})["last_contact_at"] for e in spool.connected_envs()] == [
            "2026-01-01T00:00:00Z"] * 2

    def test_a_failed_heartbeat_is_tried_again_at_the_next_tick(self, home, repo, monkeypatch):
        service, fake = self._service(monkeypatch, repo)
        fake.event_results = [SendResult(KIND_UNAVAILABLE, 503)] * 3 + [SendResult(KIND_DUPLICATE, 200)]
        assert service.run(135) == [60, 5, 5, 5, 60]
        assert len(fake.batches) == 5

    def test_a_failed_heartbeat_is_not_hidden_by_a_session_that_stopped_for_good(self, home, repo, monkeypatch):
        service, fake = self._service(monkeypatch, repo, sessions=2)
        first, _second = spool.connected_envs()
        self._update(first, stopped=collector.STOP_UNAUTHORIZED)
        fake.event_results = [SendResult(KIND_UNAVAILABLE, 503)]
        assert service.run(75) == [60, 5, 5, 5]
        assert len(fake.batches) == 4  # every one from the session that can still send

    @pytest.mark.parametrize("terminal_first", [False, True])
    def test_a_busy_session_is_tried_again_at_the_next_tick(self, home, repo, monkeypatch, terminal_first):
        from openshard.history.jsonl_store import history_file_lock

        service, _fake = self._service(monkeypatch, repo, sessions=2)
        first, second = spool.connected_envs()
        if terminal_first:
            self._update(first, stopped=collector.STOP_UNAUTHORIZED)
        service.now += self.QUIET
        service.last = service.now
        monkeypatch.setattr(collector, "_FLUSH_LOCK_TIMEOUT", 0.01)
        with history_file_lock(spool.spool_dir(second) / "flush"):
            assert service.run(70) == [60, 5, 5]
        assert service.run(65) == [5, 60]

    def test_a_new_event_leaves_promptly_after_an_idle_pass(self, home, repo, monkeypatch):
        service, fake = self._service(monkeypatch, repo)
        service.now += self.QUIET
        service.last = service.now
        assert service.run(60) == [60]
        _hook(repo, "UserPromptSubmit", prompt="more work")
        assert service.run(5) == [5]
        assert [e["event_type"] for b in fake.batches for e in b["events"]]
        assert spool.pending_count() == 0

    def test_a_wanted_receipt_is_delivered_without_a_new_event(self, home, repo, monkeypatch):
        service, fake = self._service(monkeypatch, repo)
        _hook(repo, "SessionEnd", reason="other")
        collector.flush(deliver=False)  # the Events leave; the Receipt is still owed
        scoped = spool.connected_envs()[0]
        assert spool.pending_count() == 0 and not fake.receipts
        assert (spool.read_state(scoped) or {})["deliver"] is True
        collector._wake.clear()
        service.now += self.QUIET
        service.last = service.now
        assert service.run(60) == [60]
        assert len(fake.receipts) == 1
        assert (spool.read_state(scoped) or {})["deliver"] is False


class TestLookingForReceipts:
    """Looking for a finished Receipt parses the whole history: when that is skipped, and when it never is."""

    OTHER_SID = "abababab-3434-4565-8787-909090909090"

    @pytest.fixture
    def fake(self, home, repo, monkeypatch) -> FakeConnectedPlatform:
        """One open session whose Receipt exists, looked for once and found unfinished."""
        _connected_env(monkeypatch)
        fake = FakeConnectedPlatform()
        _work(repo)
        assert collector.flush(client=fake).receipts["in_progress"] == 1
        return fake

    @pytest.fixture
    def looks(self, fake, monkeypatch) -> list[str]:
        """The session each later look was for."""
        seen: list[str] = []
        real = collector._deliver
        monkeypatch.setattr(collector, "_deliver", lambda env, link, client, state, history: (
            seen.append(state["capture_id"]), real(env, link, client, state, history))[1])
        return seen

    def _tool(self, repo) -> None:
        _hook(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={"stdout": ""})

    def _shut_down(self, monkeypatch, fake) -> None:
        """The service's last pass and nothing else."""
        real = collector.flush
        monkeypatch.setattr(collector, "flush", lambda env=None, **k: real(env, **{**k, "client": fake}))
        stop = threading.Event()
        stop.set()
        collector.flush_periodically(stop)

    def _state(self) -> dict:
        return spool.read_state(spool.connected_envs()[0]) or {}

    def test_tool_calls_in_an_open_session_do_not_parse_the_history(self, repo, fake, monkeypatch):
        from openshard.sync import client as sync_client

        parses: list[int] = []
        real = sync_client.load_history
        monkeypatch.setattr(sync_client, "load_history", lambda *a, **k: parses.append(1) or real(*a, **k))
        for _ in range(5):
            self._tool(repo)
            report = collector.flush(client=fake)
            assert report.events_sent and report.receipts is None  # the Event left; nothing is said of a Receipt
            assert self._state()["deliver"] is True  # still owed
        assert parses == []
        _hook(repo, "Stop")
        assert collector.flush(client=fake).receipts["created"] == 1
        assert parses

    @pytest.mark.parametrize("then", ["wake", "shutdown"])
    def test_a_look_between_the_history_write_and_the_buffer_delete_does_not_hide_the_receipt(
        self, repo, fake, looks, monkeypatch, then,
    ):
        from openshard.adapters import claude_hooks

        real_fold = claude_hooks._fold

        def fold(*args, **kwargs):
            result = real_fold(*args, **kwargs)
            collector.flush(client=fake, heartbeat=True)  # finished on disk, but its buffer is still there
            return result

        monkeypatch.setattr(claude_hooks, "_fold", fold)
        if then == "shutdown":  # and the hook never gets to ask
            monkeypatch.setattr(claude_hooks, "_remote_capture_record", lambda *a, **k: None)
        _hook(repo, "Stop")
        assert len(looks) == 1 and fake.receipts == []
        if then == "wake":
            collector.flush(client=fake)
        else:
            self._shut_down(monkeypatch, fake)
        assert len(fake.receipts) == 1

    def test_a_turn_finished_while_the_last_one_is_being_delivered_is_delivered_too(self, repo, fake, monkeypatch):
        _hook(repo, "Stop")
        real = collector._deliver
        during = [lambda: (_hook(repo, "UserPromptSubmit", prompt="next turn"), _hook(repo, "Stop"))]

        def deliver(*args):
            result = real(*args)
            if during:
                during.pop()()
            return result

        monkeypatch.setattr(collector, "_deliver", deliver)
        collector.flush(client=fake)
        assert len(fake.receipts) == 1
        collector.flush(client=fake)
        assert len(fake.receipts) == 2

    def test_a_change_nobody_signals_is_found_within_a_minute_of_the_last_look(self, repo, fake, looks, monkeypatch):
        from openshard.adapters import claude_hooks

        service = _IdleService(monkeypatch, fake)
        self._tool(repo)
        collector._wake.clear()
        service.run(5)
        assert looks == []
        with monkeypatch.context() as quiet:
            quiet.setattr(claude_hooks, "_remote_capture_record", lambda *a, **k: None)
            _hook(repo, "Stop")
        fake.batches.clear()
        for n in range(9):  # Events keep leaving, so no heartbeat pass is due for a minute after them
            spool.append(spool.connected_envs()[0], self._state()["capture_id"], [
                {"event_id": f"evt-late-{n}", "event_type": "tool.completed"}])
            service.run(5)
        assert len(fake.batches) == 9 and looks == [] and fake.receipts == []
        service.run(20)
        assert len(looks) == 1 and len(fake.receipts) == 1

    def test_a_request_from_verify_looks_at_once(self, repo, fake, looks):
        self._tool(repo)
        collector.flush(client=fake)
        assert looks == []
        assert collector.request_delivery(repo_root=repo) is True
        collector.flush(client=fake)
        assert len(looks) == 1

    def test_a_receipt_that_could_not_be_sent_is_tried_at_every_flush(self, repo, fake, looks, monkeypatch):
        from openshard.sync import transport as sync_transport

        accept = fake.send
        monkeypatch.setattr(fake, "send", lambda envelope: SendResult(KIND_UNAVAILABLE, 503))
        _hook(repo, "Stop")
        for n in (1, 2, 3):
            assert collector.flush(client=fake).receipts["stopped"] == "paused: unavailable"
            assert len(looks) == n
        monkeypatch.setattr(fake, "send", accept)
        sync_transport.clear_backoff(None)
        assert collector.flush(client=fake).receipts["created"] == 1
        assert self._state()["deliver"] is False

    def test_a_detached_flusher_keeps_looking_while_usage_is_owed(self, repo, fake, monkeypatch):
        answers = [1, 1, 1, 0]
        monkeypatch.setattr(collector, "_deliver", lambda *a: {"in_progress": 0, "usage_pending": answers.pop(0)})
        monkeypatch.setattr(collector.time, "sleep", lambda seconds: None)
        real = collector.flush
        monkeypatch.setattr(collector, "flush", lambda env=None, **k: real(env, **{**k, "client": fake}))
        _hook(repo, "Stop")
        collector.run_background_flusher(settle_seconds=0)
        assert answers == []
        assert self._state()["deliver"] is False

    def test_two_sessions_in_one_repository_are_looked_for_apart(self, repo, fake, looks):
        def other(event: str, **extra) -> None:
            handle_claude_hook({"session_id": self.OTHER_SID, "cwd": str(repo), "hook_event_name": event, **extra})

        other("SessionStart", source="startup")
        other("UserPromptSubmit", prompt="something else")
        (repo / "other.py").write_text("y = 1\n", encoding="utf-8")
        other("PostToolUse", tool_name="Write", tool_input={"file_path": str(repo / "other.py")},
              tool_response={"success": True})
        collector.flush(client=fake)
        [second] = set(looks)
        looks.clear()
        self._tool(repo)
        collector.flush(client=fake)
        assert looks == []
        _hook(repo, "Stop")
        collector.flush(client=fake)
        assert len(looks) == 1 and looks[0] != second
        assert len(fake.receipts) == 1
        other("Stop")
        collector.flush(client=fake)
        assert looks[1:] == [second]
        assert len({json.dumps(r, sort_keys=True) for r in fake.receipts}) == 2


class TestCursorCloudTurn:
    def test_stop_delivers_a_partial_turn_without_waiting_for_session_end(self, home, repo, monkeypatch):
        from openshard.adapters.claude_hooks import handle_hook

        _connected_env(monkeypatch, "cursor-cloud")
        sid = "bc-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        def hook(event, **fields):
            return handle_hook({"conversation_id": sid, "generation_id": "run-first", "cwd": str(repo),
                                "workspace_roots": [str(repo)], "hook_event_name": event, **fields}, agent="cursor")
        hook("beforeSubmitPrompt", prompt="cloud task")
        hook("stop", status="completed")
        fake = FakeConnectedPlatform()
        report = collector.flush(client=fake)
        assert report.receipts["created"] == 1
        original = load_history(repo / ".openshard" / "runs.jsonl", coerce=False)[0]
        assert original["capture"]["session_end_observed"] is False
        assert original["capture"]["task_status"] == "turn_completed"
        assert not any(e["event_type"] == "run.completed" for b in fake.batches for e in b["events"])
        hook("beforeSubmitPrompt", prompt="next turn")
        hook("stop", status="completed")
        first, second = load_history(repo / ".openshard" / "runs.jsonl", coerce=False)
        assert first == original
        assert second["receipt_id"] != first["receipt_id"]


def test_delayed_usage_keeps_detached_delivery_retryable():
    report = collector.RemoteFlushReport(receipts={"usage_pending": 1})
    assert collector._retryable_work(report)
    report.receipts = {"usage_pending": 0}
    assert not collector._retryable_work(report)


def test_claude_cloud_stop_seals_partial_receipt_and_resume_preserves_bytes(home, repo, monkeypatch):
    _proxy_env(monkeypatch)
    _work(repo)
    _hook(repo, "Stop")
    fake = FakeConnectedPlatform()
    assert collector.flush(client=fake).receipts["created"] == 1
    history = repo / ".openshard" / "runs.jsonl"
    original_bytes = history.read_bytes()
    original = load_history(history, coerce=False)[0]
    assert original["capture"]["session_end_observed"] is False
    assert original["capture"]["task_status"] == "turn_completed"
    assert any(r["kind"] == "session_end_not_observed" for r in original["capture"]["completeness"]["reasons"])
    assert not any(e["event_type"] == "run.completed" for b in fake.batches for e in b["events"])
    _hook(repo, "UserPromptSubmit", prompt="next cloud turn")
    _hook(repo, "Stop")
    assert collector.flush(client=fake).receipts["created"] == 1
    assert history.read_bytes().startswith(original_bytes)
    first, second = load_history(history, coerce=False)
    assert first == original
    assert second["receipt_id"] != first["receipt_id"]
    assert second["capture"]["resumed_from_receipt_id"] == first["receipt_id"]


class TestARefusedCredentialIsKeptWhereItCanBeFound:
    """A credential the dashboard refuses loses every event; `openshard doctor` and the Claude plugin read this record."""

    def _client(self, monkeypatch):
        from openshard.connected.transport import ConnectedCaptureClient

        _connected_env(monkeypatch)
        connection = cconfig.resolve_connection()
        assert connection is not None
        session = cconfig.ConnectedSession("claude-code-web", SID, "claude_code", None, None, None, None)
        return ConnectedCaptureClient(connection, session, user_agent="openshard/test")

    def _refusals(self) -> list[dict]:
        from openshard.util.trouble import read_trouble

        return [row for row in read_trouble().values() if row.get("kind") == "cloud_capture_refused"]

    def test_a_403_is_noted_counted_and_explained_with_its_fix(self, home, monkeypatch):
        from openshard.util.trouble import recent_trouble, trouble_lines

        client = self._client(monkeypatch)
        _capture_urlopen(monkeypatch, _http_error(403, "forbidden"))
        batch = {"source": "claude_hooks", "collector_id": "c1", "events": []}
        client.send_events(batch)
        client.send_events(batch)
        (row,) = self._refusals()
        assert row["count"] == 2 and row["error"] == "CaptureRefused"
        (line,) = trouble_lines(recent_trouble())
        assert "the dashboard refused this credential" in line and "failed 2 times" in line
        assert "Fix: rebuild the plugin" in line and "--org" in line

    def test_an_accepted_send_forgets_the_refusal_and_keeps_other_trouble(self, home, monkeypatch):
        from openshard.util.trouble import note_trouble, read_trouble

        client = self._client(monkeypatch)
        note_trouble("upload", OSError("x"))
        _capture_urlopen(monkeypatch, _http_error(401, "unauthorized"))
        client.send_events({"source": "claude_hooks", "collector_id": "c1", "events": []})
        assert self._refusals()
        _capture_urlopen(monkeypatch, _Response(201, b'{"accepted":0}'))
        client.send_events({"source": "claude_hooks", "collector_id": "c1", "events": []})
        assert not self._refusals()
        assert [row["kind"] for row in read_trouble().values()] == ["upload"]

    def test_a_server_error_is_not_a_refusal(self, home, monkeypatch):
        client = self._client(monkeypatch)
        _capture_urlopen(monkeypatch, _http_error(503, "unavailable"))
        client.send_events({"source": "claude_hooks", "collector_id": "c1", "events": []})
        assert not self._refusals()
