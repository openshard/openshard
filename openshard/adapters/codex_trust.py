"""Detect whether Codex trusts a repository enough to run its Openshard hooks.

Codex loads project hooks (``<repo>/.codex/hooks.json``) only once the
*project* is trusted. It records that in its user config,
``$CODEX_HOME/config.toml`` (default ``~/.codex/config.toml``)::

    [projects.'c:\\path\\to\\repo']
    trust_level = "trusted"

That is not enough. Codex also skips, without a warning, every project hook the
person has not approved, in ``codex exec`` too. Observed 2026-12-25 with 0.162.1
and 0.180.0: a trusted project with no approval recorded nothing. With approval
on record 0.180.0 made a Receipt, as did both with Codex's own check bypassed.
An approval comes only from ``/hooks`` in
Codex, and Openshard never writes one for the person::

    [hooks.state.'<abs path to hooks.json>:session_start:0:0']
    trusted_hash = "sha256:..."

``codex_hooks_reviewed`` reads these. Presence is the signal; Codex's hash is deliberately
not recomputed, so an approval given before the hooks last changed still reads
as one: only a captured session proves capture. Paths match case-insensitively
on Windows with separators and trailing slashes normalised.
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from pathlib import Path

from openshard.adapters.codex_hooks_install import (
    HOOKS_RELPATH,
    installed_codex_events,
    load_codex_hooks,
)

TRUSTED = "trusted"
UNTRUSTED = "untrusted"
PARTIAL = "partial"
UNKNOWN = "unknown"
REVIEWED = "reviewed"
UNREVIEWED = "unreviewed"

HOOKS_TRUST_NEXT_STEP = (
    "Codex makes no Receipts until you approve Openshard's hooks, and gives no warning. "
    "Open Codex in this repository, trust the folder if it asks, then run `/hooks` and approve them."
)

GLOBAL_HOOKS_NEXT_STEP = (
    "Codex makes no Receipts until you approve these hooks, and `codex exec` gives no warning. "
    "Open Codex in any folder and approve them when it asks, or under `/hooks`: once covers every repository."
)

_EVENT_KEYS = {
    "SessionStart": "session_start",
    "UserPromptSubmit": "user_prompt_submit",
    "PostToolUse": "post_tool_use",
    "Stop": "stop",
    "SessionEnd": "session_end",
    "Interrupt": "interrupt",
}


def _norm_path(value: str) -> str:
    text = value.replace("\\", "/")
    if text.startswith("//?/"):
        text = text[4:]
    text = text.rstrip("/")
    return text.lower() if os.name == "nt" else text


def codex_config_path(env: Mapping[str, str] | None = None) -> Path:
    source = os.environ if env is None else env
    home = source.get("CODEX_HOME")
    base = Path(home) if home else Path(source.get("USERPROFILE") or source.get("HOME") or Path.home()) / ".codex"
    return base / "config.toml"


def _snake(event: str) -> str:
    if event in _EVENT_KEYS:
        return _EVENT_KEYS[event]
    out = []
    for i, ch in enumerate(event):
        if ch.isupper() and i:
            out.append("_")
        out.append(ch.lower())
    return "".join(out)


def _load(env: Mapping[str, str] | None) -> dict | None:
    cfg_path = codex_config_path(env)
    if not cfg_path.is_file():
        return None
    with cfg_path.open("rb") as fh:
        return tomllib.load(fh)


def _approved_events(config: dict, hooks_path: Path) -> set[str]:
    state = (config.get("hooks") or {}).get("state") or {}
    if not isinstance(state, dict):
        return set()
    want = _norm_path(str(hooks_path.resolve()))
    approved: set[str] = set()
    for key, value in state.items():
        parts = str(key).rsplit(":", 3)
        if len(parts) != 4 or _norm_path(parts[0]) != want:
            continue
        if isinstance(value, dict) and not value.get("trusted_hash"):
            continue
        approved.add(parts[1])
    return approved


def _project_trusted(config: dict, repo_root: Path) -> bool:
    projects = config.get("projects")
    if not isinstance(projects, dict):
        return False
    trusted = {
        _norm_path(str(k)) for k, v in projects.items()
        if isinstance(v, dict) and str(v.get("trust_level", "")).lower() == "trusted"
    }
    root = Path(repo_root).resolve()
    return any(_norm_path(str(p)) in trusted for p in (root, *root.parents))


def _present_events(repo_root: Path) -> list[str] | None:
    config_file, err = load_codex_hooks(repo_root)
    if err or config_file is None:
        return None
    return installed_codex_events(config_file) or None


def codex_hook_trust(repo_root: Path, *, env: Mapping[str, str] | None = None) -> str:
    """``trusted`` / ``untrusted`` / ``partial`` / ``unknown`` for the repo's Openshard Codex hooks.

    ``trusted``: Codex trusts the project, or every Openshard event has a
    ``hooks.state`` entry. ``partial``: project not trusted but only some
    events have entries. ``untrusted``: neither. ``unknown``: Codex's config is
    missing/unparseable or the repo has no Openshard hooks. Never raises.
    """
    try:
        config = _load(env)
        present = _present_events(repo_root)
        if config is None or present is None:
            return UNKNOWN
        if _project_trusted(config, repo_root):
            return TRUSTED
        approved = _approved_events(config, Path(repo_root) / HOOKS_RELPATH)
        have = [e for e in present if _snake(e) in approved]
        if len(have) == len(present):
            return TRUSTED
        return PARTIAL if have else UNTRUSTED
    except Exception:  # noqa: BLE001 - detection must never break doctor/setup
        return UNKNOWN


def codex_hook_approved(repo_root: Path, event: str, group: int, *, env: Mapping[str, str] | None = None) -> bool:
    """Whether Codex recorded an approval for the first hook in *group* of *event* in this repository.

    Codex 0.180.0 skips a project hook with no such entry, in ``codex exec`` too. The entry's
    hash is not recomputed, so an approval given before the hook was edited still reads as one.
    """
    try:
        config = _load(env) or {}
        state = (config.get("hooks") or {}).get("state") or {}
        want = _norm_path(str((Path(repo_root) / HOOKS_RELPATH).resolve()))
        return any(
            _norm_path(path) == want and where == [_snake(event), str(group), "0"]
            and bool(value.get("trusted_hash")) and value.get("enabled") is not False
            for key, value in state.items()
            for path, *where in [str(key).rsplit(":", 3)]
        )
    except Exception:  # noqa: BLE001 - an unreadable config is an approval nobody can show
        return False


def codex_hooks_reviewed(repo_root: Path, *, env: Mapping[str, str] | None = None) -> str:
    """``reviewed`` / ``unreviewed`` (some hook has no approval, so Codex skips it) / ``unknown``."""
    try:
        config = _load(env)
        present = _present_events(repo_root)
        if config is None or present is None:
            return UNKNOWN
        approved = _approved_events(config, Path(repo_root) / HOOKS_RELPATH)
        return REVIEWED if all(_snake(e) in approved for e in present) else UNREVIEWED
    except Exception:  # noqa: BLE001
        return UNKNOWN
