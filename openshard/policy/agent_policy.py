"""The organisation policy as a tool-call hook can read it: cached, refreshed at most once a minute.

A hook runs before every edit and command, so it cannot ask the Platform each
time. The last policy the Platform sent is kept in
``<OPENSHARD_HOME>/policy_cache/<organisation>.json``. When the Platform cannot
be reached, that copy still applies, however old, and is called ``stale_cache``.
With no copy at all, or a damaged login, the rules are unknown: ``PolicyUnavailable``,
never "no rules".
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from openshard.sync.config import PlatformLink, sync_disabled
from openshard.sync.policies import (
    REASON_SYNC_DISABLED,
    REASON_UNAVAILABLE,
    OrganisationPolicyState,
    PolicyFetcher,
    PolicyUnavailable,
    fetch_organisation_policy,
    parse_policy_response,
    policy_link,
)
from openshard.util.home import openshard_home

REFRESH_SECONDS = 60.0
FETCH_TIMEOUT_SECONDS = 2.0
SOURCE_STALE = "stale_cache"


def cache_path(link: PlatformLink, env: Mapping[str, str] | None = None) -> Path:
    return Path(openshard_home(dict(env) if env is not None else None)) / "policy_cache" / f"{link.organisation_id}.json"


def _read(path: Path, link: PlatformLink) -> tuple[OrganisationPolicyState | None, float, float]:
    """``(policy, fetched_at, tried_at)``; a missing or malformed cache is no policy."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        state = parse_policy_response(json.dumps(data["response"]).encode(), organisation_id=link.organisation_id)
        return state, float(data["fetched_at"]), float(data["tried_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None, 0.0, 0.0


def _write(path: Path, state: OrganisationPolicyState | None, fetched_at: float, tried_at: float) -> None:
    response = None if state is None else {
        "organisation_id": state.organisation_id, "version": state.version, "hash": state.policy_hash,
        "policy": state.document,
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"response": response, "fetched_at": fetched_at, "tried_at": tried_at}), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass  # no cache: the next call asks again


def _fetch(link: PlatformLink) -> OrganisationPolicyState | None:
    """The Platform's policy, or None when it has not arrived in ``FETCH_TIMEOUT_SECONDS`` altogether.

    A socket timeout covers one read, and looking a name up has none at all, so
    the wait is bounded here. Otherwise a slow network could outlast the
    agent's own limit, and the agent would run the step unchecked.
    """
    found: list[OrganisationPolicyState | None] = []
    worker = threading.Thread(
        target=lambda: found.append(fetch_organisation_policy(link, timeout=FETCH_TIMEOUT_SECONDS)), daemon=True)
    worker.start()
    worker.join(FETCH_TIMEOUT_SECONDS)
    return found[0] if found else None


def current_policy(
    env: Mapping[str, str] | None = None, *, fetcher: PolicyFetcher = _fetch, now: float | None = None,
) -> OrganisationPolicyState | None:
    """The policy that applies now; None with no Platform link. Raises ``PolicyUnavailable`` when it is unknown."""
    link = policy_link(dict(env) if env is not None else None)
    if link is None:
        return None
    now = time.time() if now is None else now
    path = cache_path(link, env)
    state, fetched_at, tried_at = _read(path, link)
    if state is not None and 0 <= now - fetched_at < REFRESH_SECONDS:
        return state
    disabled = sync_disabled(dict(env) if env is not None else None, None) is not None
    if not 0 <= now - tried_at < REFRESH_SECONDS and not disabled:
        fresh = fetcher(link)
        if fresh is not None and fresh.organisation_id == link.organisation_id:
            _write(path, fresh, now, now)
            return fresh
        _write(path, state, fetched_at, now)
    if state is None:
        raise PolicyUnavailable(REASON_SYNC_DISABLED if disabled else REASON_UNAVAILABLE)
    return replace(state, source=SOURCE_STALE)


__all__ = ["REFRESH_SECONDS", "SOURCE_STALE", "cache_path", "current_policy"]
