"""Keys and secret files never reach the model, another host or a file on disk."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import yaml
from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.config.settings import load_config_safe, save_config
from openshard.connected.transport import ConnectedCaptureClient
from openshard.remote import admin
from openshard.remote.transport import RemoteCaptureClient
from openshard.security.secret_scan import scrub_text_for_secrets
from openshard.sync.transport import HttpsPlatformTransport

SECRET = "hunter2-hunter2-hunter2"




class TestKeysAreNotWrittenToTheConfig:
    KEY = "sk-ant-" + "a" * 30

    def test_init_yes_leaves_the_environments_key_out(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", self.KEY)
        result = CliRunner().invoke(cli, ["init", "--yes"])
        written = tmp_path / ".openshard" / "config.yml"
        assert result.exit_code == 0 and written.is_file(), result.output
        assert self.KEY not in written.read_text() and "api_key" not in written.read_text()

    def test_any_save_of_a_loaded_config_leaves_it_out_and_keeps_one_already_there(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("OPENAI_API_KEY", self.KEY)
        path = save_config({**load_config_safe()[0], "mode": "x"})
        assert "openai_api_key" not in yaml.safe_load(path.read_text())
        path.write_text(f"openai_api_key: {self.KEY}\n")
        save_config(load_config_safe()[0])
        assert yaml.safe_load(path.read_text())["openai_api_key"] == self.KEY


@pytest.fixture
def redirecting():
    """A server that answers every request with a redirect to a second one, and what the second one was sent."""
    received: list[dict] = []

    class Other(BaseHTTPRequestHandler):
        def _take(self):
            received.append(dict(self.headers))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        do_GET = do_POST = _take

        def log_message(self, *_args):
            pass

    other = HTTPServer(("127.0.0.1", 0), Other)

    class First(BaseHTTPRequestHandler):
        def _send_away(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{other.server_port}/login")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST = _send_away

        def log_message(self, *_args):
            pass

    first = HTTPServer(("127.0.0.1", 0), First)
    for server in (first, other):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{first.server_port}", received
    for server in (first, other):
        server.shutdown()
        server.server_close()


class TestNoRedirectWithACredential:
    def test_receipt_sync(self, redirecting):
        base, received = redirecting
        link = _Link(endpoint=base, organisation_id="org", api_key="osk_" + "a" * 30, source="env")
        result = HttpsPlatformTransport(link, user_agent="t").send({"a": 1})
        assert received == [] and not result.accepted

    def test_connected_capture(self, redirecting):
        base, received = redirecting
        client = ConnectedCaptureClient(_Link(endpoint=base, organisation_id="org", token="osc_x"),
                                        _Link(surface="s", external_session_id="e"), user_agent="t")
        assert not client.send({"a": 1}).accepted and received == []

    def test_remote_capture(self, redirecting):
        base, received = redirecting
        client = RemoteCaptureClient(_Link(capture_url=base, token="osr_x"), user_agent="t")
        assert not client.send({"a": 1}).accepted and received == []
        ok, _ = admin._call(_Link(endpoint=base, organisation_id="org", api_key="osk_x"), "POST", "", {})
        assert ok is False and received == []


class _Link:
    def __init__(self, **fields):
        self.__dict__.update(fields)

    def ingest_url(self) -> str:
        return f"{self.endpoint}/receipts"


@pytest.mark.parametrize("token", [
    "osk_" + "aB3" * 12, "osc_" + "aB3" * 12, "gho_" + "aB3" * 12, "ghs_" + "aB3" * 12, "xoxb-" + "123456789012-" * 2 + "aB3aB3",
])
def test_a_pasted_token_is_not_stored(tmp_path, monkeypatch, token):
    assert token not in repr(scrub_text_for_secrets(f"use {token} please"))
    monkeypatch.chdir(tmp_path)
    CliRunner().invoke(cli, ["import", "claude", "--task", f"use {token} please"])
    stored = "".join(p.read_text(errors="replace") for p in tmp_path.rglob("*") if p.is_file())
    assert token not in stored
    assert json.dumps(token)[1:-1] not in stored
