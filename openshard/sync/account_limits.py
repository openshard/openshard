"""Sends how much of a ChatGPT account's five-hour limit is used, only when the person asked for it.

ChatGPT Work runs in OpenAI's cloud and reports no usage, but it uses this limit. A window can only be read
while it is open, so ``openshard usage limits --auto on`` lets the capture service read it on its sync timer.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from openshard.adapters.codex_thread_usage import read_five_hour_limit
from openshard.sync.config import (
    PlatformLink,
    _write_private,
    config_path,
    resolve_sync_link,
    sync_disabled,
)
from openshard.sync.transport import HttpsPlatformTransport, SendResult

Env = dict | os._Environ

READ_EVERY_SECONDS = 600.0

READ_ERRORS = (ValueError, OSError, RecursionError, subprocess.SubprocessError)

_next_read = 0.0


def _settings_path(env: Env | None) -> Path:
    return config_path(env).with_name("account-limits.json")


def auto_on(env: Env | None = None) -> bool:
    """Off unless this computer's saved setting says exactly ``true``."""
    try:
        saved = json.loads(_settings_path(env).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(saved, dict) and saved.get("auto") is True


def set_auto(on: bool, env: Env | None = None) -> None:
    _write_private(_settings_path(env), {"auto": on})


def send(link: PlatformLink, limit: dict[str, Any]) -> SendResult:
    from openshard import __version__

    return HttpsPlatformTransport(link, user_agent=f"openshard/{__version__}").send_account_limits({
        "contract": "openshard.account-limits", "contract_version": "1", "provider": "openai", "plan": limit["plan"],
        "windows": [{"ends_at": limit["ends_at"], "used_percent": limit["used_percent"]}],
    })


def send_when_due(env: Env | None = None) -> bool:
    """The sync timer's call: read and send at most every ten minutes, if it was turned on. True when sent."""
    global _next_read
    if time.monotonic() < _next_read or not auto_on(env) or sync_disabled(env):
        return False
    link = resolve_sync_link(env)
    if link is None:
        return False
    _next_read = time.monotonic() + READ_EVERY_SECONDS
    try:
        limit = read_five_hour_limit()
    except READ_ERRORS:
        return False  # Codex is signed out, missing or too old; the next window may still be read
    return bool(limit and limit["used_percent"] and send(link, limit).accepted)
