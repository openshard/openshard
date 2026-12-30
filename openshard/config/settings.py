from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml


def _load_yaml(p: Path) -> dict[str, Any]:
    with p.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


# Explicit agent/CI signals. Used to gate first-run onboarding: these mark a
# genuinely non-interactive (agent or CI) session. NO_COLOR is deliberately NOT
# here — it is a human color preference (https://no-color.org/), not an agent
# signal, so it must not skip onboarding for a real person in a terminal.
_CI_AGENT_VARS = (
    "OPENSHARD_AGENT",
    "CI",
    "GITHUB_ACTIONS",
    "GITLAB_CI",
)

# Headless/agent signals for output formatting (output_mode=agent_json). The
# same explicit signals as onboarding: NO_COLOR is a colour preference
# (https://no-color.org/), so a person who sets it gets plain, uncoloured
# human output -- never agent JSON.
_AGENT_VARS = _CI_AGENT_VARS


def is_agent_environment() -> bool:
    """Return True if any recognised CI or agent env var is set and truthy.

    Checks OPENSHARD_AGENT (explicit opt-in), CI, GITHUB_ACTIONS and
    GITLAB_CI. NO_COLOR is deliberately not a signal: it is a colour
    preference, not an agent environment.  Never raises.
    """
    try:
        return any(os.environ.get(v, "") for v in _AGENT_VARS)
    except Exception:  # noqa: BLE001
        return False


def is_ci_or_agent_environment() -> bool:
    """Return True only for explicit agent/CI sessions (OPENSHARD_AGENT, CI,
    GITHUB_ACTIONS, GITLAB_CI).

    Kept as a separate name for onboarding callers; it now checks the same
    explicit signals as :func:`is_agent_environment`.  Never raises.
    """
    try:
        return any(os.environ.get(v, "") for v in _CI_AGENT_VARS)
    except Exception:  # noqa: BLE001
        return False


def _inject_agent_mode(config: dict[str, Any]) -> dict[str, Any]:
    """Set output_mode to agent_json when a CI/agent environment is detected.

    Only mutates *config* when ``is_agent_environment()`` returns True and
    ``output_mode`` has not already been set (respects explicit config files).
    """
    if is_agent_environment() and "output_mode" not in config:
        config["output_mode"] = "agent_json"
    return config


def load_config(path: str | os.PathLike | None = None) -> dict[str, Any]:
    """Load and return the YAML configuration.

    Search order:
    1. *path* argument — raises FileNotFoundError if given but absent
    2. OPENSHARD_CONFIG environment variable — raises if set but absent
    3. .openshard/config.yml in the current working directory
    4. config.yml in the current working directory
    5. Nothing: an empty configuration, never raises
    """
    if path:
        config_path = Path(path)
        if not config_path.exists():
            raise FileNotFoundError(f"Config file not found: {config_path}")
        return _load_yaml(config_path)

    env_path = os.environ.get("OPENSHARD_CONFIG", "")
    if env_path:
        config_path = Path(env_path)
        if not config_path.exists():
            raise FileNotFoundError(f"Config file not found: {config_path}")
        return _load_yaml(config_path)

    hidden = Path.cwd() / ".openshard" / "config.yml"
    if hidden.exists():
        return _load_yaml(hidden)

    cwd_cfg = Path.cwd() / "config.yml"
    if cwd_cfg.exists():
        return _load_yaml(cwd_cfg)

    return _inject_agent_mode({})


def config_search_path(cwd: Path | None = None) -> Path:
    """Return the path where ``openshard init`` writes its config.

    This is always ``<cwd>/.openshard/config.yml`` — the highest-priority
    location in :func:`load_config`'s search order after explicit overrides.
    """
    base = cwd if cwd is not None else Path.cwd()
    return base / ".openshard" / "config.yml"


def find_config_path(cwd: Path | None = None) -> Path | None:
    """Return the config path :func:`load_config` would read, or ``None``.

    Mirrors :func:`load_config`'s search order for the discoverable
    locations: ``OPENSHARD_CONFIG`` env var, ``.openshard/config.yml`` and
    ``config.yml`` in *cwd*.
    """
    base = cwd if cwd is not None else Path.cwd()

    env_path = os.environ.get("OPENSHARD_CONFIG", "")
    if env_path:
        p = Path(env_path)
        return p if p.exists() else None

    hidden = base / ".openshard" / "config.yml"
    if hidden.exists():
        return hidden

    cwd_cfg = base / "config.yml"
    if cwd_cfg.exists():
        return cwd_cfg

    return None


def load_config_safe(
    path: str | os.PathLike | None = None,
    cwd: Path | None = None,
) -> tuple[dict[str, Any], bool, Path | None]:
    """Load config without raising; an empty configuration on any failure.

    Returns ``(config, config_valid, resolved_path)`` where *config_valid* is
    ``False`` when an on-disk config exists but could not be parsed (malformed
    YAML, unreadable). In that case *config* is empty, so
    callers like ``doctor``/``config show`` keep working instead of crashing.
    """
    resolved = find_config_path(cwd=cwd)
    if resolved is None:
        try:
            return load_config(path=path), True, None
        except Exception:
            return {}, True, None

    try:
        return _load_yaml(resolved), True, resolved
    except Exception:
        return {}, False, resolved


def save_config(config: dict[str, Any], path: str | os.PathLike | None = None) -> Path:
    """Write *config* as YAML, creating the parent directory if needed.

    Defaults to ``<cwd>/.openshard/config.yml`` (see :func:`config_search_path`).
    """
    target = Path(path) if path is not None else config_search_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(config, fh, sort_keys=False, default_flow_style=False)
    return target


# ---------------------------------------------------------------------------
# Run owner (``identity.owner``)
# ---------------------------------------------------------------------------

OWNER_MAX_CHARS = 120


def user_config_path(env: dict | os._Environ | None = None) -> Path:
    """The user-global config file, ``<OPENSHARD_HOME>/config.yml`` (``~/.openshard/config.yml``).

    Only ``identity.owner`` is read from it (see :func:`recorded_owner`);
    every other setting still comes from :func:`load_config`'s search order.
    """
    from openshard.util.home import openshard_home

    return Path(openshard_home(env)) / "config.yml"


def _owner_from(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    try:
        data = _load_yaml(path)
    except Exception:
        return None
    identity = data.get("identity") if isinstance(data, dict) else None
    return clean_owner(identity.get("owner")) if isinstance(identity, dict) else None


def clean_owner(value: object) -> str | None:
    """*value* as a storable owner (scrubbed, at most 120 chars), or None when nothing safe remains."""
    if not isinstance(value, str) or not value.strip():
        return None
    from openshard.safety.sanitize import sanitize_text

    return sanitize_text(" ".join(value.split()), OWNER_MAX_CHARS) or None


def recorded_owner(repo_root: Path | None = None, env: dict | os._Environ | None = None) -> str | None:
    """The explicit run owner to stamp on a record, or None. Never raises.

    ``identity.owner`` from the repository's config (the file
    :func:`find_config_path` resolves for *repo_root*) wins over the
    user-global :func:`user_config_path`. Only ever what a person configured
    (``openshard config set-owner``): never inferred from git ``user.name``,
    the OS account or organisation metadata.
    """
    try:
        return _owner_from(find_config_path(cwd=repo_root)) or _owner_from(user_config_path(env))
    except Exception:
        return None


def stamp_owner(entry: dict, repo_root: Path | None) -> None:
    """Set ``entry["owner"]`` from :func:`recorded_owner` when one is configured (absent otherwise)."""
    owner = recorded_owner(repo_root)
    if owner:
        entry["owner"] = owner


def write_identity_owner(path: Path, owner: str | None) -> Path:
    """Set (or, with None, remove) ``identity.owner`` in the YAML config at *path*.

    Every other key in the file is preserved (comments are not: the file is
    re-serialised). Raises ``ValueError`` when an existing file is not a
    YAML mapping, rather than overwriting it.
    """
    data: dict[str, Any] = {}
    if path.is_file():
        loaded = _load_yaml(path)
        if not isinstance(loaded, dict):
            raise ValueError(f"{path} is not a YAML mapping")
        data = loaded
    identity = data.get("identity")
    identity = dict(identity) if isinstance(identity, dict) else {}
    if owner is None:
        identity.pop("owner", None)
    else:
        identity["owner"] = owner
    if identity:
        data["identity"] = identity
    else:
        data.pop("identity", None)
    return save_config(data, path)


def get_onboarding(config: dict[str, Any]) -> dict[str, Any]:
    """Return the additive ``onboarding`` block from *config*, or ``{}``."""
    value = config.get("onboarding")
    return value if isinstance(value, dict) else {}
