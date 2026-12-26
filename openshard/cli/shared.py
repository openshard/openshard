"""Small helpers that several command files use."""

from __future__ import annotations

from pathlib import Path

# Schema version for the machine-readable (--json) output contract. Bump only on
# breaking envelope changes; the underlying structures keep their own source/version.
_MACHINE_OUTPUT_SCHEMA_VERSION = "1"


def _machine_envelope(
    command: str,
    status: str,
    shard_id: str | None = None,
    warnings: list[str] | None = None,
    **body: object,
) -> dict:
    """Build the stable machine-readable envelope shared by all --json commands."""
    return {
        "schema_version": _MACHINE_OUTPUT_SCHEMA_VERSION,
        "command": command,
        "status": status,
        "shard_id": shard_id,
        "warnings": warnings or [],
        **body,
    }


def _safe_output_display(output: str) -> str:
    """Return a path safe to echo in JSON: relative as-is, absolute -> bare filename."""
    p = output.replace("\\", "/")
    if p.startswith("/") or (len(p) > 1 and p[1] == ":"):
        return Path(output).name
    return output


def _locate_history():
    """Resolve where this repository's local history lives (see history.locate).

    Walks up from the current directory to the nearest ``.openshard/`` or
    ``.git`` so ``last`` / ``history`` / ``context`` / ``stats`` read the same
    ``runs.jsonl`` from the repository root or any subdirectory of it, and
    never a sibling or parent repository's.
    """
    from openshard.history.locate import locate_history

    return locate_history()


def _telemetry_command(name: str):
    """Emit ``command.invoked`` (name, duration, ok / error *category*) around a command (0.4.2).

    Applied innermost (directly above ``def``) so Click's option decorators
    attach to the wrapper. Never changes a command's behaviour: the
    exception or ``SystemExit`` is re-raised unchanged and only its closed
    category is recorded, never its message.
    """
    def decorate(fn):
        import functools

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            from openshard.telemetry.client import timed_command

            with timed_command(name):
                return fn(*args, **kwargs)

        return wrapper

    return decorate
