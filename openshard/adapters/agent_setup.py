"""Every agent but Claude Code: integration detection and setup (PR12).

Claude also has an explicit capture-only install/uninstall path here for
cloud prelaunch setup; automatic local onboarding remains in ``claude_setup``.

The Codex/OpenCode counterpart of ``claude_setup``: read-only detection
for ``openshard doctor`` / ``openshard setup --agent``, and the install
orchestration ``openshard setup`` runs after the Claude Code step. No
installation logic lives here -- it calls ``codex_hooks_install`` and
``opencode_plugin_install`` and turns their results into one readiness
judgement per agent.

Readiness is judged *per agent*, independently: a developer with only
Codex installed is fully ready for Codex capture; a missing Claude Code
CLI is a fact about Claude Code, not about Openshard. Every agent talks to
the same capture service, so the service is checked once and shared.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from datetime import UTC
from pathlib import Path

from openshard.adapters.antigravity_hooks_install import (
    HOOK_EVENTS as ANTIGRAVITY_HOOK_EVENTS,
)
from openshard.adapters.antigravity_hooks_install import (
    HOOKS_RELPATH as ANTIGRAVITY_HOOKS_RELPATH,
)
from openshard.adapters.antigravity_hooks_install import (
    install_antigravity_hooks,
    installed_antigravity_events,
    load_antigravity_hooks,
    uninstall_antigravity_hooks,
)
from openshard.adapters.capture_agents import (
    AGENT_CLAUDE_CODE,
    AGENT_DEEP_AGENTS,
    AGENT_DEVIN,
    AGENT_DROID,
    AGENT_GOOSE,
    AGENT_MUSE_CODE,
    AGENT_PI,
)
from openshard.adapters.claude_hooks import _is_forbidden_capture_root
from openshard.adapters.claude_hooks_install import install_claude_hooks, uninstall_claude_hooks
from openshard.adapters.claude_workspace import unhooked_parent_warning
from openshard.adapters.codex_hooks_install import (
    HOOK_EVENTS as CODEX_HOOK_EVENTS,
)
from openshard.adapters.codex_hooks_install import (
    HOOKS_RELPATH as CODEX_HOOKS_RELPATH,
)
from openshard.adapters.codex_hooks_install import (
    install_codex_hooks,
    installed_codex_events,
    load_codex_hooks,
    uninstall_codex_hooks,
)
from openshard.adapters.codex_trust import (
    HOOKS_TRUST_NEXT_STEP,
    codex_hook_trust,
    codex_hooks_reviewed,
)
from openshard.adapters.cursor_hooks_install import (
    HOOK_EVENTS as CURSOR_HOOK_EVENTS,
)
from openshard.adapters.cursor_hooks_install import (
    HOOKS_RELPATH as CURSOR_HOOKS_RELPATH,
)
from openshard.adapters.cursor_hooks_install import (
    install_cursor_hooks,
    installed_cursor_events,
    load_cursor_hooks,
    uninstall_cursor_hooks,
)
from openshard.adapters.grok_build_hooks_install import (
    HOOK_EVENTS as GROK_BUILD_HOOK_EVENTS,
)
from openshard.adapters.grok_build_hooks_install import (
    HOOKS_RELPATH as GROK_BUILD_HOOKS_RELPATH,
)
from openshard.adapters.grok_build_hooks_install import (
    install_grok_build_hooks,
    installed_grok_build_events,
    load_grok_build_hooks,
    uninstall_grok_build_hooks,
)
from openshard.adapters.hermes_hooks_install import (
    HOOK_EVENTS as HERMES_HOOK_EVENTS,
)
from openshard.adapters.hermes_hooks_install import (
    approved_hermes_events,
    hermes_home,
    install_hermes_hooks,
    installed_hermes_events,
    load_hermes_config,
    uninstall_hermes_hooks,
)
from openshard.adapters.hermes_hooks_install import (
    config_path as hermes_config_path,
)
from openshard.adapters.hermes_hooks_install import (
    load_allowlist as load_hermes_allowlist,
)
from openshard.adapters.more_agent_hooks_install import (
    HOOK_FILES,
    cli_name,
    hook_specs,
    install_hooks,
    installed_hook_events,
    uninstall_hooks,
)
from openshard.adapters.opencode_plugin_install import (
    PLUGIN_RELPATH as OPENCODE_PLUGIN_RELPATH,
)
from openshard.adapters.opencode_plugin_install import (
    PLUGIN_VERSION,
    detect_plugin,
    install_opencode_plugin,
    uninstall_opencode_plugin,
)

AGENT_CODEX = "codex"
AGENT_OPENCODE = "opencode"
AGENT_CURSOR = "cursor"
AGENT_ANTIGRAVITY = "antigravity"
AGENT_HERMES = "hermes"
AGENT_GROK_BUILD = "grok_build"
SUPPORTED_AGENTS: tuple[str, ...] = (
    AGENT_CODEX, AGENT_OPENCODE, AGENT_CURSOR, AGENT_ANTIGRAVITY, AGENT_HERMES, AGENT_GROK_BUILD,
    AGENT_GOOSE, AGENT_DEEP_AGENTS, AGENT_PI, AGENT_DEVIN, AGENT_DROID, AGENT_MUSE_CODE,
)
# Agents ``openshard setup`` never configures on its own: their hooks live in a
# user-global file (Hermes: ``~/.hermes/config.yaml``), which is a bigger change
# than a repo-local file, so it happens only on an explicit
# ``openshard capture install <agent>``. Devin is here because its
# integration follows Devin's documentation and has not been tried for real yet.
EXPLICIT_INSTALL_ONLY: frozenset[str] = frozenset({AGENT_HERMES, AGENT_DEVIN})

# Executables that mean "this agent is installed", first found wins. Cursor
# is an IDE: its ``cursor`` shell command is added to PATH by the Windows
# installer but only on request on macOS/Linux, and ``cursor-agent`` is its
# CLI agent. Detection is PATH-only on purpose (deterministic, the same
# rule as every other agent); ``openshard capture install cursor`` works
# whether or not detection found it.
_CLI_NAMES: dict[str, tuple[str, ...]] = {
    AGENT_CODEX: ("codex",),
    AGENT_OPENCODE: ("opencode",),
    AGENT_CURSOR: ("cursor", "cursor-agent"),
    # Google Antigravity: ``agy`` is its CLI; ``antigravity`` is the IDE's
    # optional shell command. Same PATH-only rule as Cursor.
    AGENT_ANTIGRAVITY: ("agy", "antigravity"),
    AGENT_GROK_BUILD: ("grok",),
    AGENT_HERMES: ("hermes",),
    AGENT_GOOSE: ("goose",),
    AGENT_DEEP_AGENTS: ("dcode", "deepagents-code"),
    AGENT_PI: ("pi",),
    AGENT_DEVIN: ("devin",),
    AGENT_DROID: ("droid",),
    AGENT_MUSE_CODE: ("muse",),
}
_LABELS: dict[str, str] = {
    AGENT_CLAUDE_CODE: "Claude Code",
    AGENT_CODEX: "Codex", AGENT_OPENCODE: "OpenCode", AGENT_CURSOR: "Grok Build desktop app (formerly Cursor)",
    AGENT_ANTIGRAVITY: "Google Antigravity", AGENT_GROK_BUILD: "Grok Build",
    AGENT_HERMES: "Hermes Agent", AGENT_GOOSE: "Goose", AGENT_DEEP_AGENTS: "Deep Agents Code",
    AGENT_PI: "Pi", AGENT_DEVIN: "Devin", AGENT_DROID: "Factory Droid", AGENT_MUSE_CODE: "Muse Code",
}
_INSTALL_GUIDANCE: dict[str, str] = {
    AGENT_CODEX: "npm install -g @openai/codex",
    AGENT_OPENCODE: "npm install -g opencode-ai",
    AGENT_CURSOR: "install the Grok Build desktop app (formerly Cursor) and enable its `cursor` shell command",
    AGENT_ANTIGRAVITY: "install Google Antigravity or its `agy` CLI",
    AGENT_GROK_BUILD: "install Grok Build (the `grok` CLI)",
    AGENT_HERMES: "install Hermes Agent (https://hermes-agent.nousresearch.com)",
    AGENT_GOOSE: "install Goose",
    AGENT_DEEP_AGENTS: "pip install deepagents-code",
    AGENT_PI: "npm install -g @earendil-works/pi-coding-agent",
    AGENT_DEVIN: "install Devin's `devin` CLI",
    AGENT_DROID: "npm install -g droid",
    AGENT_MUSE_CODE: "install Muse Code (the `muse` CLI)",
}
# Agents whose "not found" message is not "install it": Cursor may well be
# installed without its shell command on PATH.
_SKIPPED_MESSAGES: dict[str, str] = {
    AGENT_CURSOR: (
        "The Grok Build desktop app (formerly Cursor) was not found on PATH (`cursor` / `cursor-agent`); "
        "skipped. If you use it, run `openshard capture install cursor` in this repository (or enable its "
        "`cursor` shell command and re-run `openshard setup`)."
    ),
    AGENT_ANTIGRAVITY: (
        "Google Antigravity not found on PATH (`agy` / `antigravity`); skipped. If you use the "
        "Antigravity IDE, run `openshard capture install antigravity` in this repository."
    ),
    AGENT_GROK_BUILD: (
        "Grok Build not found on PATH (`grok`); skipped. If you use it, install it and re-run "
        "`openshard setup`, or run `openshard capture install grok-build` in this repository."
    ),
    AGENT_HERMES: (
        "Hermes Agent not found on PATH (`hermes`); skipped. `openshard capture install hermes` "
        "still works."
    ),
}
_OPT_IN_MESSAGES: dict[str, str] = {
    AGENT_HERMES: (
        "Hermes Agent detected. `openshard setup` does not edit Hermes' user-global config "
        "(~/.hermes/config.yaml); run `openshard capture install hermes` in this repository to enable capture."
    ),
    AGENT_DEVIN: (
        "Devin detected. Recording Devin follows its documentation and has not been tried with a real Devin yet, "
        "so `openshard setup` leaves it to you: run `openshard capture install devin` in this repository to try it."
    ),
}


def agent_label(agent: str) -> str:
    return _LABELS.get(agent, agent)


# The capture record fields that mark a run as OpenCode-originated (see
# opencode_plugin / history.event). Either is sufficient evidence that the
# OpenCode plugin actually delivered events into this repository.
_OPENCODE_RECORD_MARKERS: tuple[tuple[str, str], ...] = (
    ("executor", "opencode_plugin"),
    ("import_source", "opencode"),
)
_RUNS_RELPATH = Path(".openshard") / "runs.jsonl"
_MAX_RUNS_SCAN_BYTES = 8 * 1024 * 1024


def opencode_capture_observed(repo_root: Path | None) -> bool | None:
    """Whether Openshard has an actual OpenCode capture recorded for *repo_root*.

    This is the difference between "the plugin file is installed" (structural)
    and "OpenCode has really delivered events here" (proven). It reads the
    repository's own ``.openshard/runs.jsonl`` -- persistent, per-repository,
    and impossible to fake without a real captured session -- and returns
    ``True`` if any recorded run is OpenCode-originated, ``False`` if the file
    exists but holds no such run, and ``None`` when it cannot tell (no history
    file yet, or it could not be read). Never raises.

    A ``False`` here next to an installed plugin is exactly the reported
    failure: OpenCode ran and edited the repo, but nothing was captured
    because the plugin never loaded (``--pure``, a desktop build that skips
    project plugins, a stalled dependency wait, or a stale plugin).
    """
    if repo_root is None:
        return None
    path = Path(repo_root) / _RUNS_RELPATH
    try:
        if not path.is_file():
            return None
        if path.stat().st_size > _MAX_RUNS_SCAN_BYTES:
            # Unusually large history: don't block doctor scanning it; treat as
            # "cannot cheaply prove" rather than risk a slow/again-unbounded read.
            return None
        import json as _json

        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = _json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and any(
                    entry.get(k) == v for k, v in _OPENCODE_RECORD_MARKERS
                ):
                    return True
        return False
    except OSError:
        return None


_GROK_BUILD_RECORD_MARKERS: tuple[tuple[str, str], ...] = (
    ("executor", "grok_build_hooks"),
    ("import_source", "grok_build"),
)


def _capture_observed(repo_root: Path | None, markers: tuple[tuple[str, str], ...]) -> bool | None:
    """``opencode_capture_observed``'s rule for any agent's record *markers*."""
    if repo_root is None:
        return None
    from openshard.history.shard import RECONSTRUCTED_EXECUTORS

    path = Path(repo_root) / _RUNS_RELPATH
    try:
        if not path.is_file() or path.stat().st_size > _MAX_RUNS_SCAN_BYTES:
            return None
        import json as _json

        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = _json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or entry.get("executor") in RECONSTRUCTED_EXECUTORS:
                    continue  # rebuilt from a transcript or imported: no hook delivered it
                if any(entry.get(k) == v for k, v in markers):
                    return True
        return False
    except OSError:
        return None


def agent_capture_observed(agent: str, repo_root: Path | None) -> bool | None:
    """Whether Openshard has an actual capture from *agent* recorded for *repo_root*.

    ``opencode_capture_observed``'s tri-state for any agent in the capture
    registry (``capture_agents``), matched on the executor and import source
    its records carry. A configured hook is structural evidence only: the
    command it names may never run (not on the PATH of the process that
    launches the agent, a sandbox that drops it, an agent that skips hooks
    until trusted or approved), and a hook that does not run leaves no trace.
    """
    try:
        from openshard.adapters.capture_agents import profile_for

        profile = profile_for(agent)
    except Exception:
        return None
    markers: tuple[tuple[str, str], ...] = tuple(
        (key, value) for key, value in (("executor", profile.executor), ("import_source", profile.import_source))
        if isinstance(value, str) and value
    )
    return _capture_observed(repo_root, markers) if markers else None


def grok_build_capture_observed(repo_root: Path | None) -> bool | None:
    """Whether Openshard has an actual Grok Build capture recorded for *repo_root*.

    Grok Build runs project hooks only once the folder is trusted, and a hook
    that does not run leaves no trace, so an installed hook file is structural
    evidence only. Same tri-state as ``opencode_capture_observed``.
    """
    return _capture_observed(repo_root, _GROK_BUILD_RECORD_MARKERS)


def _record_time(value: object) -> float | None:
    """A runs.jsonl ISO timestamp as epoch seconds (naive means UTC), or ``None``."""
    if not isinstance(value, str) or not value:
        return None
    from datetime import datetime

    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _codex_records(path: Path) -> tuple[list[float | None], bool]:
    """``(hook capture times, any imported Codex history)`` from one runs.jsonl."""
    import json as _json

    hook_times: list[float | None] = []
    imported = False
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                entry = _json.loads(line) if line.strip() else None
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            if entry.get("executor") == "codex_hooks" and entry.get("origin") != "historical_import":
                hook_times.append(_record_time(entry.get("timestamp")))
            elif entry.get("import_source") == "codex" or entry.get("executor") == "codex_history_import":
                imported = True
    return hook_times, imported


def codex_capture_evidence(repo_root: Path | None) -> tuple[bool | None, str | None]:
    """``(observed, reason)``: is there a Codex hook capture newer than the hooks file?

    Codex pins each project hook by hash and may stop running a hook whose
    file changed until it is reviewed again, so a capture recorded before
    ``.codex/hooks.json`` last changed proves nothing about the hooks in place
    now. Imported Codex history (``openshard ingest``) never proves the hooks
    ran. ``observed`` keeps ``opencode_capture_observed``'s tri-state;
    ``reason`` says in plain words why an existing Codex record does not count.
    Never raises.
    """
    if repo_root is None:
        return None, None
    path = Path(repo_root) / _RUNS_RELPATH
    try:
        if not path.is_file() or path.stat().st_size > _MAX_RUNS_SCAN_BYTES:
            return None, None
        hooks_mtime = (Path(repo_root) / CODEX_HOOKS_RELPATH).stat().st_mtime
        hook_times, imported = _codex_records(path)
    except (OSError, ValueError):  # ValueError: undecodable bytes in the history file
        return None, None
    known = [t for t in hook_times if t is not None]
    if any(t >= hooks_mtime for t in known):
        return True, None
    if known:
        from datetime import datetime

        last = datetime.fromtimestamp(max(known), tz=UTC).strftime("%Y-%m-%d %H:%M UTC")
        return False, (
            f"last captured {last}, before the Codex hooks were last changed; "
            "run one Codex task to re-verify"
        )
    if hook_times:
        return False, "a Codex capture is recorded but its time is unreadable; run one Codex task to verify"
    if imported:
        return False, "only imported Codex history found; run one Codex task to verify"
    return False, None


def detect_agent_cli(agent: str) -> tuple[bool, str | None]:
    """``(available, path)`` for the agent's CLI on PATH. Never raises."""
    if agent == AGENT_CLAUDE_CODE:
        from openshard.adapters.claude_mcp_install import detect_claude_cli

        availability = detect_claude_cli()
        return availability.available, availability.path
    names = _CLI_NAMES.get(agent)
    if not names:
        return False, None
    for name in names:
        try:
            found = shutil.which(name)
        except Exception:
            found = None
        if found:
            return True, found
    return False, None


@dataclass
class AgentIntegrationStatus:
    agent: str
    cli_available: bool
    cli_path: str | None
    repo_root: Path | None
    # "openshard" (configured), "partial" (some events / stale port),
    # "custom" (a user-owned file blocks install), "absent", "error"
    state: str
    detail: str
    config_relpath: str
    events_installed: list[str] = field(default_factory=list)
    events_missing: list[str] = field(default_factory=list)
    config_error: str | None = None
    port: int | None = None  # port an installed OpenCode plugin targets
    capture_port_mismatch: bool = False
    # v0.4.5: whether an actual capture from this agent has been recorded for
    # this repository (proof of delivery, not just of a config file). True /
    # False / None (unknown -- not applicable or could not tell). Set for every
    # agent whose integration is fully configured: a plugin can fail to load
    # and a hook command can fail to run, and neither leaves a trace.
    capture_observed: bool | None = None
    # Codex only: why existing records do not prove capture (stale or imported only).
    capture_unverified_reason: str | None = None
    # Codex only: whether Codex trusts the project (or every hook): "trusted","untrusted",
    # "partial" or "unknown" (None for other agents).
    hooks_trust: str | None = None
    # Codex only: "reviewed"/"unreviewed"/"unknown" /hooks approval; Codex skips an unapproved hook.
    hooks_review: str | None = None

    @property
    def configured(self) -> bool:
        return self.state == "openshard" and not self.capture_port_mismatch

    @property
    def capture_verified(self) -> bool:
        """Configured *and* proven to deliver (a real capture exists)."""
        return self.configured and self.capture_observed is True

    @property
    def trust_blocker(self) -> str | None:
        """Why no session can be captured yet: the person has not approved the hooks in the agent."""
        if self.hooks_trust in ("untrusted", "partial") or self.hooks_review == "unreviewed":
            from openshard.adapters.codex_trust import HOOKS_TRUST_NEXT_STEP

            return HOOKS_TRUST_NEXT_STEP
        return None

    def to_dict(self) -> dict:
        return {
            "agent": self.agent,
            "cli_available": self.cli_available,
            "cli_path": self.cli_path,
            "configured": self.configured,
            "capture_observed": self.capture_observed,
            "capture_verified": self.capture_verified,
            "capture_unverified_reason": self.capture_unverified_reason,
            "state": self.state,
            "detail": self.detail,
            "config_path": self.config_relpath,
            "events_installed": self.events_installed,
            "events_missing": self.events_missing,
            "config_error": self.config_error,
            "port": self.port,
            "capture_port_mismatch": self.capture_port_mismatch,
            "hooks_trust": self.hooks_trust,
            "hooks_review": self.hooks_review,
        }


def detect_codex_integration(repo_root: Path | None) -> AgentIntegrationStatus:
    """Read-only snapshot of the Codex hook integration for *repo_root*."""
    available, path = detect_agent_cli(AGENT_CODEX)
    rel = CODEX_HOOKS_RELPATH.as_posix()
    if repo_root is None:
        return AgentIntegrationStatus(
            AGENT_CODEX, available, path, None, "absent", "Not checked (no repository).", rel,
            events_missing=list(CODEX_HOOK_EVENTS),
        )
    config, err = load_codex_hooks(repo_root)
    if err or config is None:
        return AgentIntegrationStatus(
            AGENT_CODEX, available, path, repo_root, "error", err or "unreadable", rel,
            events_missing=list(CODEX_HOOK_EVENTS), config_error=err,
        )
    installed = installed_codex_events(config)
    missing = [e for e in CODEX_HOOK_EVENTS if e not in installed]
    if not installed:
        state, detail = "absent", "not configured"
    elif missing:
        state, detail = "partial", f"hooks missing for {', '.join(missing)}; run `openshard setup`"
    else:
        state, detail = "openshard", f"configured ({rel})"
    observed, unverified_reason = codex_capture_evidence(repo_root) if state == "openshard" else (None, None)
    return AgentIntegrationStatus(
        AGENT_CODEX, available, path, repo_root, state, detail, rel,
        events_installed=installed, events_missing=missing,
        capture_observed=observed, capture_unverified_reason=unverified_reason,
        hooks_trust=codex_hook_trust(repo_root) if installed else None,
        hooks_review=codex_hooks_reviewed(repo_root) if installed else None,
    )


def detect_opencode_integration(
    repo_root: Path | None,
    *,
    service_port: int | None = None,
    capture_observed: bool | None = None,
) -> AgentIntegrationStatus:
    """Read-only snapshot of the OpenCode plugin integration for *repo_root*.

    *capture_observed* is the evidence (from ``opencode_capture_observed``)
    that OpenCode has actually delivered events here; when the plugin is
    installed but nothing has been captured, the detail says so rather than
    implying the integration works. It is looked up here when not supplied.
    """
    available, path = detect_agent_cli(AGENT_OPENCODE)
    rel = OPENCODE_PLUGIN_RELPATH.as_posix()
    if repo_root is None:
        return AgentIntegrationStatus(
            AGENT_OPENCODE, available, path, None, "absent", "Not checked (no repository).", rel,
        )
    found = detect_plugin(repo_root)
    if found.get("error"):
        return AgentIntegrationStatus(
            AGENT_OPENCODE, available, path, repo_root, "error", str(found["error"]), rel,
            config_error=str(found["error"]),
        )
    if capture_observed is None:
        capture_observed = opencode_capture_observed(repo_root)
    state = str(found.get("state"))
    port = found.get("port")
    version = found.get("version")
    mismatch = False
    capability_state = str(found.get("capability_state") or "n/a")
    if state == "openshard":
        if found.get("legacy_ts"):
            # Only the pre-0.4.5 TypeScript plugin is present. It loads under the
            # Bun CLI but not under OpenCode Desktop's Node, so say exactly that
            # rather than a generic "older version".
            state, detail = "partial", (
                "plugin is the pre-0.4.5 TypeScript file (.opencode/plugins/openshard.ts), which "
                "OpenCode Desktop cannot load; run `openshard setup` to replace it with openshard.js"
            )
        elif found.get("legacy_ts_also_present"):
            # The installer only leaves an Openshard .ts next to the .js when
            # git tracks it. OpenCode's CLI loads both -> every event twice.
            state, detail = "partial", (
                "both .opencode/plugins/openshard.js and the pre-0.4.5 openshard.ts are present, so "
                "OpenCode loads the plugin twice (double capture); openshard.ts is tracked by git, so "
                "`git rm .opencode/plugins/openshard.ts` and commit"
            )
        elif version != PLUGIN_VERSION:
            state, detail = "partial", "older plugin version; run `openshard setup` to update it"
        elif capability_state in ("missing", "stale"):
            state, detail = "partial", (
                "plugin carries no valid capture credential (its events are refused by the service); "
                "run `openshard setup` to rewrite it"
            )
        elif capture_observed is True:
            detail = f"configured ({rel}); OpenCode capture verified in this repository"
        elif capture_observed is False:
            # The reported failure: the plugin file is present and valid but no
            # OpenCode session has ever been captured here. Say what is proven
            # and what is not, and name the likely reason -- Openshard cannot
            # make OpenCode load the plugin, so "the file exists" is not "it works".
            detail = (
                f"plugin installed ({rel}) but no OpenCode capture recorded here yet. Run an OpenCode "
                "session in this repository to verify. If a completed session still records nothing, "
                "OpenCode is not loading the plugin (e.g. `--pure`, an OpenCode build that cannot load "
                "it, or a stale plugin) -- re-run `openshard setup`."
            )
        else:
            detail = f"configured ({rel})"
        mismatch = service_port is not None and port is not None and port != service_port
    elif state == "custom":
        detail = f"{rel} exists but is not Openshard's plugin; move it aside to enable capture"
    else:
        detail = "not configured"
    return AgentIntegrationStatus(
        AGENT_OPENCODE, available, path, repo_root, state, detail, rel,
        port=port if isinstance(port, int) else None, capture_port_mismatch=mismatch,
        capture_observed=capture_observed if state in ("openshard", "partial") else None,
    )


def detect_cursor_integration(repo_root: Path | None) -> AgentIntegrationStatus:
    """Read-only snapshot of the Cursor hook integration for *repo_root*."""
    available, path = detect_agent_cli(AGENT_CURSOR)
    rel = CURSOR_HOOKS_RELPATH.as_posix()
    if repo_root is None:
        return AgentIntegrationStatus(
            AGENT_CURSOR, available, path, None, "absent", "Not checked (no repository).", rel,
            events_missing=list(CURSOR_HOOK_EVENTS),
        )
    config, err = load_cursor_hooks(repo_root)
    if err or config is None:
        return AgentIntegrationStatus(
            AGENT_CURSOR, available, path, repo_root, "error", err or "unreadable", rel,
            events_missing=list(CURSOR_HOOK_EVENTS), config_error=err,
        )
    installed = installed_cursor_events(config)
    missing = [e for e in CURSOR_HOOK_EVENTS if e not in installed]
    if not installed:
        state, detail = "absent", "not configured"
    elif missing:
        state, detail = "partial", f"hooks missing for {', '.join(missing)}; run `openshard capture install cursor`"
    else:
        state, detail = "openshard", f"configured ({rel})"
    return AgentIntegrationStatus(
        AGENT_CURSOR, available, path, repo_root, state, detail, rel,
        events_installed=installed, events_missing=missing,
        capture_observed=agent_capture_observed(AGENT_CURSOR, repo_root) if state == "openshard" else None,
    )


def detect_antigravity_integration(repo_root: Path | None) -> AgentIntegrationStatus:
    """Read-only snapshot of the Google Antigravity hook integration for *repo_root*."""
    available, path = detect_agent_cli(AGENT_ANTIGRAVITY)
    rel = ANTIGRAVITY_HOOKS_RELPATH.as_posix()
    if repo_root is None:
        return AgentIntegrationStatus(
            AGENT_ANTIGRAVITY, available, path, None, "absent", "Not checked (no repository).", rel,
            events_missing=list(ANTIGRAVITY_HOOK_EVENTS),
        )
    config, err = load_antigravity_hooks(repo_root)
    if err or config is None:
        return AgentIntegrationStatus(
            AGENT_ANTIGRAVITY, available, path, repo_root, "error", err or "unreadable", rel,
            events_missing=list(ANTIGRAVITY_HOOK_EVENTS), config_error=err,
        )
    installed = installed_antigravity_events(config)
    missing = [e for e in ANTIGRAVITY_HOOK_EVENTS if e not in installed]
    if not installed:
        state, detail = "absent", "not configured"
    elif missing:
        state, detail = (
            "partial", f"hooks missing for {', '.join(missing)}; run `openshard capture install antigravity`",
        )
    else:
        state, detail = "openshard", f"configured ({rel})"
    return AgentIntegrationStatus(
        AGENT_ANTIGRAVITY, available, path, repo_root, state, detail, rel,
        events_installed=installed, events_missing=missing,
        capture_observed=agent_capture_observed(AGENT_ANTIGRAVITY, repo_root) if state == "openshard" else None,
    )


def detect_grok_build_integration(repo_root: Path | None) -> AgentIntegrationStatus:
    """Read-only snapshot of the Grok Build hook integration for *repo_root*."""
    available, path = detect_agent_cli(AGENT_GROK_BUILD)
    rel = GROK_BUILD_HOOKS_RELPATH.as_posix()
    if repo_root is None:
        return AgentIntegrationStatus(
            AGENT_GROK_BUILD, available, path, None, "absent", "Not checked (no repository).", rel,
            events_missing=list(GROK_BUILD_HOOK_EVENTS),
        )
    config, err = load_grok_build_hooks(repo_root)
    if err or config is None:
        return AgentIntegrationStatus(
            AGENT_GROK_BUILD, available, path, repo_root, "error", err or "unreadable", rel,
            events_missing=list(GROK_BUILD_HOOK_EVENTS), config_error=err,
        )
    installed = installed_grok_build_events(config)
    missing = [e for e in GROK_BUILD_HOOK_EVENTS if e not in installed]
    if not installed:
        state, detail = "absent", "not configured"
    elif missing:
        state, detail = (
            "partial", f"hooks missing for {', '.join(missing)}; run `openshard capture install grok-build`",
        )
    else:
        state, detail = "openshard", f"configured ({rel})"
    return AgentIntegrationStatus(
        AGENT_GROK_BUILD, available, path, repo_root, state, detail, rel,
        events_installed=installed, events_missing=missing,
        capture_observed=grok_build_capture_observed(repo_root) if state == "openshard" else None,
)


def detect_hermes_integration(repo_root: Path | None) -> AgentIntegrationStatus:
    """Read-only snapshot of the Hermes Agent hook integration.

    The hooks live in Hermes' user-global ``config.yaml`` and only count once
    Hermes has approved them, and a repository is captured only when it has
    opted in (an ``.openshard/`` directory) -- each of those has its own
    "partial" reason so the doctor can say exactly what is missing.
    """
    available, path = detect_agent_cli(AGENT_HERMES)
    home = hermes_home()
    rel = str(hermes_config_path(home))
    config, err = load_hermes_config(home)
    if err or config is None:
        return AgentIntegrationStatus(
            AGENT_HERMES, available, path, repo_root, "error", err or "unreadable", rel,
            events_missing=list(HERMES_HOOK_EVENTS), config_error=err,
        )
    installed = installed_hermes_events(config)
    missing = [e for e in HERMES_HOOK_EVENTS if e not in installed]
    if not installed:
        return AgentIntegrationStatus(
            AGENT_HERMES, available, path, repo_root, "absent", "not configured", rel,
            events_missing=missing,
        )
    if missing:
        return AgentIntegrationStatus(
            AGENT_HERMES, available, path, repo_root, "partial",
            f"hooks missing for {', '.join(missing)}; run `openshard capture install hermes`", rel,
            events_installed=installed, events_missing=missing,
        )
    allowlist, aerr = load_hermes_allowlist(home)
    approved = approved_hermes_events(allowlist) if allowlist is not None else []
    unapproved = [e for e in installed if e not in approved]
    if aerr or unapproved:
        detail = aerr or (
            "Hermes has not approved the hooks yet (it skips unapproved shell hooks); "
            "run `openshard capture install hermes`"
        )
        return AgentIntegrationStatus(
            AGENT_HERMES, available, path, repo_root, "partial", detail, rel,
            events_installed=installed, events_missing=[], config_error=aerr,
        )
    if os.environ.get("HERMES_SAFE_MODE", "").strip().lower() in ("1", "true", "yes", "on"):
        return AgentIntegrationStatus(
            AGENT_HERMES, available, path, repo_root, "partial",
            "HERMES_SAFE_MODE is set in this environment, so Hermes skips every shell hook", rel,
            events_installed=installed, events_missing=[],
        )
    if repo_root is not None and not (Path(repo_root) / ".openshard").is_dir():
        return AgentIntegrationStatus(
            AGENT_HERMES, available, path, repo_root, "partial",
            "configured (user-global), but this repository has not opted in (no .openshard/ directory), "
            "so Hermes sessions here are not captured; run `openshard capture install hermes` here",
            rel, events_installed=installed, events_missing=[],
        )
    return AgentIntegrationStatus(
        AGENT_HERMES, available, path, repo_root, "openshard", f"configured ({rel})", rel,
        events_installed=installed, events_missing=[],
        capture_observed=agent_capture_observed(AGENT_HERMES, repo_root),
    )


def detect_hooks_integration(agent: str, repo_root: Path | None) -> AgentIntegrationStatus:
    """Read-only snapshot of a ``more_agent_hooks_install`` agent (Goose, Deep Agents Code, Pi, Devin)."""
    available, path = detect_agent_cli(agent)
    rel = HOOK_FILES[agent].relpath.as_posix()
    events = [spec.event for spec in hook_specs(agent)]
    if repo_root is None:
        return AgentIntegrationStatus(agent, available, path, None, "absent", "Not checked (no repository).", rel,
                                      events_missing=events)
    installed, err = installed_hook_events(agent, repo_root)
    missing = [e for e in events if e not in installed]
    if err:
        state, detail = "error", err
    elif not installed:
        state, detail = "absent", "not configured"
    elif missing:
        state, detail = "partial", f"hooks missing for {', '.join(missing)}; run `openshard capture install {cli_name(agent)}`"
    else:
        state, detail = "openshard", f"configured ({rel})"
    return AgentIntegrationStatus(
        agent, available, path, repo_root, state, detail, rel,
        events_installed=installed, events_missing=missing, config_error=err,
        capture_observed=agent_capture_observed(agent, repo_root) if state == "openshard" else None,
    )


def detect_agent_integrations(repo_root: Path | None, *, service_port: int | None = None) -> dict[str, AgentIntegrationStatus]:
    return {
        AGENT_CODEX: detect_codex_integration(repo_root),
        AGENT_OPENCODE: detect_opencode_integration(repo_root, service_port=service_port),
        AGENT_CURSOR: detect_cursor_integration(repo_root),
        AGENT_ANTIGRAVITY: detect_antigravity_integration(repo_root),
        AGENT_GROK_BUILD: detect_grok_build_integration(repo_root),
        AGENT_HERMES: detect_hermes_integration(repo_root),
        **{agent: detect_hooks_integration(agent, repo_root) for agent in HOOK_FILES},
    }


@dataclass
class AgentSetupResult:
    agent: str
    cli_available: bool
    cli_path: str | None
    # "installed" | "updated" | "already_installed" | "skipped_existing" | "error" | "skipped" (CLI absent)
    status: str
    message: str
    warnings: list[str] = field(default_factory=list)
    events: dict[str, str] = field(default_factory=dict)
    next_steps: list[str] = field(default_factory=list)

    @property
    def configured(self) -> bool:
        return self.status in ("installed", "updated", "already_installed")

    def to_dict(self) -> dict:
        return {
            "agent": self.agent,
            "cli_available": self.cli_available,
            "cli_path": self.cli_path,
            "status": self.status,
            "configured": self.configured,
            "message": self.message,
            "warnings": self.warnings,
            "events": self.events,
            "next_steps": self.next_steps,
        }


def install_agent(agent: str, *, repo_root: Path | None, port: int | None = None) -> AgentSetupResult:
    """Configure one agent's capture integration for *repo_root* (idempotent). Never raises.

    *repo_root* may be ``None`` only for an agent configured user-globally
    (Hermes); every other agent's files live inside a repository.
    """
    available, path = detect_agent_cli(agent)
    if agent == AGENT_HERMES:
        return _install_hermes(repo_root, available, path)
    if repo_root is None:
        return AgentSetupResult(agent, available, path, "error", "a repository is required")
    steps: list[str]
    if agent == AGENT_CLAUDE_CODE:
        result = install_claude_hooks(repo_root=repo_root, port=port)
        steps = ["Capture hooks are configured; this command does not install the Claude CLI or MCP server."]
        if result.status != "error" and (parent_warning := unhooked_parent_warning(repo_root)) is not None:
            result.warnings.append(parent_warning)
    elif agent == AGENT_CODEX:
        result = install_codex_hooks(repo_root=repo_root)
        steps = []
        # Said unless an approval is on record: with no readable Codex config there is none to show.
        if result.status != "error" and not (
            codex_hook_trust(repo_root) == "trusted" and codex_hooks_reviewed(repo_root) == "reviewed"
        ):
            steps.append(HOOKS_TRUST_NEXT_STEP)
    elif agent == AGENT_OPENCODE:
        result = install_opencode_plugin(repo_root=repo_root, port=port)
        steps = []
        if result.status == "skipped_existing":
            steps.append(result.message)
    elif agent == AGENT_CURSOR:
        result = install_cursor_hooks(repo_root=repo_root)
        steps = []
        if result.status in ("installed", "updated"):
            steps.append("The desktop app reloads .cursor/hooks.json automatically; no restart is needed.")
    elif agent == AGENT_ANTIGRAVITY:
        result = install_antigravity_hooks(repo_root=repo_root)
        steps = []
        if result.status in ("installed", "updated"):
            steps.append(
                "Open this repository as an Antigravity workspace (or run `agy` in it); "
                "restart Antigravity if it is already running."
            )
    elif agent == AGENT_GROK_BUILD:
        result = install_grok_build_hooks(repo_root=repo_root)
        steps = []
        if result.status in ("installed", "updated", "already_installed"):
            steps.append(
                "Grok Build runs project hooks only for trusted folders: in this repository run "
                "`/hooks-trust` inside Grok Build, or launch it with `--trust`. Restart Grok Build "
                "if it is already running."
            )
    elif agent in HOOK_FILES:
        result = install_hooks(agent, repo_root=repo_root)
        steps = [HOOK_FILES[agent].next_step] if result.status in ("installed", "updated", "already_installed") else []
    else:
        return AgentSetupResult(agent, available, path, "error", f"unknown agent {agent!r}")
    if result.status == "error":
        steps.append(result.message)
    return AgentSetupResult(
        agent, available, path, result.status, result.message,
        warnings=list(result.warnings), events=dict(result.events), next_steps=steps,
    )


def _install_hermes(repo_root: Path | None, available: bool, path: str | None) -> AgentSetupResult:
    """Hermes' hooks are user-global (no repository needed to install them)."""
    result = install_hermes_hooks()
    steps: list[str] = []
    if result.status in ("installed", "updated", "already_installed") and repo_root is not None:
        # The hooks fire in every directory Hermes runs in; a repository is
        # captured only once it has opted in with an ``.openshard/`` directory.
        # The user's home directory (or an ancestor) is never such a repository,
        # even when it happens to be a git repository.
        try:
            if _is_forbidden_capture_root(Path(repo_root)):
                raise OSError("the home directory is never captured")
            (Path(repo_root) / ".openshard").mkdir(exist_ok=True)
        except OSError as exc:
            result.warnings.append(
                f"Could not create .openshard/ in this repository ({type(exc).__name__}); "
                "Hermes sessions here will not be captured until it exists."
            )
    if result.status in ("installed", "updated"):
        steps.append(
            "Start a new Hermes session (Hermes registers shell hooks when a session starts). "
            "Hermes is captured in git repositories that have an .openshard/ directory; "
            "run `openshard capture install hermes` in each repository you want captured."
        )
    if result.status == "error":
        steps.append(result.message)
    return AgentSetupResult(
        AGENT_HERMES, available, path, result.status, result.message,
        warnings=list(result.warnings), events=dict(result.events), next_steps=steps,
    )


def uninstall_agent(agent: str, *, repo_root: Path | None) -> AgentSetupResult:
    """Remove one agent's Openshard-owned capture integration. Never raises."""
    available, path = detect_agent_cli(agent)
    if agent == AGENT_HERMES:
        result = uninstall_hermes_hooks()
        return AgentSetupResult(
            agent, available, path, result.status, result.message,
            warnings=list(result.warnings), events=dict(result.events),
        )
    if repo_root is None:
        return AgentSetupResult(agent, available, path, "error", "a repository is required")
    if agent == AGENT_CLAUDE_CODE:
        result = uninstall_claude_hooks(repo_root=repo_root)
    elif agent == AGENT_CODEX:
        result = uninstall_codex_hooks(repo_root=repo_root)
    elif agent == AGENT_OPENCODE:
        result = uninstall_opencode_plugin(repo_root=repo_root)
    elif agent == AGENT_CURSOR:
        result = uninstall_cursor_hooks(repo_root=repo_root)
    elif agent == AGENT_ANTIGRAVITY:
        result = uninstall_antigravity_hooks(repo_root=repo_root)
    elif agent == AGENT_GROK_BUILD:
        result = uninstall_grok_build_hooks(repo_root=repo_root)
    elif agent in HOOK_FILES:
        result = uninstall_hooks(agent, repo_root=repo_root)
    else:
        return AgentSetupResult(agent, available, path, "error", f"unknown agent {agent!r}")
    return AgentSetupResult(
        agent, available, path, result.status, result.message,
        warnings=list(result.warnings), events=dict(result.events),
    )


def setup_detected_agents(
    *, repo_root: Path, port: int | None = None, include: tuple[str, ...] = (),
) -> dict[str, AgentSetupResult]:
    """Configure detected agents and explicitly requested project integrations.

    User-global hooks still require their own installer. Returns one result per supported agent
    (``status="skipped"`` when the CLI is absent and the agent was not requested).
    """
    results: dict[str, AgentSetupResult] = {}
    for agent in SUPPORTED_AGENTS:
        available, path = detect_agent_cli(agent)
        if not available and agent not in include:
            message = _SKIPPED_MESSAGES.get(agent) or (
                f"{agent_label(agent)} CLI not found on PATH; skipped (install it, e.g. "
                f"`{_INSTALL_GUIDANCE[agent]}`, then re-run `openshard setup`)."
            )
            results[agent] = AgentSetupResult(agent, False, None, "skipped", message)
            continue
        if agent in EXPLICIT_INSTALL_ONLY:
            results[agent] = AgentSetupResult(
                agent, available, path, "skipped_optin", _OPT_IN_MESSAGES[agent],
                next_steps=[_OPT_IN_MESSAGES[agent]],
            )
            continue
        results[agent] = install_agent(agent, repo_root=repo_root, port=port)
    return results
