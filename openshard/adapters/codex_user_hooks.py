"""Install once, capture every repository: Codex hooks in the user's own Codex folder.

``openshard capture install codex`` writes ``.codex/hooks.json`` into one checkout and keeps
it out of git, so a new ``git worktree`` or clone has no hooks: Codex works there and nothing
is recorded. Codex also reads ``$CODEX_HOME/hooks.json`` (default ``~/.codex/hooks.json``) in
every folder, and asks for one approval under ``/hooks`` instead of one per checkout.

A session started outside every git repository is followed into the ones it works in, as Claude
Code's is (``codex_follow``). An event is never delivered for the home directory, and not where the repository's own Openshard hooks already deliver it. Those count
only when Codex trusts the project *and* has an approval on record for each of them: Codex
skips an unapproved hook without a warning, so standing aside for one would lose the session.
"""
from __future__ import annotations

import io
import os
from collections.abc import Mapping
from pathlib import Path

from openshard.adapters.claude_hooks_install import (
    ClaudeHooksInstallResult,
    HookSpec,
    _read_settings,
    _write_settings,
    merge_openshard_hooks,
    remove_openshard_hooks,
)
from openshard.adapters.codex_hooks_install import (
    HOOK_COMMAND,
    HOOK_SPECS,
    _hook_entry,
    is_openshard_codex_hook,
)
from openshard.adapters.codex_trust import (
    REVIEWED,
    TRUSTED,
    codex_config_path,
    codex_hook_trust,
    codex_hooks_reviewed,
)

USER_HOOK_COMMAND = f"{HOOK_COMMAND} --scope user"


def user_hooks_path(env: Mapping[str, str] | None = None) -> Path:
    """Codex's user-level hooks file, beside its ``config.toml``."""
    return codex_config_path(env).parent / "hooks.json"


def _user_entry(spec: HookSpec, port: int = 0) -> dict:
    entry = _hook_entry(spec, port)
    return {**entry, "command": entry["command"].replace(HOOK_COMMAND, USER_HOOK_COMMAND, 1)}


def _failed(path: Path, message: str) -> ClaudeHooksInstallResult:
    return ClaudeHooksInstallResult(status="error", settings_path=path, message=message)


def install_codex_user_hooks(*, path: Path | None = None) -> ClaudeHooksInstallResult:
    """Merge Openshard's hooks into Codex's user-level file. Other hooks are kept. Never raises."""
    path = path or user_hooks_path()
    try:
        settings, err = _read_settings(path)
        if err or settings is None:
            return _failed(path, err or "Could not read Codex's hooks.")
        merged, changes = merge_openshard_hooks(
            settings, specs=HOOK_SPECS, build_entry=_user_entry, is_ours=is_openshard_codex_hook,
        )
        if all(v == "unchanged" for v in changes.values()):
            return ClaudeHooksInstallResult(status="already_installed", settings_path=path, events=changes,
                                            message="Openshard's Codex hooks are already set up for every repository.")
        _write_settings(path, merged)
        return ClaudeHooksInstallResult(
            status="installed" if all(v == "added" for v in changes.values()) else "updated",
            settings_path=path, events=changes,
            message="Openshard's Codex hooks are set up for every repository.",
        )
    except ValueError as exc:
        return _failed(path, f"Unexpected hooks layout in {path} ({exc}); nothing was changed.")
    except Exception as exc:
        return _failed(path, f"Failed to write {path}: {type(exc).__name__}")


def uninstall_codex_user_hooks(*, path: Path | None = None) -> ClaudeHooksInstallResult:
    """Remove only Openshard's user-level Codex hooks. Never raises; recorded history is untouched."""
    path = path or user_hooks_path()
    try:
        settings, err = _read_settings(path)
        if err or settings is None:
            return _failed(path, err or "Could not read Codex's hooks.")
        merged, changes = remove_openshard_hooks(settings, specs=HOOK_SPECS, is_ours=is_openshard_codex_hook)
        if all(v == "absent" for v in changes.values()):
            return ClaudeHooksInstallResult(status="not_installed", settings_path=path, events=changes,
                                            message="Openshard's Codex hooks were not set up for every repository.")
        _write_settings(path, merged)
        return ClaudeHooksInstallResult(
            status="removed", settings_path=path, events=changes,
            message="Openshard's Codex hooks are off for repositories without their own.",
        )
    except Exception as exc:
        return _failed(path, f"Failed to update {path}: {type(exc).__name__}")


def repo_hooks_deliver(repo_root: Path, env: Mapping[str, str] | None = None) -> bool:
    """Whether Codex will run *repo_root*'s own Openshard hooks, by what it has on record."""
    return (codex_hook_trust(repo_root, env=env) == TRUSTED
            and codex_hooks_reviewed(repo_root, env=env) == REVIEWED)


def run_codex_user_hook(
    stream: object, *, env: Mapping[str, str] | None = None, event_override: str | None = None, spawn: bool = True,
) -> str:
    """Body of ``openshard hooks codex --scope user``. Never raises, never prints to stdout."""
    from openshard.adapters.claude_capture_client import _read_all, run_hook_via_service
    from openshard.adapters.claude_user_hooks import (
        session_started_in_a_repo,
        user_scope_skip_reason,
    )
    from openshard.adapters.codex_follow import follow

    # A Codex started from inside Claude Code inherits that session's project; Codex's own is its cwd.
    env = {k: v for k, v in (os.environ if env is None else env).items() if k != "CLAUDE_PROJECT_DIR"}
    raw = _read_all(stream)
    if not session_started_in_a_repo(raw, env):
        return follow(raw, env, event_override=event_override, spawn=spawn)
    reason = user_scope_skip_reason(raw, env, own_hooks=repo_hooks_deliver)
    if reason is not None:
        return f"skipped: {reason}"
    return run_hook_via_service(io.BytesIO(raw), env=env, event_override=event_override, agent="codex", spawn=spawn)


__all__ = [
    "USER_HOOK_COMMAND",
    "install_codex_user_hooks",
    "repo_hooks_deliver",
    "run_codex_user_hook",
    "uninstall_codex_user_hooks",
    "user_hooks_path",
]
