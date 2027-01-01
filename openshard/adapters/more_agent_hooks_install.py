"""Install Openshard's hooks for Goose, Deep Agents Code, Pi, Devin, Droid and Muse Code, inside one repository.

=================  ==========================================  =======================================
Agent              File                                        Written as
=================  ==========================================  =======================================
Goose              ``.agents/plugins/openshard/``              Openshard's own plugin folder
Deep Agents Code   ``.deepagents/hooks.json``                  merged beside the person's own hooks
Pi                 ``.pi/extensions/openshard.js``             Openshard's own file
Devin              ``.devin/hooks.v1.json``                    merged beside the person's own hooks
Factory Droid      ``.factory/settings.local.json``            merged beside the person's own settings
Muse Code          ``.muse/hooks.json``                        merged beside the person's own hooks
=================  ==========================================  =======================================

Every hook runs ``openshard hooks <agent> --event <Event>``. Only events that
report what happened are installed, never one that can stop or allow a tool. A
file that cannot be parsed, or that sits at Openshard's path but isn't
Openshard's, is left alone. A file Openshard creates goes in
``.git/info/exclude``, so it is never committed by accident.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from openshard.adapters.capture_agents import (
    AGENT_DEEP_AGENTS,
    AGENT_DEVIN,
    AGENT_DROID,
    AGENT_GOOSE,
    AGENT_MUSE_CODE,
    AGENT_PI,
    AGENT_PROFILES,
)
from openshard.adapters.claude_hooks_install import (
    TRANSPORT_COMMAND,
    ClaudeHooksInstallResult,
    HookSpec,
    _read_settings,
    _write_settings,
    ensure_local_settings_ignored,
    installed_events,
    merge_openshard_hooks,
    remove_openshard_hooks,
)

HOOK_SPECS: tuple[HookSpec, ...] = (
    HookSpec("SessionStart", None, 15, TRANSPORT_COMMAND),  # starts the capture service when needed
    HookSpec("UserPromptSubmit", None, 5, TRANSPORT_COMMAND),
    HookSpec("PostToolUse", None, 5, TRANSPORT_COMMAND),
    HookSpec("PostToolUseFailure", None, 5, TRANSPORT_COMMAND),
    HookSpec("Stop", None, 5, TRANSPORT_COMMAND),
    HookSpec("SessionEnd", None, 5, TRANSPORT_COMMAND),
)


def hook_specs(agent: str) -> tuple[HookSpec, ...]:
    """The events installed for *agent*."""
    if agent in (AGENT_DROID, AGENT_DEVIN):  # they have no such event; Droid warns on every run about it
        return tuple(s for s in HOOK_SPECS if s.event != "PostToolUseFailure")
    if agent == AGENT_MUSE_CODE:
        return (*HOOK_SPECS, HookSpec("PostLLMCall", None, 5, TRANSPORT_COMMAND))
    return HOOK_SPECS


PI_MARKER = "// openshard-pi-extension v1"
PI_EXTENSION = PI_MARKER + r"""
// Written by `openshard capture install pi`; `openshard capture uninstall pi` removes it.
// Tells Openshard what Pi did, so the session gets a Receipt. It only watches: no handler
// returns anything, and it sends no file content, command output or reply text.
import { spawn } from "node:child_process";

const KEPT = 4000;
let queue = Promise.resolve();

function send(doc) {
  queue = queue.then(() => new Promise((done) => {
    try {
      const args = ["hooks", "pi", ...(doc.event === "SessionEnd" ? ["--no-spawn"] : [])];
      const child = spawn("openshard", args, { stdio: ["pipe", "ignore", "ignore"], windowsHide: true });
      const timer = setTimeout(() => { child.kill(); done(); }, 15000);
      const finish = () => { clearTimeout(timer); done(); };
      child.on("error", finish);
      child.on("close", finish);
      child.stdin.on("error", () => {});
      child.stdin.end(JSON.stringify(doc));
    } catch { done(); }
  }));
  return queue;
}

function about(event, ctx) {
  const doc = { event, cwd: ctx.cwd };
  try { doc.session_id = ctx.sessionManager.getSessionId(); } catch {}
  if (ctx.model) { doc.model = ctx.model.id; doc.provider = ctx.model.provider; }
  return doc;
}

export default function (pi) {
  let replies = 0;
  pi.on("session_start", (e, ctx) => { send({ ...about("SessionStart", ctx), source: e.reason }); });
  pi.on("input", (e, ctx) => {
    if (e.source === "extension") return;  // another extension's text, not the person's
    send({ ...about("UserPromptSubmit", ctx), prompt: String(e.text ?? "").slice(0, KEPT),
           while_busy: Boolean(e.streamingBehavior) });
  });
  pi.on("tool_result", (e, ctx) => {
    const input = e.input ?? {};
    const code = e.structuredContent?.exit_code;
    send({ ...about(e.isError ? "PostToolUseFailure" : "PostToolUse", ctx), tool_name: e.toolName,
           tool_input: { path: input.path, command: input.command },
           ...(Number.isInteger(code) ? { exit_code: code } : {}) });
  });
  pi.on("message_end", (e, ctx) => {
    const m = e.message;
    if (m?.role !== "assistant" || !m.usage) return;
    const u = m.usage;
    replies += 1;
    send({ ...about("Usage", ctx), model: m.model, provider: m.provider,
           message_key: `${m.timestamp ?? 0}-${replies}`,
           usage: { input: u.input, output: u.output, cache_read: u.cacheRead, cache_write: u.cacheWrite,
                    cost: u.cost?.total } });
  });
  pi.on("agent_settled", (e, ctx) => send(about(e.aborted ? "Interrupt" : "Stop", ctx)));
  pi.on("session_shutdown", (e, ctx) => send({ ...about("SessionEnd", ctx), reason: e.reason }));
}
"""


@dataclass(frozen=True)
class HookFile:
    relpath: Path
    wrapped: bool = True  # False: the whole file is the hooks object (Devin)
    owned: Path | None = None  # a folder that is Openshard's alone (Goose's plugin)
    next_step: str = ""


HOOK_FILES: dict[str, HookFile] = {
    AGENT_GOOSE: HookFile(
        Path(".agents/plugins/openshard/hooks/hooks.json"), owned=Path(".agents/plugins/openshard"),
        next_step="Start a new Goose session. On Windows, Goose runs hooks through `sh`, which Git for Windows provides.",
    ),
    AGENT_DEEP_AGENTS: HookFile(
        Path(".deepagents/hooks.json"),
        next_step="Deep Agents Code runs a project's hooks only once you trust the folder: accept its prompt, "
                  "or pass `--trust-project-hooks` when you use `dcode -n`.",
    ),
    AGENT_PI: HookFile(
        Path(".pi/extensions/openshard.js"),
        next_step="Pi loads a project's extensions only once you trust the folder: accept its prompt, "
                  "or pass `--approve` when you use `pi -p`.",
    ),
    AGENT_DEVIN: HookFile(
        Path(".devin/hooks.v1.json"), wrapped=False,
        next_step="Start a new Devin CLI session here with openshard on PATH. Check /hooks for "
                  "Openshard, run a task, then check `openshard last`. This project file does not "
                  "configure cloud plugins. Live capture is unverified.",
    ),
    AGENT_DROID: HookFile(
        Path(".factory/settings.local.json"),
        next_step="Start a new Droid session. If Droid asks whether you trust the folder, accept, or it skips the hooks.",
    ),
    AGENT_MUSE_CODE: HookFile(
        Path(".muse/hooks.json"),
        next_step="Muse Code runs a project's hooks only once you trust the folder: accept its prompt, "
                  "or pass `--trust-workspace` to `muse exec`.",
    ),
}


def cli_name(agent: str) -> str:
    return agent.replace("_", "-")


def _command(agent: str) -> str:
    return f"openshard hooks {cli_name(agent)}"


def _entry(agent: str, spec: HookSpec) -> dict:
    command = f"{_command(agent)} --event {spec.event}"
    if spec.event == "SessionEnd":
        command += " --no-spawn"  # the session is over: never start a service for it
    return {"type": "command", "command": command, "timeout": spec.timeout}


def _is_ours(agent: str, hook: object) -> bool:
    command = hook.get("command") if isinstance(hook, dict) else None
    return isinstance(command, str) and command.strip().startswith(_command(agent) + " ")


def _load(agent: str, root: Path) -> tuple[dict | None, str | None]:
    """The hooks file in the ``{"hooks": {...}}`` layout the shared helpers read."""
    spec = HOOK_FILES[agent]
    data, error = _read_settings(root / spec.relpath)
    return (data if spec.wrapped or data is None else {"hooks": data}), error


def _save(agent: str, root: Path, settings: dict) -> None:
    spec = HOOK_FILES[agent]
    _write_settings(root / spec.relpath, settings if spec.wrapped else settings.get("hooks") or {})


def installed_hook_events(agent: str, repo_root: Path) -> tuple[list[str], str | None]:
    """``(events installed, error)`` for *agent* in *repo_root*. Read-only."""
    if agent == AGENT_PI:
        path = Path(repo_root) / HOOK_FILES[agent].relpath
        try:
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
        except (OSError, UnicodeDecodeError) as exc:
            return [], f"Could not read {path.name}: {type(exc).__name__}"
        return ([s.event for s in HOOK_SPECS] if text == PI_EXTENSION else []), None
    settings, error = _load(agent, Path(repo_root))
    if error or settings is None:
        return [], error or "unreadable"
    events = tuple(s.event for s in hook_specs(agent))
    return installed_events(settings, events=events, is_ours=lambda hook: _is_ours(agent, hook)), None


def _result(status: str, path: Path, message: str, events: dict[str, str] | None = None) -> ClaudeHooksInstallResult:
    return ClaudeHooksInstallResult(status=status, settings_path=path, events=events or {}, message=message)


def _install_pi(path: Path, label: str) -> ClaudeHooksInstallResult:
    current = path.read_text(encoding="utf-8") if path.is_file() else None
    if current == PI_EXTENSION:
        return _result("already_installed", path, f"{label} extension already installed in this repository.")
    if current is not None and not current.startswith(PI_MARKER.rsplit(" ", 1)[0]):
        return _result("skipped_existing", path, f"{path.name} exists but isn't Openshard's; left as it is.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(PI_EXTENSION, encoding="utf-8", newline="\n")
    return _result("updated" if current else "installed", path, f"{label} extension installed.")


def install_hooks(agent: str, *, repo_root: Path) -> ClaudeHooksInstallResult:
    """Set up *agent* in *repo_root*. Safe to run again. Never raises."""
    root, spec, label = Path(repo_root), HOOK_FILES[agent], AGENT_PROFILES[agent].label
    path = root / spec.relpath
    try:
        existed = path.exists()
        if agent == AGENT_PI:
            result = _install_pi(path, label)
        else:
            settings, error = _load(agent, root)
            if error or settings is None:
                return _result("error", path, error or f"Could not read {label}'s hooks file.")

            def build_entry(hook: HookSpec, _port: int) -> dict:
                return _entry(agent, hook)

            merged, changes = merge_openshard_hooks(
                settings, specs=hook_specs(agent), build_entry=build_entry,
                is_ours=lambda hook: _is_ours(agent, hook),
            )
            if all(change == "unchanged" for change in changes.values()):
                result = _result("already_installed", path, f"{label} hooks already set up in this repository.", changes)
            else:
                _save(agent, root, merged)
                fresh = all(change == "added" for change in changes.values())
                result = _result("installed" if fresh else "updated", path, f"{label} hooks set up.", changes)
        if spec.owned is not None:
            manifest = {"name": "openshard", "version": "1.0.0", "description": "Records sessions as Openshard Receipts"}
            _write_settings(root / spec.owned / "plugin.json", manifest)
        if not existed and result.status == "installed":
            ignored = (spec.owned or spec.relpath).as_posix() + ("/" if spec.owned else "")
            warning = ensure_local_settings_ignored(
                root, ignored, note=f"added by openshard capture install {cli_name(agent)}",
            )
            if warning:
                result.warnings.append(warning)
        return result
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return _result("error", path, f"Could not set up {label}: {exc if isinstance(exc, ValueError) else type(exc).__name__}")


def uninstall_hooks(agent: str, *, repo_root: Path) -> ClaudeHooksInstallResult:
    """Remove only what Openshard added for *agent* in *repo_root*. Never raises."""
    root, spec, label = Path(repo_root), HOOK_FILES[agent], AGENT_PROFILES[agent].label
    path = root / spec.relpath
    try:
        if agent == AGENT_PI:
            if not path.is_file() or not path.read_text(encoding="utf-8").startswith(PI_MARKER.rsplit(" ", 1)[0]):
                return _result("not_installed", path, f"No Openshard extension was installed for {label}.")
            path.unlink()
            return _result("removed", path, f"{label} extension removed.")
        settings, error = _load(agent, root)
        if error or settings is None:
            return _result("error", path, error or f"Could not read {label}'s hooks file.")
        merged, changes = remove_openshard_hooks(settings, specs=hook_specs(agent), is_ours=lambda hook: _is_ours(agent, hook))
        if all(change == "absent" for change in changes.values()):
            return _result("not_installed", path, f"No Openshard hooks were set up for {label}.", changes)
        hooks = {event: groups for event, groups in (merged.get("hooks") or {}).items() if groups}
        merged = {**{k: v for k, v in merged.items() if k != "hooks"}, **({"hooks": hooks} if hooks else {})}
        if merged:
            _save(agent, root, merged)
        else:
            path.unlink()  # nothing but Openshard's hooks was in it
            if spec.owned is not None:
                (root / spec.owned / "plugin.json").unlink(missing_ok=True)
                for folder in (path.parent, root / spec.owned):
                    if folder.is_dir() and not any(folder.iterdir()):
                        folder.rmdir()
        return _result("removed", path, f"{label} hooks removed.", changes)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return _result("error", path, f"Could not remove {label}'s hooks: {type(exc).__name__}")


__all__ = ["HOOK_FILES", "HOOK_SPECS", "PI_EXTENSION", "cli_name", "hook_specs", "install_hooks", "installed_hook_events",
           "uninstall_hooks"]
