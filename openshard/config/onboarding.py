"""First-run onboarding constants and state builders.

This module holds the *data* and *logic* for the onboarding surface
(``openshard init`` / ``doctor`` / ``config show``) so the CLI layer stays
thin. Nothing here makes provider/model calls or stores secrets.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

# (key, label, description). Keys are stable; labels/descriptions are for humans.
OUTPUT_MODES: list[tuple[str, str, str]] = [
    ("human", "Human", "Human-readable output by default."),
    ("agent_json", "Agent JSON", "Machine-readable JSON output for agents."),
    ("both", "Both", "Human output with machine-readable JSON available via --json."),
]

SAFETY_NOTES: list[str] = [
    "Openshard reads repository files to record what an agent changed.",
    "Receipts are stored locally by default (under .openshard/).",
    "Never commit secrets.",
]

_SECRET_GLOBS = ("*key*", "*token*", "*secret*", "*password*")
_REDACTED = "***REDACTED***"


def is_secret_key(key: str) -> bool:
    """Return True if *key* looks like it names a secret value."""
    lowered = key.lower()
    return any(fnmatch.fnmatch(lowered, pat) for pat in _SECRET_GLOBS)


def redact(obj: Any) -> Any:
    """Recursively mask values whose key looks secret.

    Only scalar values under a secret-looking key are masked; structure is
    preserved so the redacted config is still informative.
    """
    if isinstance(obj, dict):
        out: dict[Any, Any] = {}
        for k, v in obj.items():
            if isinstance(k, str) and is_secret_key(k) and not isinstance(v, (dict, list)):
                out[k] = _REDACTED if v not in (None, "") else v
            else:
                out[k] = redact(v)
        return out
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


def options_catalog() -> dict[str, Any]:
    """Return the supported onboarding choices for agent discovery."""

    def _opts(items: list[tuple[str, str, str]]) -> list[dict[str, str]]:
        return [{"key": k, "label": label, "description": desc} for k, label, desc in items]

    return {
        "output_modes": _opts(OUTPUT_MODES),
        "safety_notes": list(SAFETY_NOTES),
    }


def detect_git_repo(cwd: Path | None = None) -> bool:
    """Return True if *cwd* (or its ancestors) contains a ``.git`` entry."""
    start = cwd if cwd is not None else Path.cwd()
    try:
        start = start.resolve()
    except OSError:
        return False
    for parent in (start, *start.parents):
        if (parent / ".git").exists():
            return True
    return False


def _display_path(config_path: Path | None, cwd: Path | None) -> str | None:
    """Return a safe, non-absolute display string for *config_path*."""
    if config_path is None:
        return None
    base = cwd if cwd is not None else Path.cwd()
    try:
        return config_path.resolve().relative_to(base.resolve()).as_posix()
    except (ValueError, OSError):
        # Outside cwd (e.g. OPENSHARD_CONFIG elsewhere): expose only the filename
        # so we never leak an absolute local path.
        return config_path.name


def is_first_run() -> bool:
    """Return True if the user has never completed openshard init or onboarding.

    A first run means there is no real on-disk user config carrying an
    onboarding completion marker. The bundled default config and any API keys
    injected from the environment must never count as completed onboarding — so
    when no user config file exists, this is always a first run regardless of
    what ``load_config`` would synthesise from defaults/env.
    """
    from openshard.config.settings import find_config_path, load_config_safe

    if find_config_path() is None:
        return True

    config, is_valid, _ = load_config_safe()
    if not is_valid:
        return True
    ob = config.get("onboarding", {})
    return not bool(ob.get("completed_at"))


def build_state(
    *,
    version: str,
    config_found: bool,
    config_path: Path | None,
    config_valid: bool,
    onboarding: dict[str, Any],
    cwd: Path | None = None,
) -> dict[str, Any]:
    """Build the shared onboarding state dict (the documented JSON shape).

    This is the single source of truth for warnings and next steps so ``init``,
    ``doctor`` and ``config show`` stay consistent.
    """
    mode = onboarding.get("mode")
    provider = onboarding.get("provider")
    model_mode = onboarding.get("model_mode")
    output_mode = onboarding.get("output_mode")
    # First-run onboarding fields (additive; absent in older configs).
    user_type = onboarding.get("user_type")
    executor = onboarding.get("executor")
    provider_route = onboarding.get("provider_route")
    safety_profile = onboarding.get("safety_profile")

    warnings: list[str] = []
    next_steps: list[str] = []

    if not config_valid:
        warnings.append(
            "Config file could not be parsed; using safe defaults. "
            "Run `openshard init` to recreate it."
        )

    if not config_found:
        next_steps.append("Recording Receipts needs no configuration. Run `openshard setup` to connect your coding agents.")

    return {
        "openshard_version": version,
        "config_found": config_found,
        "config_path_display": _display_path(config_path, cwd),
        "config_valid": config_valid,
        "mode": mode,
        "provider": provider,
        "model_mode": model_mode,
        "output_mode": output_mode,
        "user_type": user_type,
        "executor": executor,
        "provider_route": provider_route,
        "safety_profile": safety_profile,
        "warnings": warnings,
        "next_steps": next_steps,
    }
