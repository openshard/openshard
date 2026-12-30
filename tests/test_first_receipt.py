"""What a new user meets between installing Openshard and their first Receipt."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openshard.adapters.claude_code_import import _parse_git_changed_files
from openshard.adapters.claude_mcp_install import install_claude_mcp
from openshard.cli.first_send import web_origin
from openshard.sync import client, transport
from openshard.sync.transport import SendResult
from tests.test_claude_setup import _MCP_MODULE, _subprocess_router, _which
from tests.test_connect_cmd import repo  # noqa: F401  (fixture)
from tests.test_login_cmd import (  # noqa: F401  (fixtures)
    _approved,
    _login,
    _Platform,
    clock,
    home,
    platform,
)

BILLING = "Settings > Billing"


def _history(root: Path, *, n: int = 1) -> None:
    path = root / ".openshard" / "runs.jsonl"
    path.parent.mkdir(exist_ok=True)
    path.write_text("".join(json.dumps({"receipt_id": f"rcpt_{i:032x}"}) + "\n" for i in range(n)), encoding="utf-8")


def _report(**kw) -> client.FlushReport:
    report = client.FlushReport()
    report.connected = True
    for key, value in kw.items():
        setattr(report, key, value)
    return report


class TestLoginSendsAtOnce:
    def test_receipts_made_before_signing_in_are_sent_by_login(self, platform, clock, home, repo, monkeypatch):  # noqa: F811
        _history(repo, n=7)
        _Platform.token_script = [_approved()]
        with patch("openshard.sync.client.flush", return_value=_report(created=5, sent=5, pending=2)) as flush:
            out = _login(["--endpoint", platform, "--no-browser"], repo, monkeypatch)
        assert out.exit_code == 0, out.output
        assert flush.call_count == 1 and flush.call_args.kwargs["limit"] == 5
        assert "Sent 5 Receipts already recorded here. 2 more will follow in the background." in out.output
        assert f"{platform}/receipts" in out.output

    def test_a_plan_without_sync_is_said_with_what_to_do(self, platform, clock, home, repo, monkeypatch):  # noqa: F811
        _history(repo)
        _Platform.token_script = [_approved()]
        with patch("openshard.sync.client.flush", return_value=_report(stopped="paused: plan_required", sent=1, pending=1)):
            out = _login(["--endpoint", platform, "--no-browser"], repo, monkeypatch)
        assert "Not sent: this organisation's plan does not include sending Receipts" in out.output
        assert f"{platform}/settings/billing" in out.output and "openshard sync now" in out.output

    def test_nothing_recorded_yet_sends_and_says_nothing(self, platform, clock, home, repo, monkeypatch):  # noqa: F811
        _Platform.token_script = [_approved()]
        with patch("openshard.sync.client.flush") as flush:
            out = _login(["--endpoint", platform, "--no-browser"], repo, monkeypatch)
        assert out.exit_code == 0 and not flush.called and "Sent " not in out.output.split("Waiting for approval")[1]

    def test_a_link_that_failed_its_check_sends_nothing(self, platform, clock, home, repo, monkeypatch):  # noqa: F811
        _history(repo)
        _Platform.token_script, _Platform.caps_status = [_approved()], 401
        with patch("openshard.sync.client.flush") as flush:
            _login(["--endpoint", platform, "--no-browser"], repo, monkeypatch)
        assert not flush.called

    def test_web_origin(self):
        assert web_origin("https://app.openshard.dev/device") == "https://app.openshard.dev"
        assert web_origin("javascript:alert(1)") is None


class TestPlanRequired:
    BODY = json.dumps({"error": {"code": "plan_required", "message": "needs Pro", "details": {"plans": ["pro"]}}}).encode()

    def test_402_is_its_own_answer_not_an_outage(self):
        assert transport.classify_status(402, self.BODY).kind == "plan_required"
        assert transport.classify_evidence_status(402, self.BODY).kind == "plan_required"

    def test_the_pause_stays_short_so_a_new_trial_is_noticed(self, tmp_path):
        env = {"OPENSHARD_HOME": str(tmp_path)}
        transport.record_link_failure("plan_required", env, now=1000.0)
        transport.record_link_failure("plan_required", env, now=2000.0)
        assert transport.in_backoff(env, now=2299.0) == "plan_required" and transport.in_backoff(env, now=2301.0) is None

    def test_sync_now_asks_again_after_a_plan_pause_and_explains_a_second_no(self, home, repo, monkeypatch):  # noqa: F811
        from openshard.cli.main import cli
        from openshard.sync.config import save_link

        _history(repo)
        monkeypatch.chdir(repo)
        save_link(endpoint="https://api.example.test", organisation_id="0f1e2d3c-4b5a-4697-8877-665544332211",
                  api_key="osk_abcdEFGH_0123456789abcdefghijklmnop")
        transport.record_link_failure("plan_required")
        status = CliRunner().invoke(cli, ["sync", "status"]).output
        assert "waiting (this organisation's plan" in status and "unavailable" not in status
        seen: list[str | None] = []

        def flush(*_a, **_k):
            seen.append(transport.in_backoff())
            return _report(stopped="paused: plan_required", sent=1, pending=1)

        with patch("openshard.sync.client.flush", side_effect=flush):
            out = CliRunner().invoke(cli, ["sync", "now"]).output
        assert seen == [None]
        assert BILLING in out and "Sent " not in out

    def test_a_plan_answer_stops_the_pass_and_keeps_the_receipt_pending(self):
        assert SendResult("plan_required", 402).kind in transport.LINK_KINDS
        assert not SendResult("plan_required", 402).accepted


class TestSetupWithoutTheMcpExtra:
    @pytest.fixture
    def root(self, tmp_path: Path) -> Path:
        (tmp_path / ".git").mkdir()
        return tmp_path

    def _install(self, root: Path, router, **kw):
        with patch(f"{_MCP_MODULE}.shutil.which", side_effect=_which), \
             patch(f"{_MCP_MODULE}.subprocess.run", side_effect=router) as run, \
             patch(f"{_MCP_MODULE}.mcp_extra_installed", return_value=False):
            return install_claude_mcp(repo_path=root, **kw), [c.args[0] for c in run.call_args_list]

    def test_setup_does_not_add_a_server_that_cannot_start(self, root):
        result, calls = self._install(root, _subprocess_router(), need_extra=True)
        assert result.status == "skipped" and result.warnings == []
        assert not any("add" in argv for argv in calls)

    def test_an_entry_already_there_is_left_alone_and_still_warned_about(self, root):
        result, calls = self._install(root, _subprocess_router(str(root.resolve())), need_extra=True)
        assert result.status == "already_installed" and any("mcp" in w for w in result.warnings)
        assert not any("remove" in argv for argv in calls)

    def test_setup_is_ready_and_quiet_about_it(self, root, monkeypatch):
        from openshard.cli.main import cli

        monkeypatch.chdir(root)
        with patch(f"{_MCP_MODULE}.shutil.which", side_effect=_which), \
             patch(f"{_MCP_MODULE}.subprocess.run", side_effect=_subprocess_router()), \
             patch(f"{_MCP_MODULE}.mcp_extra_installed", return_value=False):
            out = CliRunner().invoke(cli, ["setup", "--yes"])
        assert out.exit_code == 0, out.output
        assert "MCP:           off (optional" in out.output and "will fail to start" not in out.output
        assert "say yes if Claude Code asks whether you trust the folder" in out.output
        assert "Not found:     Codex" in out.output and "not found (skipped)" not in out.output


def test_setup_outside_a_project_says_where_to_go(tmp_path, monkeypatch):
    from openshard.cli.main import cli

    monkeypatch.chdir(tmp_path)
    out = CliRunner().invoke(cli, ["setup", "--yes"])
    assert out.exit_code == 1
    assert "Nothing was set up: this folder is not a git repository." in out.output
    assert "cd your-project" in out.output and "capture install claude --global" in out.output


def test_only_untracked_python_caches_are_left_out(tmp_path):
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                       check=True, capture_output=True)

    git("init", "-q")
    cache = tmp_path / "__pycache__"
    cache.mkdir()
    (cache / "kept.pyc").write_bytes(b"\0committed")
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "init")
    (cache / "app.pyc").write_bytes(b"\0")
    (cache / "kept.pyc").write_bytes(b"\0changed")
    (tmp_path / "new.py").write_text("y = 1\n", encoding="utf-8")
    files, _source = _parse_git_changed_files(tmp_path, include_untracked=True)
    assert [f["path"] for f in files] == ["__pycache__/kept.pyc", "new.py"]
