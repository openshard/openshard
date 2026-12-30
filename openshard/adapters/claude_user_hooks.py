"""Install once, capture every repository: Claude Code hooks in the user's own settings.

``openshard setup`` and ``openshard capture install claude`` write hooks into one
repository, so a repository nobody set up records nothing. Claude Code also
reads hooks from the user's settings (``~/.claude/settings.json``, or
``$CLAUDE_CONFIG_DIR/settings.json``) for every session it starts, wherever it
starts. ``install_user_hooks`` writes Openshard's command hooks there once.

Each event still goes through ``openshard hooks claude`` and the same capture
path as a repository hook: this module decides only *whether* a user-level
event is delivered, never what is recorded. Before delivering, it requires:

* a git repository: the session's project directory (else the payload's
  ``cwd``) must be inside one. A session started in a folder that is not a
  repository (a home folder, a folder holding several repositories, a cloud
  chat's scratch folder) is *followed* instead: see "Sessions that move"
  below. No ``.openshard/`` directory is ever created outside a repository;
* not the home directory: a home directory kept as a git repository is
  refused, exactly as the capture path itself refuses it;
* no repository hooks: a repository with its own Openshard hooks
  (``.claude/settings.json`` from ``openshard setup --repo``, or
  ``.claude/settings.local.json`` from ``openshard setup``) captures through
  those, so the user-level hook stands aside and nothing is recorded twice.
  It stands aside only for hooks this session loads: Claude Code started in a
  subfolder does not read the repository's ``.claude/settings.json``, and one
  that trusts no folder reads no repository hooks at all.

Sessions that move
------------------
A session started outside any repository may still work inside one: it edits
``~/code/alpha/app.py``, or runs ``cd ~/code/alpha && pytest``. Each event's own
evidence names where it worked: the file an edit tool wrote, the directory a
shell command ``cd``-ed into (or ``git -C``), or the payload's ``cwd`` once
that is inside a repository. The first such event *binds* the session to that
repository; later events with no place of their own (a prompt, the end of a
turn, the end of the session) go to every repository the session is bound to,
so each gets its own Receipt. The session start and any prompts that came
before the first binding are held (a few, briefly) and delivered to a
repository when the session first binds to it, in their original order:
they are the session's real events, delivered late, never invented.

Codex sessions are followed by ``codex_follow``, on the same evidence.

A file merely *read* never binds a session: reading a repository is not work
in it. The binding lives in ``~/.openshard/sessions-followed/`` (``OPENSHARD_HOME``
applies) and is deleted
at ``SessionEnd``. A repository's own hooks never fired for such a session
(Claude Code loads project hooks only from the folder the session started
in), so here the user-level hook does not stand aside for them.

Every event goes to the capture service under one project, the session's *home*
(the first repository it reached), and names the repository it worked in. The
service then treats the session like a laptop session that works in several
checkouts (``claude_workspace.WorkspaceRouter``): each gets its Receipt, with
the prompt and the turn's start at their real times, and the turn's tokens and
cost are counted on one of them. Without a service each repository is handled
alone, as before.

Nothing here invents an event, a repository or an agent; a skipped event is
simply not delivered.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from openshard.adapters.claude_hooks_install import (
    HOOK_SPECS,
    SETTINGS_RELPATH,
    TRANSPORT_COMMAND,
    ClaudeHooksInstallResult,
    HookSpec,
    _read_settings,
    _write_settings,
    installed_events,
    is_openshard_hook,
    merge_openshard_hooks,
    remove_openshard_hooks,
)
from openshard.util.git import main_checkout_of

USER_SCOPE_ARGS = "hooks claude --scope user"
_PROJECT_SETTINGS: tuple[Path, ...] = (Path(".claude") / "settings.json", SETTINGS_RELPATH)

# Every capture event, delivered as a command hook: a user-level HTTP hook
# would need a credential valid for every repository, which the capture
# service deliberately never issues (adapters/capture_auth.py).
USER_HOOK_SPECS: tuple[HookSpec, ...] = tuple(
    HookSpec(s.event, s.matcher, s.timeout, TRANSPORT_COMMAND) for s in HOOK_SPECS
)


def user_settings_path(env: Mapping[str, str] | None = None) -> Path:
    """Claude Code's user settings file: ``$CLAUDE_CONFIG_DIR/settings.json``, else ``~/.claude/settings.json``."""
    env = os.environ if env is None else env
    configured = (env.get("CLAUDE_CONFIG_DIR") or "").strip()
    base = Path(configured).expanduser() if configured else Path.home() / ".claude"
    return base / "settings.json"


def _running_openshard() -> str | None:
    """The ``openshard`` program running this process, when it is one. Never raises."""
    try:
        argv0 = Path(sys.argv[0])
        if argv0.name.lower() in ("openshard", "openshard.exe") and argv0.is_file():
            return str(argv0.resolve())
    except (OSError, IndexError):
        return None
    return None


def user_hook_command(executable: str | None = None) -> str:
    """The hook command: this installation's ``openshard`` by absolute path, so PATH at hook time does not matter."""
    exe = executable or shutil.which("openshard") or _running_openshard() or "openshard"
    return f'"{Path(exe).as_posix()}" {USER_SCOPE_ARGS}'


def is_user_hook(hook: object) -> bool:
    """True for a hook entry written by ``install_user_hooks``."""
    if not isinstance(hook, dict) or hook.get("type") != "command":
        return False
    command = hook.get("command")
    return isinstance(command, str) and command.rstrip().endswith(USER_SCOPE_ARGS)


def install_user_hooks(
    *, settings_path: Path | None = None, executable: str | None = None
) -> ClaudeHooksInstallResult:
    """Merge Openshard's user-level hooks into Claude Code's user settings. Never raises.

    Only Openshard's own user-level entries are added or replaced; every other
    hook and setting is left as it was. Safe to re-run.
    """
    path = settings_path or user_settings_path()
    try:
        settings, err = _read_settings(path)
        if err or settings is None:
            return ClaudeHooksInstallResult(status="error", settings_path=path,
                                            message=err or "Could not read Claude Code settings.")
        command = user_hook_command(executable)

        def build(spec: HookSpec, _port: int) -> dict:
            return {"type": "command", "command": command, "timeout": spec.timeout}

        merged, changes = merge_openshard_hooks(settings, specs=USER_HOOK_SPECS, build_entry=build,
                                                is_ours=is_user_hook)
        if all(v == "unchanged" for v in changes.values()):
            return ClaudeHooksInstallResult(status="already_installed", settings_path=path, events=changes,
                                            message="Openshard capture is already on for every repository.")
        _write_settings(path, merged)
        installed = any(v == "added" for v in changes.values()) and not any(
            v == "updated" for v in changes.values())
        return ClaudeHooksInstallResult(
            status="installed" if installed else "updated", settings_path=path, events=changes,
            message="Openshard capture is on for every repository Claude Code works in.",
        )
    except ValueError as exc:
        return ClaudeHooksInstallResult(status="error", settings_path=path,
                                        message=f"Unexpected hooks layout in {path} ({exc}); nothing was changed.")
    except Exception as exc:
        return ClaudeHooksInstallResult(status="error", settings_path=path,
                                        message=f"Failed to write {path}: {type(exc).__name__}")


def uninstall_user_hooks(*, settings_path: Path | None = None) -> ClaudeHooksInstallResult:
    """Remove only Openshard's user-level hooks. Never raises; never touches any ``.openshard/`` history."""
    path = settings_path or user_settings_path()
    try:
        settings, err = _read_settings(path)
        if err or settings is None:
            return ClaudeHooksInstallResult(status="error", settings_path=path,
                                            message=err or "Could not read Claude Code settings.")
        merged, changes = remove_openshard_hooks(settings, specs=USER_HOOK_SPECS, is_ours=is_user_hook)
        if all(v == "absent" for v in changes.values()):
            return ClaudeHooksInstallResult(status="not_installed", settings_path=path, events=changes,
                                            message="Openshard capture was not on for every repository.")
        hooks = merged.get("hooks")
        if isinstance(hooks, dict):
            # Drop only the event lists this removal emptied, then an emptied ``hooks``.
            for event, change in changes.items():
                if change == "removed" and hooks.get(event) == []:
                    del hooks[event]
            if not hooks:
                del merged["hooks"]
        _write_settings(path, merged)
        return ClaudeHooksInstallResult(status="removed", settings_path=path, events=changes,
                                        message="Openshard capture is off for repositories without their own hooks.")
    except Exception as exc:
        return ClaudeHooksInstallResult(status="error", settings_path=path,
                                        message=f"Failed to update {path}: {type(exc).__name__}")


def _repo_hooks_can_run(env: Mapping[str, str]) -> bool:
    """Whether a repository's command hooks would find ``openshard``, exactly as their shell does. Never raises.

    They run ``openshard`` from PATH, else ``$HOME/.local/bin/openshard``
    (``repo_setup._RESOLVE``); when neither exists they record nothing.
    """
    try:
        if shutil.which("openshard", path=env.get("PATH")):
            return True
        home = (env.get("HOME") or "").strip()
        local = (Path(home) if home else Path.home()) / ".local" / "bin" / "openshard"
        return local.is_file() and os.access(local, os.X_OK)
    except Exception:
        return False


# The first Claude Code that reads the main checkout's settings.local.json from a subfolder or a
# linked worktree. Tried on real versions 2.1.150 to 2.1.358: 2.1.210 does not, 2.1.211 does.
_SHARES_LOCAL_SETTINGS = (2, 1, 211)
_AGENT_VERSION_RE = re.compile(r"^claude-code_(\d+)-(\d+)-(\d+)(?:_|$)")


def _shares_local_settings(env: Mapping[str, str]) -> bool:
    """Whether this Claude Code reads the main checkout's local settings wherever in the repository it starts.

    Claude Code names its version to every hook in ``AI_AGENT``. An unknown one counts as current.
    """
    match = _AGENT_VERSION_RE.match((env.get("AI_AGENT") or "").strip())
    return match is None or tuple(int(part) for part in match.groups()) >= _SHARES_LOCAL_SETTINGS


def _session_settings_files(repo_root: Path, env: Mapping[str, str]) -> list[Path]:
    """The project settings files Claude Code reads for this session.

    Both files of the folder the session started in, and no others from the folders above it: a
    session started in ``repo/web`` never reads ``repo/.claude/settings.json``. The main checkout's
    ``settings.local.json`` is the exception, from the version ``_shares_local_settings`` knows.
    """
    project = (env.get("CLAUDE_PROJECT_DIR") or "").strip()
    start = Path(project) if project else repo_root
    files = [start / rel for rel in _PROJECT_SETTINGS]
    if _shares_local_settings(env):
        linked = (repo_root / ".git").is_file()
        files.append(((main_checkout_of(repo_root) if linked else None) or repo_root) / SETTINGS_RELPATH)
    return files


def project_has_openshard_hooks(repo_root: Path, env: Mapping[str, str] | None = None) -> bool:
    """Whether *repo_root*'s own Openshard hooks will deliver this session's events. Never raises.

    Only the settings files this session reads count (``_session_settings_files``), and none do when
    Claude Code trusts no folder: it then skips them, so the user-level hook is the only one that runs.

    HTTP hooks post to the local capture service and always count. Command
    hooks count only when they can find ``openshard``: otherwise they record
    nothing, and the user-level hook must not stand aside for them.
    """
    from openshard.adapters.claude_hook_health import ignores_folder_settings
    from openshard.adapters.repo_setup import is_repo_hook

    env = os.environ if env is None else env
    if ignores_folder_settings(env):
        return False
    commands_run = _repo_hooks_can_run(env)

    def delivers(hook: object) -> bool:
        if isinstance(hook, dict) and hook.get("type") == "http":
            return is_openshard_hook(hook)
        return commands_run and (is_openshard_hook(hook) or is_repo_hook(hook))

    for path in _session_settings_files(repo_root, env):
        try:
            settings, err = _read_settings(path)
        except Exception:
            continue
        if not err and installed_events(settings, is_ours=delivers):
            return True
    return False


def main_checkout_delivers(env: Mapping[str, str]) -> bool:
    """Whether a committed hook in a linked worktree must stand aside for the main checkout's own hooks.

    The committed hook looks for local hooks in its own folder before it runs, and a worktree has none.
    Claude Code still runs the main checkout's there, so both reported every event. Never raises.
    """
    from openshard.adapters.repo_setup import REPO_HOOK_MARKER

    name, _, value = REPO_HOOK_MARKER.partition("=")
    root = Path((env.get("CLAUDE_PROJECT_DIR") or "").strip() or ".")
    if env.get(name) != value or not (root / ".git").is_file() or not _shares_local_settings(env):
        return False
    main = main_checkout_of(root)
    try:
        settings, err = _read_settings(main / SETTINGS_RELPATH) if main else (None, None)
    except (OSError, ValueError):
        return False
    return not err and settings is not None and bool(installed_events(settings, is_ours=is_openshard_hook))


def user_scope_skip_reason(
    raw: bytes, env: Mapping[str, str],
    own_hooks: Callable[[Path, Mapping[str, str]], bool] = project_has_openshard_hooks,
) -> str | None:
    """Why a user-level event must not be delivered, or None to deliver it. Never raises.

    *own_hooks* says whether the repository's own hooks will deliver the event (Codex has its own answer).
    """
    from openshard.adapters.claude_hooks import _is_forbidden_capture_root, parse_hook_payload
    from openshard.adapters.claude_mcp_install import find_repo_root

    try:
        data = parse_hook_payload(raw)
        if data is None:
            return "empty or malformed payload"
        project = (env.get("CLAUDE_PROJECT_DIR") or "").strip()
        cwd = data.get("cwd")
        start = project or (cwd.strip() if isinstance(cwd, str) else "")
        if not start or not Path(start).is_dir():
            return "no project directory"
        root = find_repo_root(Path(start))
        if root is None:
            return "not inside a git repository"
        if _is_forbidden_capture_root(root):
            return "the home directory is never captured"
        if own_hooks(root, env):
            return "this repository has its own Openshard hooks"
        return None
    except Exception as exc:
        return f"could not check the project ({type(exc).__name__})"


# --- sessions that move ---------------------------------------------------------

FOLLOW_DIRNAME = "sessions-followed"
_EDIT_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
_SHELL_TOOLS = frozenset({"Bash", "PowerShell"})
_HELD_EVENTS = frozenset({"SessionStart", "UserPromptSubmit"})
_MAX_HELD = 8
_MAX_REPOS = 10
_STALE_SECONDS = 7 * 24 * 3600
_ARG = r"""(?:"([^"]+)"|'([^']+)'|([^\s;&|]+))"""
_CD_RE = re.compile(r"^\s*(?:cd|pushd|Set-Location)\s+" + _ARG + r"\s*(?:&&|;|\||$)")
_GIT_C_RE = re.compile(r"\bgit\s+-C\s+" + _ARG)
# One command can commit in several checkouts (``cd a; git commit ...; cd b; git commit ...``):
# a ``cd`` at the start of any of its commands, and the commands that make a commit.
_ANY_CD_RE = re.compile(r"(?:^|[;&|\n(])[ \t]*(?P<cd>cd|pushd|Set-Location)[ \t]+" + _ARG + r"[ \t]*(?=&&|[;|)\n]|$)")
_COMMITS_RE = re.compile(r"\bgit\b[^|;&\n]*\b(?:commit|cherry-pick|revert|merge|am)\b")


def _follow_dir(env: Mapping[str, str]) -> Path:
    from openshard.util.home import openshard_home

    return Path(openshard_home(dict(env))) / FOLLOW_DIRNAME


def _state_path(env: Mapping[str, str], session_id: str) -> Path:
    return _follow_dir(env) / (hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:32] + ".json")


def _load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"repos": [], "held": []}
    repos = [r for r in data.get("repos") or [] if isinstance(r, str)][:_MAX_REPOS]
    held = [h for h in data.get("held") or [] if isinstance(h, str)][:_MAX_HELD]
    return {"repos": repos, "held": held}


def _save_state(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _sweep_stale(folder: Path) -> None:
    """Delete bindings of sessions that never sent ``SessionEnd``. Best effort."""
    try:
        cutoff = time.time() - _STALE_SECONDS
        for item in folder.glob("*.json*"):
            if item.stat().st_mtime < cutoff:
                item.unlink(missing_ok=True)
    except OSError:
        pass


def _arg(match: re.Match[str]) -> str:
    return next(g for g in match.groups() if g)


def _moves(command: str) -> list[tuple[str, str]]:
    """``(folder, what ran there)`` for each ``cd`` in *command*, in order, up to the next ``cd``.
    A relative folder is read from the ``cd`` before it, as the shell read it. ``/c/work`` is not
    relative: Git Bash on Windows writes full paths so, though Windows gives them no drive."""
    found = [(m, next(g for g in m.groups()[1:] if g)) for m in _ANY_CD_RE.finditer(command)]
    out: list[tuple[str, str]] = []
    here = ""
    for i, (match, place) in enumerate(found):
        end = found[i + 1][0].start("cd") if i + 1 < len(found) else len(command)
        part = command[match.start("cd"):end].strip(" \t\n;&|(")
        if here and not Path(place).is_absolute() and place[:1] not in ("~", "$", "-", "/"):
            place = Path(os.path.normpath(os.path.join(here, place))).as_posix()
            part = f'cd "{place}"{command[match.end():end]}'.strip(" \t\n;&|(")
        here = place
        out.append((place, part))
    return out


def _commit_parts(command: str) -> dict[str, str]:
    """Each folder *command* committed in, with the part of it that ran there. In order, each folder once."""
    parts: dict[str, str] = {}
    for place, part in _moves(command):
        if _COMMITS_RE.search(part):
            parts[place] = f"{parts[place]}\n{part}" if place in parts else part
    return parts


def _work_places(data: Mapping[str, object]) -> list[Path]:
    """Where this event did work, from the event's own evidence. Never raises."""
    from openshard.adapters.claude_capture_routing import native_path

    places: list[str] = []
    raw_cwd = data.get("cwd")
    cwd = raw_cwd.strip() if isinstance(raw_cwd, str) else ""
    tool = data.get("tool_name")
    raw_input = data.get("tool_input")
    tool_input: Mapping[str, object] = raw_input if isinstance(raw_input, dict) else {}
    if tool in _EDIT_TOOLS:
        target = tool_input.get("file_path") or tool_input.get("notebook_path")
        if isinstance(target, str) and target.strip():
            places.append(target)
    elif tool == "apply_patch":  # Codex's edit tool names its files in the patch
        from openshard.adapters.codex_hooks import patch_files

        places += [name for name, _change in patch_files(tool_input)]
    elif tool in _SHELL_TOOLS:
        command = tool_input.get("command")
        if isinstance(command, str):
            first = _CD_RE.match(command)
            if first:
                places.append(_arg(first))
            places += [_arg(m) for m in _GIT_C_RE.finditer(command)][:3]
            places += _commit_parts(command)
    if cwd:
        places.append(cwd)
    out: list[Path] = []
    for raw in places:
        try:
            path = Path(native_path(raw)).expanduser()
            if not path.is_absolute():
                if not cwd:
                    continue
                path = Path(cwd) / path
            out.append(path if path.is_dir() else path.parent)
        except (OSError, ValueError, RuntimeError):
            continue
    return out


def work_repos(data: Mapping[str, object]) -> list[Path]:
    """The capturable repositories this event worked in, first seen first. Never raises."""
    from openshard.adapters.claude_hooks import _is_forbidden_capture_root
    from openshard.adapters.claude_mcp_install import find_repo_root

    repos: list[Path] = []
    for place in _work_places(data):
        try:
            if not place.is_dir():
                continue
            root = find_repo_root(place)
            if root is None or _is_forbidden_capture_root(root):
                continue
            root = root.resolve()
            if root not in repos:
                repos.append(root)
        except (OSError, ValueError):
            continue
    return repos


@dataclass(frozen=True)
class Delivery:
    """One event for one repository. ``kind``: ``held`` (the session's start and prompts from before it
    reached a repository), ``placed`` (work the event itself puts there) or ``everywhere`` (a prompt or an
    end, which has no place of its own)."""

    repo: Path
    raw: bytes
    kind: str


def _part_run_in(command: str, data: Mapping[str, object], repo: Path) -> str | None:
    """The part of *command* that ran in *repo*, starting with a ``cd`` into it, else None."""
    def there(part: str) -> bool:
        return work_repos({**data, "tool_input": {"command": part}, "cwd": None})[:1] == [repo]

    for part in [*_commit_parts(command).values(), *(part for _place, part in _moves(command))]:
        if there(part):
            return part
    for match in _GIT_C_RE.finditer(command):
        if there(match.group(0)):
            step = re.split(r"[;&|\n]", command[match.start():], maxsplit=1)[0].strip()
            return f'cd "{repo}" && {step}'
    return None


def placed_copy(raw: bytes, data: Mapping[str, object], repo: Path, first: bool) -> bytes | None:
    """*raw* as *repo* sees it, so every reader puts it in the same repository; None when nothing ran there.

    A command that worked in several folders reaches each folder after the
    first as the part that ran there. The ``cwd`` Claude Code reports is where
    the command left the shell, so a repository named by it alone, after a
    ``cd`` into another one, did none of the work: sent there, the whole
    command would be read as the first repository's a second time. A command
    that names no folder gets *repo* as its ``cwd``. Everything else is unchanged.
    """
    from openshard.adapters.claude_capture_routing import command_directory_hint

    tool_input = data.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if data.get("tool_name") not in _SHELL_TOOLS or not isinstance(command, str):
        return raw
    changed = dict(data)
    if not first:
        part = _part_run_in(command, data, repo)
        if part is not None:
            command = part
            changed["tool_input"] = {**tool_input, "command": part}  # type: ignore[dict-item]
        elif command_directory_hint(command, None) is not None:
            return None
    if command_directory_hint(command, None) is None:
        changed["cwd"] = str(repo)
    return raw if changed == data else json.dumps(changed).encode("utf-8")


def follow_session(raw: bytes, env: Mapping[str, str]) -> tuple[list[Delivery], str, Path | None]:
    """For a session started outside any repository: what to deliver now, a short note for the
    hook's outcome label, and the session's home, the first repository it reached. Never raises.
    """
    from openshard.adapters.claude_hooks import parse_hook_payload

    try:
        data = parse_hook_payload(raw)
        if data is None:
            return [], "empty or malformed payload", None
        session_id = data.get("session_id")
        if not isinstance(session_id, str) or not session_id.strip():
            return [], "not inside a git repository", None
        event = data.get("hook_event_name")
        path = _state_path(env, session_id.strip())
        state = _load_state(path)
        deliveries: list[Delivery] = []
        copies = {repo: placed_copy(raw, data, repo, i == 0) for i, repo in enumerate(work_repos(data))}
        here = [repo for repo, copy in copies.items() if copy is not None]
        for repo in here:
            if str(repo) in state["repos"] or len(state["repos"]) >= _MAX_REPOS:
                continue
            state["repos"].append(str(repo))
            deliveries += [Delivery(repo, held.encode("utf-8"), "held") for held in state["held"]]
        targets = here or [Path(r) for r in state["repos"]]
        if not targets:
            if event in _HELD_EVENTS and len(state["held"]) < _MAX_HELD:
                state["held"].append(raw.decode("utf-8", "replace"))
                _save_state(path, state)
                return [], "held until the session works in a repository", None
            if event == "SessionEnd":
                path.unlink(missing_ok=True)
            return [], "not inside a git repository", None
        followed = [repo for repo in targets if str(repo) in state["repos"]]
        deliveries += [Delivery(repo, copies.get(repo) or raw, "placed" if here else "everywhere") for repo in followed]
        if event == "SessionEnd":
            path.unlink(missing_ok=True)
            _sweep_stale(path.parent)
        else:
            if state["repos"]:
                state["held"] = []
            _save_state(path, state)
        # A checkout removed since (a finished worktree) cannot stay the session's home.
        home = next((Path(r) for r in state["repos"] if (Path(r) / ".git").exists()), None)
        return deliveries, "followed", home
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        return [], f"could not follow the session ({type(exc).__name__})", None


def session_started_in_a_repo(raw: bytes, env: Mapping[str, str]) -> bool:
    """Whether the session's own project folder is a capturable repository (the original rule). Never raises."""
    from openshard.adapters.claude_hooks import _is_forbidden_capture_root, parse_hook_payload
    from openshard.adapters.claude_mcp_install import find_repo_root

    try:
        project = (env.get("CLAUDE_PROJECT_DIR") or "").strip()
        if not project:
            data = parse_hook_payload(raw) or {}
            cwd = data.get("cwd")
            project = cwd.strip() if isinstance(cwd, str) else ""
        if not project or not Path(project).is_dir():
            return False
        root = find_repo_root(Path(project))
        return root is not None and not _is_forbidden_capture_root(root)
    except (OSError, ValueError, TypeError):
        return False


def _binding_file(raw: bytes, env: Mapping[str, str]) -> Path | None:
    from openshard.adapters.claude_hooks import parse_hook_payload

    session_id = (parse_hook_payload(raw) or {}).get("session_id")
    return _state_path(env, session_id.strip()) if isinstance(session_id, str) and session_id.strip() else None


def _read_or_none(path: Path | None) -> bytes | None:
    try:
        return path.read_bytes() if path is not None else None
    except OSError:
        return None


def _restore(path: Path | None, content: bytes | None) -> None:
    if path is None:
        return
    try:
        if content is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(content)
    except OSError:
        pass


def run_user_scope_hook(
    stream: object, *, env: Mapping[str, str] | None = None, event_override: str | None = None
) -> str:
    """Body of ``openshard hooks claude --scope user``. Never raises, never prints to stdout."""
    from openshard.adapters.claude_capture_client import (
        FORWARDED,
        SESSION_HOME_ENV,
        _read_all,
        run_hook_via_service,
    )

    env = os.environ if env is None else env
    raw = _read_all(stream)
    if session_started_in_a_repo(raw, env):
        reason = user_scope_skip_reason(raw, env)
        if reason is not None:
            return f"skipped: {reason}"
        return run_hook_via_service(io.BytesIO(raw), env=dict(env), event_override=event_override)
    binding = _binding_file(raw, env)
    before = _read_or_none(binding)
    deliveries, note, home = follow_session(raw, env)
    if not deliveries:
        return f"skipped: {note}"
    outcomes: list[str] = []
    for item in deliveries:
        if item.kind != "placed" and outcomes and outcomes[-1] == FORWARDED and (item.repo != home or item.kind == "everywhere"):
            continue  # the capture service has it, and gives it to every repository the session works in
        # The repository this event belongs to, exactly as a hook started there would name it. The service
        # keeps the session under its home, so a turn's usage is counted once however many it works in.
        delivery_env = {**env, "CLAUDE_PROJECT_DIR": str(item.repo), SESSION_HOME_ENV: str(home or item.repo)}
        outcomes.append(run_hook_via_service(io.BytesIO(item.raw), env=delivery_env, event_override=event_override))
        if outcomes[-1] == "error":
            # Held prompts leave the binding only once delivered, so put it back for the next try.
            _restore(binding, before)
            break
    return f"followed: {', '.join(outcomes)}"


__all__ = [
    "USER_HOOK_SPECS",
    "USER_SCOPE_ARGS",
    "follow_session",
    "install_user_hooks",
    "main_checkout_delivers",
    "is_user_hook",
    "project_has_openshard_hooks",
    "run_user_scope_hook",
    "session_started_in_a_repo",
    "uninstall_user_hooks",
    "user_hook_command",
    "user_scope_skip_reason",
    "user_settings_path",
]
