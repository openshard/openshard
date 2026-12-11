"""Warn when Receipts are kept only on a temporary machine.

A cloud agent's machine (Claude Code on the web, Replicas, E2B) is thrown away
when the session ends, and every Receipt in its ``.openshard/`` goes with it.
Remote capture or a Platform connection sends evidence off the machine; when
neither is configured, OpenShard says so plainly instead of saving quietly.

This only reads the sandbox's own marker variable and whether a remote
attachment or Platform connection is configured (no file is parsed, nothing
is contacted). It never claims evidence was delivered: "configured" is all
it checks.
"""

from __future__ import annotations

import os
from collections.abc import Mapping


def receipts_left_behind(env: Mapping[str, str] | None = None) -> str | None:
    """The sandbox name when this is a temporary machine and nothing sends Receipts off it, else None."""
    source = dict(os.environ) if env is None else dict(env)
    try:
        from openshard.adapters.repo_setup import cloud_sandbox
        from openshard.connected.config import available_hint
        from openshard.remote.config import attached_hint

        sandbox = cloud_sandbox(source)
        if sandbox is None or attached_hint(source) or available_hint(source):
            return None
        return sandbox
    except Exception:  # never let a warning break the command it decorates
        return None


def warning(env: Mapping[str, str] | None = None) -> str | None:
    """One plain warning for the user, or None when there is nothing to warn about."""
    sandbox = receipts_left_behind(env)
    if sandbox is None:
        return None
    return (
        f"Warning: this is a temporary {sandbox} machine and these Receipts are only saved "
        "here. They will be lost when it is deleted. To keep them, link this session to "
        "your Platform: `openshard remote attach` (see docs/remote-capture.md), or "
        "`openshard login`."
    )


def echo_warning(echo) -> None:
    """Print the warning on stderr (so JSON on stdout stays clean), if there is one."""
    text = warning()
    if text:
        echo("\n" + text, err=True)
