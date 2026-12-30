"""Install once, capture every repository: Claude Code hooks in the user's own settings."""

from __future__ import annotations

import io
import json
import ntpath
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from openshard.adapters import claude_user_hooks as uh
from openshard.adapters.claude_hooks_install import HOOK_EVENTS
from openshard.cli.main import cli
from tests.capture_fixtures import _sealed, next_second

EXE = "/opt/tools/bin/openshard"


def _git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    return path


def _settings(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _payload(event: str, cwd: Path, **extra: object) -> bytes:
    return json.dumps({"hook_event_name": event, "session_id": "s-1", "cwd": str(cwd), **extra}).encode()


def _no_openshard_on_path(tmp_path: Path) -> dict[str, str]:
    """An environment in which a repository's command hooks cannot find ``openshard``."""
    return {"PATH": str(tmp_path / "empty-bin"), "HOME": str(tmp_path / "nohome")}


# --- install / uninstall ------------------------------------------------------


def test_install_adds_every_capture_event_as_a_command_hook(tmp_path):
    path = tmp_path / "settings.json"
    result = uh.install_user_hooks(settings_path=path, executable=EXE)
    assert result.status == "installed"
    hooks = _settings(path)["hooks"]
    assert sorted(hooks) == sorted(HOOK_EVENTS)
    for event in HOOK_EVENTS:
        (entry,) = [h for g in hooks[event] for h in g["hooks"]]
        assert entry == {"type": "command", "command": f'"{EXE}" hooks claude --scope user',
                         "timeout": entry["timeout"]}
    assert hooks["PostToolUse"][0]["matcher"] == "Edit|Write|MultiEdit|NotebookEdit|Bash|PowerShell|Read"


def test_install_keeps_the_persons_own_settings_and_hooks_and_is_idempotent(tmp_path):
    path = tmp_path / "settings.json"
    own = {"model": "opus", "hooks": {"PostToolUse": [{"matcher": "Bash",
                                                        "hooks": [{"type": "command", "command": "echo mine"}]}]}}
    path.write_text(json.dumps(own), encoding="utf-8")
    uh.install_user_hooks(settings_path=path, executable=EXE)
    after = _settings(path)
    assert after["model"] == "opus"
    assert {"type": "command", "command": "echo mine"} in [h for g in after["hooks"]["PostToolUse"] for h in g["hooks"]]
    again = uh.install_user_hooks(settings_path=path, executable=EXE)
    assert again.status == "already_installed"
    assert _settings(path) == after


def test_a_new_executable_path_replaces_the_entry_instead_of_adding_one(tmp_path):
    path = tmp_path / "settings.json"
    uh.install_user_hooks(settings_path=path, executable=EXE)
    result = uh.install_user_hooks(settings_path=path, executable="/new/place/openshard")
    assert result.status == "updated"
    stop = [h for g in _settings(path)["hooks"]["Stop"] for h in g["hooks"]]
    assert stop == [{"type": "command", "command": '"/new/place/openshard" hooks claude --scope user', "timeout": 5}]


def test_uninstall_restores_the_file_exactly(tmp_path):
    path = tmp_path / "settings.json"
    own = {"model": "opus", "hooks": {"PostToolUse": [{"matcher": "Bash",
                                                        "hooks": [{"type": "command", "command": "echo mine"}]}]}}
    path.write_text(json.dumps(own), encoding="utf-8")
    uh.install_user_hooks(settings_path=path, executable=EXE)
    assert uh.uninstall_user_hooks(settings_path=path).status == "removed"
    assert _settings(path) == own
    assert uh.uninstall_user_hooks(settings_path=path).status == "not_installed"


def test_uninstall_of_hooks_into_an_empty_file_leaves_no_hooks_key(tmp_path):
    path = tmp_path / "settings.json"
    uh.install_user_hooks(settings_path=path, executable=EXE)
    uh.uninstall_user_hooks(settings_path=path)
    assert _settings(path) == {}


def test_invalid_settings_are_never_overwritten(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{ not json", encoding="utf-8")
    result = uh.install_user_hooks(settings_path=path, executable=EXE)
    assert result.status == "error"
    assert path.read_text(encoding="utf-8") == "{ not json"


def test_settings_path_honours_claude_config_dir(tmp_path):
    assert uh.user_settings_path({"CLAUDE_CONFIG_DIR": str(tmp_path)}) == tmp_path / "settings.json"
    assert uh.user_settings_path({}) == Path.home() / ".claude" / "settings.json"


# --- which events are delivered ----------------------------------------------------


def test_an_unset_up_repository_is_delivered(tmp_path):
    repo = _git_repo(tmp_path / "alpha")
    assert uh.user_scope_skip_reason(_payload("SessionStart", repo), {"CLAUDE_PROJECT_DIR": str(repo)}) is None


def test_a_subdirectory_of_a_repository_is_delivered(tmp_path):
    repo = _git_repo(tmp_path / "alpha")
    (repo / "src").mkdir()
    assert uh.user_scope_skip_reason(_payload("Stop", repo / "src"), {}) is None


def test_a_folder_that_is_not_a_repository_is_skipped(tmp_path):
    folder = tmp_path / "Downloads"
    folder.mkdir()
    reason = uh.user_scope_skip_reason(_payload("SessionStart", folder), {"CLAUDE_PROJECT_DIR": str(folder)})
    assert reason == "not inside a git repository"


def test_the_home_directory_is_never_captured(tmp_path, monkeypatch):
    home = _git_repo(tmp_path / "home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    reason = uh.user_scope_skip_reason(_payload("SessionStart", home), {"CLAUDE_PROJECT_DIR": str(home)})
    assert reason == "the home directory is never captured"


def test_malformed_payload_is_skipped():
    assert uh.user_scope_skip_reason(b"not json", {}) == "empty or malformed payload"
    assert uh.user_scope_skip_reason(b"", {}) == "empty or malformed payload"


def test_a_repository_with_local_http_hooks_captures_through_them(tmp_path):
    repo = _git_repo(tmp_path / "alpha")
    local = repo / ".claude" / "settings.local.json"
    local.parent.mkdir()
    local.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "http", "url": "http://127.0.0.1:47811/hooks/claude"}]}]}}), encoding="utf-8")
    reason = uh.user_scope_skip_reason(_payload("Stop", repo), _no_openshard_on_path(tmp_path))
    assert reason == "this repository has its own Openshard hooks"


def _commit_repo_hooks(repo: Path) -> None:
    from openshard.adapters.repo_setup import run_repo_setup

    assert run_repo_setup(repo, ["claude"]).ok


def test_committed_repo_hooks_that_can_run_are_used_instead(tmp_path):
    repo = _git_repo(tmp_path / "alpha")
    _commit_repo_hooks(repo)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # shutil.which uses PATHEXT on Windows. Only discovery is under test.
    exe = bin_dir / ("openshard.exe" if os.name == "nt" else "openshard")
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    env = {"PATH": str(bin_dir), "HOME": str(tmp_path / "nohome"), "CLAUDE_PROJECT_DIR": str(repo)}
    assert uh.user_scope_skip_reason(_payload("Stop", repo), env) == "this repository has its own Openshard hooks"


def test_committed_repo_hooks_that_cannot_find_openshard_do_not_silence_capture(tmp_path):
    """Their shell finds no ``openshard`` and records nothing, so the user-level hook must deliver."""
    repo = _git_repo(tmp_path / "alpha")
    _commit_repo_hooks(repo)
    env = {**_no_openshard_on_path(tmp_path), "CLAUDE_PROJECT_DIR": str(repo)}
    assert uh.user_scope_skip_reason(_payload("Stop", repo), env) is None


def _local_http_hooks(folder: Path) -> None:
    path = folder / ".claude" / "settings.local.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "http", "url": "http://127.0.0.1:47811/hooks/claude"}]}]}}), encoding="utf-8")


def _openshard_on_path(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / ("openshard.exe" if os.name == "nt" else "openshard")
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    return {"PATH": str(bin_dir), "HOME": str(tmp_path / "nohome")}


def _agent(version: str) -> str:
    return f"claude-code_{version.replace('.', '-')}_harness"


@pytest.mark.parametrize("version", ["2.1.210", "2.1.358"])
def test_a_session_started_in_a_subfolder_is_not_left_to_committed_hooks_it_never_loads(tmp_path, version):
    """Claude Code started in ``repo/src`` does not read ``repo/.claude/settings.json``, so nothing recorded it."""
    repo = _git_repo(tmp_path / "alpha")
    _commit_repo_hooks(repo)
    (repo / "src").mkdir()
    env = {**_openshard_on_path(tmp_path), "AI_AGENT": _agent(version)}
    at_root = {**env, "CLAUDE_PROJECT_DIR": str(repo)}
    in_subfolder = {**env, "CLAUDE_PROJECT_DIR": str(repo / "src")}
    assert uh.user_scope_skip_reason(_payload("Stop", repo), at_root) == "this repository has its own Openshard hooks"
    assert uh.user_scope_skip_reason(_payload("Stop", repo / "src"), in_subfolder) is None
    # The session moving into a subfolder later changes nothing: its hooks were loaded at the root.
    assert uh.user_scope_skip_reason(_payload("Stop", repo / "src"), at_root) == "this repository has its own Openshard hooks"


@pytest.mark.parametrize(("agent", "loaded"), [
    (_agent("2.1.210"), False), (_agent("2.1.211"), True), (_agent("2.2.0"), True), ("", True)])
@pytest.mark.parametrize("place", ["subfolder", "worktree"])
def test_the_main_checkouts_local_hooks_count_where_claude_code_loads_them(tmp_path, place, agent, loaded):
    repo = _git_repo(tmp_path / "alpha")
    _local_http_hooks(repo)
    start = repo / "src"
    if place == "subfolder":
        start.mkdir()
    else:
        start = tmp_path / "alpha-wt"
        git = ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "Start"], cwd=repo, check=True)
        subprocess.run([*git, "worktree", "add", "-q", str(start), "-b", "wt"], cwd=repo, check=True)
    env = {**_no_openshard_on_path(tmp_path), "CLAUDE_PROJECT_DIR": str(start), "AI_AGENT": agent}
    reason = uh.user_scope_skip_reason(_payload("Stop", start), env)
    assert reason == ("this repository has its own Openshard hooks" if loaded else None)


@pytest.mark.parametrize(("value", "skipped"), [
    ("1", True), (" TRUE ", True), ("on", True), ("yes", True),
    ("0", False), ("", False), ("no", False), ("2", False),
])
def test_repo_hooks_do_not_count_when_claude_code_trusts_no_folder(tmp_path, value, skipped):
    """Every value tried on Claude Code 2.1.358: these four skip the repository's hooks, the rest run them."""
    repo = _git_repo(tmp_path / "alpha")
    _local_http_hooks(repo)
    env = {**_openshard_on_path(tmp_path), "CLAUDE_PROJECT_DIR": str(repo), "CLAUDE_CODE_IGNORE_PERSISTED_TRUST": value}
    reason = uh.user_scope_skip_reason(_payload("Stop", repo), env)
    assert reason == (None if skipped else "this repository has its own Openshard hooks")


@pytest.mark.parametrize(("marker", "agent", "local", "stands_aside"), [
    ("1", _agent("2.1.358"), True, True),
    ("1", _agent("2.1.210"), True, False),  # this version never runs the main checkout's hooks there
    ("1", _agent("2.1.358"), False, False),
    (None, _agent("2.1.358"), True, False),  # not the committed hook
])
def test_a_committed_hook_in_a_worktree_leaves_events_to_the_main_checkouts_hooks(
    tmp_path, marker, agent, local, stands_aside
):
    repo = _git_repo(tmp_path / "alpha")
    if local:
        _local_http_hooks(repo)
    git = ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "Start"], cwd=repo, check=True)
    subprocess.run([*git, "worktree", "add", "-q", str(tmp_path / "wt"), "-b", "wt"], cwd=repo, check=True)
    env = {"AI_AGENT": agent, "CLAUDE_PROJECT_DIR": str(tmp_path / "wt"), **({"OPENSHARD_REPO_HOOK": marker} if marker else {})}
    assert uh.main_checkout_delivers(env) is stands_aside
    assert uh.main_checkout_delivers({**env, "CLAUDE_PROJECT_DIR": str(repo)}) is False


def test_the_users_own_level_hook_in_a_project_file_is_not_mistaken_for_repo_hooks(tmp_path):
    repo = _git_repo(tmp_path / "alpha")
    uh.install_user_hooks(settings_path=repo / ".claude" / "settings.json", executable=EXE)
    assert uh.project_has_openshard_hooks(repo, _no_openshard_on_path(tmp_path)) is False


# --- end to end through the real capture path ------------------------------------


def _run_session(start: Path, edited: Path, env: dict[str, str]) -> list[str]:
    outcomes = []
    for event, extra in (
        ("SessionStart", {"source": "startup"}),
        ("UserPromptSubmit", {"prompt": f"task in {start.name}"}),
        ("PostToolUse", {"tool_name": "Edit", "tool_input": {"file_path": str(edited)},
                         "tool_response": {"success": True}}),
        ("Stop", {}),
        ("SessionEnd", {"reason": "exit"}),
    ):
        if event == "PostToolUse" and edited.parent.is_dir():
            edited.write_text("changed\n", encoding="utf-8")
        outcomes.append(uh.run_user_scope_hook(io.BytesIO(_payload(event, start, **extra)), env=env))
    return outcomes


def _receipt_tasks(repo: Path) -> list[str]:
    runs = repo / ".openshard" / "runs.jsonl"
    if not runs.exists():
        return []
    return [json.loads(line).get("task") for line in runs.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.mark.parametrize("name", ["alpha", "beta"])
def test_every_unset_up_repository_gets_its_own_receipt(tmp_path, monkeypatch, name):
    import os

    repo = _git_repo(tmp_path / "code" / name)
    (repo / "m.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.chdir(repo)
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(repo)}
    outcomes = _run_session(repo, repo / "m.py", env)
    assert not any(o.startswith("skipped") for o in outcomes), outcomes
    assert _receipt_tasks(repo) == [f"task in {name}"]


def test_a_session_that_never_works_in_a_repository_writes_nothing_anywhere(tmp_path):
    import os

    parent = tmp_path / "code"
    alpha = _git_repo(parent / "alpha")
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(parent)}
    outcomes = _run_session(parent, parent / "notes" / "m.py", env)
    assert all(o.startswith("skipped") for o in outcomes), outcomes
    assert not (parent / ".openshard").exists()
    assert not (alpha / ".openshard").exists()
    assert not list((Path(os.environ["OPENSHARD_HOME"]) / uh.FOLLOW_DIRNAME).glob("*.json"))


# --- sessions that move ------------------------------------------------------------


def _event(event: str, cwd: Path, session: str = "s-move", **extra: object) -> bytes:
    return json.dumps({"hook_event_name": event, "session_id": session, "cwd": str(cwd), **extra}).encode()


def _move(env: dict[str, str], *events: bytes) -> list[str]:
    return [uh.run_user_scope_hook(io.BytesIO(e), env=env) for e in events]


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    """A session started in a folder that is no repository (a cloud chat's scratch folder, a home folder)."""
    import os

    folder = tmp_path / "scratch"
    folder.mkdir()
    monkeypatch.chdir(folder)
    return folder, {**os.environ, "CLAUDE_PROJECT_DIR": str(folder)}


def test_a_session_started_outside_follows_an_edit_into_a_repository(tmp_path, scratch):
    folder, env = scratch
    alpha = _git_repo(tmp_path / "code" / "alpha")
    beta = _git_repo(tmp_path / "code" / "beta")
    (alpha / "m.py").write_text("changed\n", encoding="utf-8")
    outcomes = _move(
        env,
        _event("SessionStart", folder, source="startup"),
        _event("UserPromptSubmit", folder, prompt="fix alpha"),
        _event("PostToolUse", folder, tool_name="Edit", tool_input={"file_path": str(alpha / "m.py")},
               tool_response={"success": True}),
        _event("Stop", folder),
        _event("SessionEnd", folder, reason="exit"),
    )
    assert outcomes[:2] == ["skipped: held until the session works in a repository"] * 2
    assert all(o.startswith("followed") for o in outcomes[2:]), outcomes
    assert _receipt_tasks(alpha) == ["fix alpha"]
    assert not (beta / ".openshard").exists() and not (folder / ".openshard").exists()


def test_a_shell_cd_binds_the_session_and_a_read_does_not(tmp_path, scratch):
    folder, env = scratch
    alpha = _git_repo(tmp_path / "alpha")
    gamma = _git_repo(tmp_path / "gamma")
    (gamma / "r.md").write_text("read me\n", encoding="utf-8")
    (alpha / "n.py").write_text("x = 2\n", encoding="utf-8")
    outcomes = _move(
        env,
        _event("UserPromptSubmit", folder, prompt="run alpha's tests"),
        _event("PostToolUse", folder, tool_name="Read", tool_input={"file_path": str(gamma / "r.md")}),
        _event("PostToolUse", folder, tool_name="Bash",
               tool_input={"command": f'cd "{alpha}" && python -m pytest -q'}, tool_response={"stdout": ""}),
        _event("Stop", folder),
        _event("SessionEnd", folder, reason="exit"),
    )
    assert outcomes[1] == "skipped: not inside a git repository"
    assert _receipt_tasks(alpha) == ["run alpha's tests"]
    assert not (gamma / ".openshard").exists()


def test_a_session_that_works_in_two_repositories_gives_each_its_own_receipt(tmp_path, scratch):
    folder, env = scratch
    alpha, beta = _git_repo(tmp_path / "alpha"), _git_repo(tmp_path / "beta")
    for repo in (alpha, beta):
        (repo / "m.py").write_text("y = 1\n", encoding="utf-8")
    _move(
        env,
        _event("UserPromptSubmit", folder, prompt="change both"),
        _event("PostToolUse", folder, tool_name="Write", tool_input={"file_path": str(alpha / "m.py")},
               tool_response={"success": True}),
        _event("PostToolUse", folder, tool_name="Bash", tool_input={"command": f"git -C {beta} status"},
               tool_response={"stdout": ""}),
        _event("Stop", folder),
        _event("SessionEnd", folder, reason="exit"),
    )
    assert _receipt_tasks(alpha) == ["change both"]
    # Bound after the prompt was already delivered to alpha: beta's Receipt has no prompt of its own.
    assert len(_receipt_tasks(beta)) == 1


def _commit_all(repo: Path, name: str) -> str:
    import subprocess

    (repo / name).write_text(name, encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "add", name], check=True, capture_output=True)
    subprocess.run([*git, "commit", "-q", "-m", name], check=True, capture_output=True)
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True,
                          text=True).stdout.strip()


# --- one chat turn across repositories, through the capture service as a real session goes ---------

CHAT = "chat-0001-two-repositories"


@pytest.fixture
def chat(tmp_path, monkeypatch, service):
    """A Claude chat: started in a scratch folder, its transcript in Claude Code's own folder."""
    folder = tmp_path / "scratch"
    folder.mkdir()
    monkeypatch.chdir(folder)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    transcript = tmp_path / "claude" / "projects" / "-scratch" / f"{CHAT}.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.touch()
    repos = {n: _git_repo(tmp_path / n) for n in ("alpha", "beta")}
    for repo in repos.values():
        _commit_all(repo, "old.py")
    next_second()  # hook and git times are whole seconds: the old commits are before the chat
    env = {**service.env, "CLAUDE_PROJECT_DIR": str(folder)}

    class Chat:
        alpha, beta = repos["alpha"], repos["beta"]
        recorder = service.server.recorder
        sent = 0

        def says(self, output: int) -> None:
            self.sent += 1
            at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
            usage = {"input_tokens": 0, "output_tokens": output, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
            with transcript.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "assistant", "sessionId": CHAT, "timestamp": at, "message": {
                    "id": f"m{self.sent}", "role": "assistant", "model": "claude-opus-5-6", "content": [], "usage": usage}}) + "\n")

        def hook(self, event: str, **extra: object) -> str:
            at = Path(str(extra.pop("cwd", folder)))
            raw = _event(event, at, session=CHAT, transcript_path=str(transcript), **extra)
            return uh.run_user_scope_hook(io.BytesIO(raw), env=env)

        def runs(self, command: str, **extra: object) -> str:
            return self.hook("PostToolUse", tool_name="Bash", tool_input={"command": command}, tool_response={"stdout": ""}, **extra)

        def receipts(self, repo: Path) -> list[dict]:
            path = repo / ".openshard" / "runs.jsonl"
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    return Chat()


def _finished(chat, *repos: Path) -> None:
    """Each repository has its Receipts, all sealed, and the service has nothing left to apply. A repository's
    provisional usage and commits change when its queued ``Stop`` is applied, so a sealed row alone is too early."""
    assert chat.recorder.wait_idle(120)
    assert all((rows := chat.receipts(repo)) and all(_sealed(row) for row in rows) for repo in repos)


def test_a_chat_that_commits_in_two_repositories_is_priced_once_and_links_both_commits(chat):
    """Seen live on 24 Dec. Only the first folder of a command was followed, so a commit made in the
    second had no Receipt; and each repository's Receipt recorded the whole turn's tokens."""
    from openshard.sync.envelope import session_commit_shas

    chat.hook("SessionStart", source="startup")
    chat.hook("UserPromptSubmit", prompt="fix both")
    assert chat.runs(f"cd {chat.alpha} && make") == "followed: " + ", ".join(["forwarded"] * 3)
    chat.says(100)
    made = {repo: _commit_all(repo, "new.py") for repo in (chat.alpha, chat.beta)}
    chat.runs(f"cd {chat.alpha}; git add new.py; git -c user.name=T commit -q -m new.py\n"
              f"cd {chat.beta}; git add new.py; git commit -q -m new.py")
    chat.says(1000)
    assert chat.hook("Stop") == "followed: forwarded"
    _finished(chat, chat.alpha, chat.beta)

    (alpha,), (beta,) = chat.receipts(chat.alpha), chat.receipts(chat.beta)
    assert session_commit_shas(alpha) == [made[chat.alpha]]
    assert session_commit_shas(beta) == [made[chat.beta]]
    assert alpha["task"] == beta["task"] == "fix both"
    assert alpha["completion_tokens"] == 1100 and alpha["estimated_cost"] > 0
    assert beta.get("completion_tokens") is None and beta.get("estimated_cost") is None
    assert beta["capture"]["tokens_not_recorded_reason"] == "workspace_usage_attributed_to_other_repository"


def test_a_chats_later_turn_in_another_repository_is_priced_there_and_only_there(chat):
    chat.hook("SessionStart", source="startup")
    chat.hook("UserPromptSubmit", prompt="start in alpha")
    chat.says(100)
    (chat.alpha / "a.py").write_text("1", encoding="utf-8")
    chat.hook("PostToolUse", tool_name="Write", tool_input={"file_path": str(chat.alpha / "a.py")}, tool_response={})
    chat.hook("Stop")
    _finished(chat, chat.alpha)
    next_second()
    chat.hook("UserPromptSubmit", prompt="now beta")
    chat.says(10)
    (chat.beta / "b.py").write_text("1", encoding="utf-8")
    chat.hook("PostToolUse", tool_name="Write", tool_input={"file_path": str(chat.beta / "b.py")}, tool_response={})
    chat.says(1000)
    chat.hook("Stop")
    _finished(chat, chat.alpha, chat.beta)

    everything = [*chat.receipts(chat.alpha), *chat.receipts(chat.beta)]
    (beta,) = chat.receipts(chat.beta)
    assert beta["task"] == "now beta" and beta["completion_tokens"] == 1010
    assert sum(row.get("completion_tokens") or 0 for row in everything) <= 1110


@pytest.mark.parametrize(("command", "places"), [
    ("cd /a; git commit -m x; cd /b; git commit -m y", ["/a", "/b"]),
    ("cd /a && make\ncd /b && git -c user.name=T commit -qm x", ["/b"]),
    ("cd /a; git status; cd /b; git log", []),
    ("echo 'cd /a'; git commit -m x", []),
    ("(cd /a && git cherry-pick abc)", ["/a"]),
    ("cd /w/a; git commit -m x\ncd ../b && git commit -m y", ["/w/a", "/w/b"]),
])
def test_the_folder_of_each_commit_in_one_command(command, places):
    assert list(uh._commit_parts(command)) == places


@pytest.mark.parametrize("second", ["cd ../beta && git add new.py && git commit -q -m new.py", "git -C ../beta commit -q -m new.py"])
def test_a_commit_in_a_second_folder_named_from_the_first_is_linked_once(chat, second):
    """Seen live on 30 Dec: ``cd openshard; git commit ...; cd ../platform; git commit ...`` was recorded
    twice in the first repository and never in the second, whose Receipt then had no commit."""
    from openshard.sync.envelope import session_commit_shas

    if second.startswith("git -C"):
        second = second.replace("../beta", str(chat.beta))
    chat.hook("SessionStart", source="startup")
    chat.hook("UserPromptSubmit", prompt="fix both")
    made = {repo: _commit_all(repo, "new.py") for repo in (chat.alpha, chat.beta)}
    chat.runs(f"cd {chat.alpha}; git add new.py; git commit -q -m new.py\n{second}", cwd=str(chat.beta))
    chat.says(1000)
    chat.hook("Stop")
    _finished(chat, chat.alpha, chat.beta)
    for repo in (chat.alpha, chat.beta):
        (row,) = chat.receipts(repo)
        assert session_commit_shas(row) == [made[repo]]
        assert len(row["capture"]["git_write_at"]) == 1


def _as_the_shell_writes(path: Path) -> str:
    """*path* as Claude Code's shell names it: ``/c/work`` in Git Bash on Windows, unchanged elsewhere."""
    drive = path.drive.rstrip(":")
    return f"/{drive.lower()}{path.as_posix()[2:]}" if drive else str(path)


@pytest.mark.parametrize("second", ["full", "relative"])
def test_commits_in_two_folders_named_as_the_shell_writes_them_reach_both(chat, second):
    from openshard.sync.envelope import session_commit_shas

    alpha, beta = _as_the_shell_writes(chat.alpha), _as_the_shell_writes(chat.beta)
    chat.hook("SessionStart", source="startup")
    chat.hook("UserPromptSubmit", prompt="fix both")
    made = {repo: _commit_all(repo, "new.py") for repo in (chat.alpha, chat.beta)}
    chat.runs(f"cd {alpha}; git add new.py; git commit -q -m new.py\n"
              f"cd {beta if second == 'full' else '../beta'} && git add new.py && git commit -q -m new.py",
              cwd=str(chat.beta))
    chat.says(1000)
    chat.hook("Stop")
    _finished(chat, chat.alpha, chat.beta)
    for repo in (chat.alpha, chat.beta):
        (row,) = chat.receipts(repo)
        assert session_commit_shas(row) == [made[repo]]
        assert len(row["capture"]["git_write_at"]) == 1


@pytest.mark.parametrize(("command", "places"), [
    ("cd /c/w/a; git commit -m x; cd /c/w/b; git commit -m y", ["/c/w/a", "/c/w/b"]),
    ("cd /c/w/a; git commit -m x; cd ../b; git commit -m y", ["/c/w/a", "/c/w/b"]),
    (r"cd C:\w\a; git commit -m x; cd ..\b; git commit -m y", [r"C:\w\a", "C:/w/b"]),
    (r"cd C:\w\a; git commit -m x; cd D:\b; git commit -m y", [r"C:\w\a", r"D:\b"]),
])
def test_the_folder_of_each_commit_on_windows(monkeypatch, command, places):
    """Windows' own path rules, tried on every system."""
    monkeypatch.setattr(uh, "Path", PureWindowsPath)
    monkeypatch.setattr(uh, "os", SimpleNamespace(path=ntpath))
    assert list(uh._commit_parts(command)) == places


@pytest.mark.parametrize(("system", "path"), [("nt", "C:/w/a"), ("posix", "/c/w/a")])
def test_a_git_bash_path_is_read_as_a_drive_on_windows_only(monkeypatch, system, path):
    from openshard.adapters import claude_capture_routing as routing

    monkeypatch.setattr(routing, "os", SimpleNamespace(name=system))
    assert routing.native_path("/c/w/a") == path


def test_a_command_is_not_counted_twice_when_the_shell_stands_in_another_repository(chat):
    chat.hook("SessionStart", source="startup")
    chat.hook("UserPromptSubmit", prompt="look at both")
    chat.runs(f"cd {chat.alpha} && make", cwd=str(chat.beta))
    chat.says(10)
    chat.hook("Stop")
    assert chat.recorder.wait_idle(120)
    ran = [e for repo in (chat.alpha, chat.beta) for row in chat.receipts(repo) for e in row["events"] if e["event_type"] == "tool.invoked"]
    assert len(ran) == 1


def test_the_home_directory_never_binds_a_session(tmp_path, scratch, monkeypatch):
    folder, env = scratch
    home = _git_repo(tmp_path / "home")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    env = {**env, "HOME": str(home)}
    (home / "x.txt").write_text("1\n", encoding="utf-8")
    outcomes = _move(env, _event("PostToolUse", folder, tool_name="Write",
                                 tool_input={"file_path": str(home / "x.txt")}, tool_response={"success": True}))
    assert outcomes == ["skipped: not inside a git repository"]
    assert not (home / ".openshard").exists()


def test_only_a_few_early_events_are_held(tmp_path, scratch):
    import os

    folder, env = scratch
    for i in range(20):
        uh.run_user_scope_hook(io.BytesIO(_event("UserPromptSubmit", folder, prompt=f"p{i}")), env=env)
    (state,) = (Path(os.environ["OPENSHARD_HOME"]) / uh.FOLLOW_DIRNAME).glob("*.json")
    assert len(json.loads(state.read_text(encoding="utf-8"))["held"]) == 8


@pytest.mark.parametrize(("command", "expected"), [
    ("cd {r} && ls", True), ("cd '{r}'; make", True), ("pushd {r} | cat", True),
    ("echo cd {r}", False), ("ls {r}", False), ("git -C {r} log", True),
])
def test_which_shell_commands_name_a_place(tmp_path, command, expected):
    repo = _git_repo(tmp_path / "r")
    data = {"tool_name": "Bash", "tool_input": {"command": command.format(r=repo)}, "cwd": str(tmp_path)}
    assert (repo.resolve() in uh.work_repos(data)) is expected


# --- CLI ----------------------------------------------------------------------


def test_cli_install_and_uninstall_global(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    runner = CliRunner()
    result = runner.invoke(cli, ["capture", "install", "claude", "--global", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["scope"] == "user" and data["status"] == "installed"
    assert Path(data["settings_path"]) == tmp_path / "claude" / "settings.json"
    assert data["platform_linked"] is False
    result = runner.invoke(cli, ["capture", "uninstall", "claude", "--global", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["status"] == "removed"


def test_cli_install_global_plain_output_says_what_it_does(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    result = CliRunner().invoke(cli, ["capture", "install", "claude", "--global"])
    assert result.exit_code == 0, result.output
    assert "every git repository" in result.output.lower()
    assert "openshard login" in result.output


@pytest.mark.parametrize("args, message", [
    (["capture", "install", "opencode", "--global"], "--global is supported for claude and codex only."),
    (["capture", "uninstall", "cursor", "--global"], "--global is supported for claude and codex only."),
])
def test_cli_global_refuses_unsupported_combinations(tmp_path, monkeypatch, args, message):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    result = CliRunner().invoke(cli, args)
    assert result.exit_code != 0
    assert message in result.output
    assert not (tmp_path / "claude" / "settings.json").exists()


def test_cli_hook_with_user_scope_outside_a_repository_records_nothing(tmp_path, monkeypatch):
    folder = tmp_path / "Downloads"
    folder.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(folder))
    result = CliRunner().invoke(cli, ["hooks", "claude", "--scope", "user"],
                                input=_payload("SessionStart", folder).decode())
    assert result.exit_code == 0
    assert result.output == ""
    assert not (folder / ".openshard").exists()


def test_held_prompts_survive_a_failed_delivery(scratch, tmp_path, monkeypatch):
    """The first edit binds the session; if that delivery fails, the retry still carries the prompt."""
    from openshard.adapters import claude_capture_client as client

    folder, env = scratch[0], scratch[1]
    repo = _git_repo(tmp_path / "work")
    sent: list[str] = []
    failing = True

    def deliver(stream, **_kwargs):
        if failing:
            return "error"
        sent.append(json.loads(stream.read())["hook_event_name"])
        return "forwarded"

    monkeypatch.setattr(client, "run_hook_via_service", deliver)
    edit = _event("PostToolUse", folder, tool_name="Edit", tool_input={"file_path": str(repo / "a.py")})
    _move(env, _event("SessionStart", folder), _event("UserPromptSubmit", folder, prompt="fix it"))
    assert _move(env, edit) == ["followed: error"]
    failing = False
    _move(env, edit)
    assert sent == ["SessionStart", "UserPromptSubmit", "PostToolUse"]
