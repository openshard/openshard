"""The Claude plugin: Openshard capture for every Claude session, including cloud chats."""

from __future__ import annotations

import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from openshard.adapters import claude_plugin as cp
from openshard.adapters import claude_plugin_spool as sp
from openshard.adapters.claude_hooks_install import HOOK_EVENTS, TOOL_MATCHER
from openshard.cli.main import cli

CONN = cp.Connection(endpoint="https://api.openshard.dev", organisation_id="01ae53cd-d297-4be1-b30a-73f5dce72ff9",
                     token="osc_" + "a" * 32)

REPO = Path(__file__).resolve().parents[1]

needs_sh = pytest.mark.skipif(sys.platform == "win32" or shutil.which("sh") is None, reason="POSIX sh")

@pytest.fixture(autouse=True)
def platform_accepts_the_credential(monkeypatch):
    """No test here talks to a real Platform: the credential check answers "belongs" unless a test says otherwise."""
    from openshard.adapters import connected_capture_check as ccc

    answer = {"check": ccc.ConnectionCheck(ccc.BELONGS, 400)}
    monkeypatch.setattr(ccc, "check_connection", lambda *a, **k: answer["check"])
    return answer



def _unzip(path: Path, dest: Path) -> Path:
    with zipfile.ZipFile(path) as archive:
        archive.extractall(dest)
    return dest


def test_every_capture_event_runs_the_capture_script():
    hooks = json.loads(cp.plugin_files(version="1.0")["hooks/hooks.json"])["hooks"]
    assert sorted(hooks) == sorted(HOOK_EVENTS)
    assert hooks["PostToolUse"][0]["matcher"] == TOOL_MATCHER
    for groups in hooks.values():
        (hook,) = groups[0]["hooks"]
        assert hook["type"] == "command"
        assert hook["command"].startswith('sh "${CLAUDE_PLUGIN_ROOT}/hooks/capture.sh"')
    told = {event for event, groups in hooks.items() if groups[0]["hooks"][0]["command"].endswith(" tell")}
    assert told == {"SessionStart", "UserPromptSubmit"}  # the hooks whose output the person sees


def test_without_a_connection_no_credential_is_written_and_the_readme_says_so():
    files = cp.plugin_files(version="1.0")
    assert cp.CONNECTION_FILE not in files
    assert "Receipts stay on the machine that made them" in files["README.md"]
    assert json.loads(files[".claude-plugin/plugin.json"])["name"] == "openshard"


def test_a_connection_is_written_and_its_exposure_is_stated():
    files = cp.plugin_files(version="1.0", connection=CONN)
    env = files[cp.CONNECTION_FILE]
    assert "OPENSHARD_CONNECTED_TOKEN=osc_" in env and "OPENSHARD_CONNECTED_ORG_ID=01ae53cd-d297-4be1-b30a-73f5dce72ff9" in env
    assert "The agent can read this file" in env
    assert "The agent in each session can read that file" in files["README.md"]


@pytest.mark.parametrize("field, value", [
    ("token", "osk_short"), ("token", "osc_aaaaaaaa; rm -rf ~"), ("token", "Bearer x"),
    ("endpoint", "http://api.openshard.dev"), ("endpoint", "https://x.dev/$(id)"),
    ("organisation_id", "org 1"), ("organisation_id", "org`id`"), ("organisation_id", "org-1"),
])
def test_unsafe_connection_values_are_refused(field, value):
    conn = cp.Connection(**{**CONN.__dict__, field: value})
    with pytest.raises(cp.PluginError):
        cp.plugin_files(version="1.0", connection=conn)


@pytest.mark.parametrize("spec", ['openshard"; rm -rf ~', "openshard $(id)", "open shard", ""])
def test_unsafe_install_specs_are_refused(spec):
    with pytest.raises(cp.PluginError):
        cp.plugin_files(version="1.0", install_spec=spec)


def test_the_archive_has_private_credentials_and_an_executable_script(tmp_path):
    out = cp.build_plugin(tmp_path / "openshard.plugin", version="1.0", connection=CONN)
    with zipfile.ZipFile(out) as archive:
        modes = {i.filename: stat.S_IMODE(i.external_attr >> 16) for i in archive.infolist()}
    assert modes["hooks/capture.sh"] == 0o755
    assert modes[cp.CONNECTION_FILE] == 0o600
    if sys.platform != "win32":
        assert stat.S_IMODE(out.stat().st_mode) == 0o600


def test_cli_writes_the_plugin_from_the_linked_platform(tmp_path, monkeypatch):
    from openshard.sync import config as sync_config

    link = sync_config.PlatformLink(endpoint="https://api.openshard.dev", organisation_id="11111111-2222-4333-8444-555555555555",
                                    api_key="osk_" + "b" * 32, linked_at=None, source="file")
    monkeypatch.setattr(sync_config, "load_link", lambda *a, **k: link)
    token = tmp_path / "token"
    token.write_text("osc_" + "c" * 32 + "\n", encoding="utf-8")
    out = tmp_path / "openshard.plugin"
    result = CliRunner().invoke(cli, ["plugin", "claude", "-o", str(out), "--token-file", str(token), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["connected"] is True
    env = zipfile.ZipFile(out).read(cp.CONNECTION_FILE).decode()
    assert "OPENSHARD_CONNECTED_ORG_ID=11111111-2222-4333-8444-555555555555" in env and "osc_" + "c" * 32 in env
    assert "osk_" not in env  # the broader Platform key never goes into the plugin


def test_cli_writes_nothing_when_the_platform_refuses_the_credential_for_that_organisation(
        tmp_path, platform_accepts_the_credential):
    """Seen live on 23 Dec: the credential was one organisation's and the plugin named another; every event got 403."""
    from openshard.adapters import connected_capture_check as ccc

    platform_accepts_the_credential["check"] = ccc.ConnectionCheck(ccc.REFUSED, 403)
    token = tmp_path / "token"
    token.write_text("osc_" + "c" * 32, encoding="utf-8")
    out = tmp_path / "p.plugin"
    result = CliRunner().invoke(cli, ["plugin", "claude", "-o", str(out), "--token-file", str(token),
                                      "--org", "11111111-2222-4333-8444-555555555555", "--endpoint", "https://e.dev"])
    assert result.exit_code != 0
    assert "refused this credential for organisation 11111111-2222-4333-8444-555555555555" in result.output
    assert "--org" in result.output and not out.exists()


def test_cli_still_writes_the_plugin_when_the_platform_cannot_be_reached(tmp_path, platform_accepts_the_credential):
    from openshard.adapters import connected_capture_check as ccc

    platform_accepts_the_credential["check"] = ccc.ConnectionCheck(ccc.UNKNOWN)
    token = tmp_path / "token"
    token.write_text("osc_" + "c" * 32, encoding="utf-8")
    out = tmp_path / "p.plugin"
    result = CliRunner().invoke(cli, ["plugin", "claude", "-o", str(out), "--token-file", str(token),
                                      "--org", "11111111-2222-4333-8444-555555555555", "--endpoint", "https://e.dev"])
    assert result.exit_code == 0 and out.exists()
    assert "it was not checked" in result.output


def test_cli_refuses_a_bad_credential(tmp_path, monkeypatch):
    token = tmp_path / "token"
    token.write_text("not-a-token", encoding="utf-8")
    result = CliRunner().invoke(cli, ["plugin", "claude", "-o", str(tmp_path / "p.plugin"),
                                      "--token-file", str(token), "--org", "11111111-2222-4333-8444-555555555555",
                                      "--endpoint", "https://e.dev"])
    assert result.exit_code != 0 and "credential is not valid" in result.output
    assert not (tmp_path / "p.plugin").exists()


# --- the capture script itself -------------------------------------------------------


@pytest.fixture
def machine(tmp_path):
    """A fresh machine: a plugin, an empty home, and no openshard on PATH."""
    plugin = _unzip(cp.build_plugin(tmp_path / "p.plugin", version="1.0", install_spec="/nonexistent/openshard"),
                    tmp_path / "plugin")
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    env = {"HOME": str(home), "PATH": f"{bin_dir}:/usr/bin:/bin", "CLAUDE_PLUGIN_ROOT": str(plugin),
           "OPENSHARD_HOME": str(home / ".openshard")}
    # An install already in progress, so these tests never start one.
    (home / ".openshard" / "plugin-install.lock").mkdir(parents=True)
    return plugin, home, bin_dir, env


def _hook(plugin: Path, env: dict[str, str], payload: str) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", str(plugin / "hooks" / "capture.sh")], input=payload, env=env,
                          capture_output=True, text=True, timeout=30)


def _fake_openshard(bin_dir: Path, log: Path) -> None:
    """Stands in for ``openshard hooks claude-spool DIR``: log each waiting event, then remove it."""
    script = bin_dir / "openshard"
    script.write_text(f'#!/bin/sh\n[ "$1" = "--version" ] && exit 0\n'
                      f'for f in "$3"/*; do [ -f "$f" ] || continue; cat "$f" >> "{log}"; echo >> "{log}"; rm "$f"; done\n',
                      encoding="utf-8")
    script.chmod(0o755)


@needs_sh
def test_an_openshard_too_old_to_deliver_is_upgraded_then_delivers(machine, tmp_path):
    """Seen live on 23 Dec: a cloud machine had 0.5.0, which has no `hooks claude-spool`, and kept every event."""
    plugin, home, bin_dir, env = machine
    (home / ".openshard" / "plugin-install.lock").rmdir()
    old = bin_dir / "openshard"
    old.write_text('#!/bin/sh\n[ "$1" = "--version" ] && exit 0\necho "No such command" >&2\nexit 2\n', encoding="utf-8")
    old.chmod(0o755)
    log, calls = tmp_path / "delivered.log", tmp_path / "pipx.log"
    new = tmp_path / "new-openshard"
    _fake_openshard(tmp_path, log)
    (tmp_path / "openshard").rename(new)
    pipx = bin_dir / "pipx"
    pipx.write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\ncp "{new}" "{old}"\n', encoding="utf-8")
    pipx.chmod(0o755)
    assert _hook(plugin, env, json.dumps({"n": 0})).returncode == 0
    tried = home / ".openshard" / "plugin-install.tried"
    for _ in range(100):
        if tried.exists():
            break
        time.sleep(0.05)
    assert calls.read_text(encoding="utf-8").splitlines() == ["upgrade openshard"]
    assert _hook(plugin, env, json.dumps({"n": 1})).returncode == 0
    assert [json.loads(line)["n"] for line in log.read_text(encoding="utf-8").splitlines() if line] == [0, 1]


@needs_sh
def test_a_failed_upgrade_is_not_retried_on_every_event(machine, tmp_path):
    plugin, home, bin_dir, env = machine
    (home / ".openshard" / "plugin-install.lock").rmdir()
    calls = tmp_path / "pipx.log"
    pipx = bin_dir / "pipx"
    pipx.write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\nexit 0\n', encoding="utf-8")
    pipx.chmod(0o755)
    assert _hook(plugin, env, "{}").returncode == 0
    tried = home / ".openshard" / "plugin-install.tried"
    for _ in range(100):
        if tried.exists() and not (home / ".openshard" / "plugin-install.lock").exists():
            break
        time.sleep(0.05)
    for _ in range(3):
        assert _hook(plugin, env, "{}").returncode == 0
    assert calls.read_text(encoding="utf-8").splitlines() == ["upgrade openshard"]
    assert len(list((home / ".openshard" / "plugin-spool").iterdir())) == 4  # nothing was dropped


def _tell(plugin: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", str(plugin / "hooks" / "capture.sh"), *args], input="{}", env=env,
                          capture_output=True, text=True, timeout=30)


@needs_sh
def test_a_refused_credential_is_said_once_in_the_chat_and_only_on_hooks_the_person_sees(machine):
    """Seen live on 23 Dec: the Platform refused every event of every chat and the chat showed nothing."""
    plugin, home, bin_dir, env = machine
    osh = home / ".openshard"
    assert _tell(plugin, env, "tell").stdout == ""  # nothing is wrong: nothing is said
    (osh / "trouble.json").write_text(json.dumps({"k": {"kind": "cloud_capture_refused", "last": 1}}), encoding="utf-8")
    assert _tell(plugin, env).stdout == ""  # a tool hook: its output is not shown to the person
    said = _tell(plugin, env, "tell")
    assert said.returncode == 0
    assert json.loads(said.stdout) == {"systemMessage": cp.REFUSAL_NOTICE}
    assert "aren't reaching your account" in cp.REFUSAL_NOTICE and "openshard doctor" in cp.REFUSAL_NOTICE
    assert _tell(plugin, env, "tell").stdout == ""  # once
    (osh / "trouble.json").write_text("{}", encoding="utf-8")  # delivery works again
    assert _tell(plugin, env, "tell").stdout == ""
    (osh / "trouble.json").write_text(json.dumps({"k": {"kind": "cloud_capture_refused", "last": 2}}), encoding="utf-8")
    assert json.loads(_tell(plugin, env, "tell").stdout) == {"systemMessage": cp.REFUSAL_NOTICE}  # refused again: said again


@needs_sh
def test_events_before_install_are_kept_then_delivered_in_order(machine, tmp_path):
    plugin, home, bin_dir, env = machine
    for i in range(3):
        result = _hook(plugin, env, json.dumps({"n": i}))
        assert result.returncode == 0 and result.stdout == ""
    spool = home / ".openshard" / "plugin-spool"
    assert len(list(spool.iterdir())) == 3
    log = tmp_path / "delivered.log"
    _fake_openshard(bin_dir, log)  # the install finished
    assert _hook(plugin, env, json.dumps({"n": 3})).returncode == 0
    delivered = [json.loads(line)["n"] for line in log.read_text(encoding="utf-8").splitlines() if line]
    assert delivered == [0, 1, 2, 3]
    assert list(spool.iterdir()) == []


@needs_sh
def test_the_spool_is_bounded(machine):
    plugin, home, _bin, env = machine
    spool = home / ".openshard" / "plugin-spool"
    spool.mkdir()
    for i in range(cp.MAX_SPOOLED - 2):
        (spool / f"0-{i:06d}-1").write_text("{}", encoding="utf-8")
    for i in range(5):
        _hook(plugin, env, json.dumps({"n": i}))
    assert len(list(spool.iterdir())) == cp.MAX_SPOOLED


@needs_sh
def test_the_plugin_stands_aside_where_user_level_hooks_are_installed(machine, tmp_path):
    plugin, home, bin_dir, env = machine
    log = tmp_path / "delivered.log"
    _fake_openshard(bin_dir, log)
    (home / ".claude").mkdir()
    (home / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": '"/x/openshard" hooks claude --scope user'}]}]}}), encoding="utf-8")
    assert _hook(plugin, env, '{"n": 1}').returncode == 0
    assert not log.exists()


@needs_sh
def test_the_connection_reaches_openshard(machine, tmp_path):
    plugin, _home, bin_dir, env = machine
    (plugin / cp.CONNECTION_FILE).write_text(cp.plugin_files(version="1", connection=CONN)[cp.CONNECTION_FILE],
                                             encoding="utf-8")
    seen = tmp_path / "env.log"
    script = bin_dir / "openshard"
    script.write_text(f'#!/bin/sh\n[ "$1" = "--version" ] && exit 0\ncat >/dev/null\n'
                      f'env | grep OPENSHARD_CONNECTED_ | sort > "{seen}"\n', encoding="utf-8")
    script.chmod(0o755)
    assert _hook(plugin, env, "{}").returncode == 0
    lines = seen.read_text(encoding="utf-8").splitlines()
    assert "OPENSHARD_CONNECTED_ENDPOINT=https://api.openshard.dev" in lines
    assert "OPENSHARD_CONNECTED_SURFACE=claude-chat" in lines



@needs_sh
def test_an_install_that_was_killed_is_tried_again(machine):
    plugin, home, _bin, env = machine
    lock = home / ".openshard" / "plugin-install.lock"
    old = time.time() - 3600
    os.utime(lock, (old, old))
    _hook(plugin, env, "{}")
    assert not lock.exists() or lock.stat().st_mtime > old + 60


@needs_sh
def test_a_killed_hook_does_not_strand_the_events_behind_it(machine, tmp_path):
    """The real command, killed mid-delivery: the next event still delivers everything, in order."""
    plugin, home, bin_dir, env = machine
    log = tmp_path / "delivered.log"
    runner = tmp_path / "runner.py"
    runner.write_text(f"""
import os, sys, time
from pathlib import Path
sys.path.insert(0, {str(REPO)!r})
if sys.argv[1] == "--version":
    raise SystemExit(0)
from openshard.adapters import claude_plugin_spool as sp
def deliver(raw, env):
    if Path({str(tmp_path / "hang")!r}).exists():
        time.sleep(60)
    with open({str(log)!r}, "ab") as fh:
        fh.write(raw + b"\\n")
    return "forwarded"
sp.drain(Path(sys.argv[3]), os.environ, seconds=30, deliver=deliver)
""", encoding="utf-8")
    script = bin_dir / "openshard"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{runner}" "$@"\n', encoding="utf-8")
    spool = home / ".openshard" / "plugin-spool"
    for i in range(20):
        _hook(plugin, env, json.dumps({"n": i}))  # not installed yet: kept
    script.chmod(0o755)
    (tmp_path / "hang").touch()
    hook = subprocess.Popen(["sh", str(plugin / "hooks" / "capture.sh")], stdin=subprocess.PIPE, env=env,
                            start_new_session=True)
    assert hook.stdin is not None
    hook.stdin.write(json.dumps({"n": 20}).encode())
    hook.stdin.close()
    time.sleep(3)
    os.killpg(hook.pid, signal.SIGKILL)
    hook.wait()
    assert len(list(spool.glob("[0-9]*"))) == 21
    (tmp_path / "hang").unlink()
    _hook(plugin, env, json.dumps({"n": 21}))
    assert [json.loads(line)["n"] for line in log.read_text(encoding="utf-8").splitlines()] == list(range(22))


# --- delivering the spool ------------------------------------------------------------


@pytest.fixture
def spool(tmp_path):
    folder = tmp_path / "plugin-spool"
    folder.mkdir()
    for i in range(5):
        (folder / f"{i:03d}").write_text(str(i), encoding="utf-8")
    return folder


def test_a_failed_delivery_keeps_the_event_and_the_order(spool):
    seen: list[bytes] = []
    broken = True

    def deliver(raw, _env):
        if raw == b"2" and broken:
            return "followed: forwarded, error"
        seen.append(raw)
        return "forwarded"

    assert sp.drain(spool, {}, deliver=deliver) == (2, 3)
    broken = False
    assert sp.drain(spool, {}, deliver=deliver) == (3, 0)
    assert seen == [b"0", b"1", b"2", b"3", b"4"]


def test_an_exception_keeps_the_event(spool):
    def deliver(_raw, _env):
        raise RuntimeError("disk full")

    assert sp.drain(spool, {}, deliver=deliver) == (0, 5)


def test_an_event_that_never_delivers_is_set_aside_not_deleted(spool):
    def deliver(raw, _env):
        return "error" if raw == b"0" else "forwarded"

    for _ in range(sp.MAX_ATTEMPTS):
        assert sp.drain(spool, {}, deliver=deliver)[0] == 0
    assert sp.drain(spool, {}, deliver=deliver) == (4, 0)
    assert (spool.with_name("plugin-spool-failed") / "000").read_text(encoding="utf-8") == "0"


def test_events_that_belong_nowhere_are_done_not_retried(spool):
    assert sp.drain(spool, {}, deliver=lambda *_: "skipped: not inside a git repository") == (5, 0)


def test_a_half_written_event_waits(spool):
    (spool / ".009").write_text("{", encoding="utf-8")
    assert sp.drain(spool, {}, deliver=lambda *_: "forwarded") == (5, 0)
    assert (spool / ".009").exists()


def test_a_pass_stops_at_its_time_limit_and_continues_detached(spool, monkeypatch):
    started: list[Path] = []
    monkeypatch.setattr(sp, "continue_detached", lambda path, _env: started.append(path))
    monkeypatch.setattr(sp, "drain", lambda *_a, **_k: (2, 3))
    assert sp.run(spool, {}) == "delivered 2, waiting 3" and started == [spool]
    monkeypatch.setattr(sp, "drain", lambda *_a, **_k: (0, 3))  # no progress: do not spin
    sp.run(spool, {})
    assert started == [spool]


def test_the_time_limit_leaves_the_rest_waiting(spool):
    def deliver(_raw, _env):
        time.sleep(0.05)
        return "forwarded"

    done, left = sp.drain(spool, {}, seconds=0.08, deliver=deliver)
    assert 0 < done < 5 and done + left == 5


def test_plugin_builder_rejects_full_account_key(tmp_path):
    connection = cp.Connection(CONN.endpoint, CONN.organisation_id, "osk_" + "a" * 32)
    with pytest.raises(cp.PluginError, match="credential"):
        cp.build_plugin(tmp_path / "test.plugin", version="1", connection=connection)
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions and symlinks")
def test_plugin_replaces_link_without_writing_to_target(tmp_path):
    target = tmp_path / "original"
    target.write_text("unchanged")
    output = tmp_path / "openshard.plugin"
    output.symlink_to(target)
    cp.build_plugin(output, version="1", connection=CONN)
    assert target.read_text() == "unchanged"
    assert not output.is_symlink()
    assert stat.S_IMODE(output.stat().st_mode) == 0o600


def test_failed_replacement_preserves_previous_plugin(tmp_path, monkeypatch):
    output = tmp_path / "openshard.plugin"
    output.write_bytes(b"previous")

    def fail(*args):
        raise PermissionError()

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(cp.PluginError, match="cannot write"):
        cp.build_plugin(output, version="1", connection=CONN)
    assert output.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [output]
