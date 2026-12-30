"""Organisation policy fetched from the Openshard Platform at OSN run start.

A linked organisation policy is a hard control-plane input, not a UI hint.
OSN reads it once before work begins, combines it with repository policy using
stricter-wins semantics, then freezes that effective policy for the run.

Safety rules:
- no Platform link means normal local-only behaviour;
- a linked organisation with no saved policy also runs local-only;
- a linked organisation whose policy cannot be refreshed fails closed;
- a damaged login fails closed too: it is not the same as no login;
- the full organisation policy is never copied into a Receipt. Receipts keep
  only version/hash/source and the fingerprint of the effective policy.
"""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from typing import Any, Callable

from openshard.sync.config import (
    PlatformLink,
    link_unreadable,
    resolve_link,
)
from openshard.sync.transport import TOTAL_TIMEOUT_SECONDS

SOURCE_FRESH = "fresh"
SOURCE_NONE = "none"
REASON_NO_POLICY = "no_organisation_policy"
REASON_UNAVAILABLE = "platform_policy_unavailable"
REASON_SYNC_DISABLED = "platform_sync_disabled"
REASON_LOGIN_UNREADABLE = "platform_login_unreadable"

_MAX_BODY_BYTES = 256 * 1024
_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_COST_CLASSES = frozenset({"free", "tiny", "cheap", "mid", "expensive"})
_MODEL_KEYS = frozenset({
    "allowed_models", "blocked_models", "allowed_providers", "blocked_providers",
    "max_cost_class", "allow_specialist", "allow_experimental", "allow_watchlist",
    "allow_deprecated", "allow_open_weight", "allow_fallback", "allow_openrouter_wide",
})
_BUDGET_KEYS = ("max_spend_usd", "max_attempts", "max_commands", "max_writes")
_PERMISSION_KEYS = ("blocked_write_paths", "approval_write_paths", "blocked_command_prefixes")
_COMMAND_META_RE = re.compile(r"[;&|<>$\n\r\x00]")

PolicyFetcher = Callable[[PlatformLink], "OrganisationPolicyState | None"]


class PolicyUnavailable(RuntimeError):
    """The linked organisation's policy could not be refreshed safely."""


@dataclass(frozen=True)
class OrganisationPermissions:
    """Organisation restrictions that Openshard checks an agent's edits and commands against."""

    blocked_write_paths: tuple[str, ...] = ()
    approval_write_paths: tuple[str, ...] = ()
    blocked_command_prefixes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, list[str]]:
        return {
            "blocked_write_paths": list(self.blocked_write_paths),
            "approval_write_paths": list(self.approval_write_paths),
            "blocked_command_prefixes": list(self.blocked_command_prefixes),
        }


@dataclass(frozen=True)
class OrganisationPolicyState:
    organisation_id: str
    version: int | None
    policy_hash: str | None
    document: dict[str, Any] | None
    source: str
    reason: str | None = None

    @property
    def applied(self) -> bool:
        return self.document is not None and self.version is not None and self.policy_hash is not None

    def receipt_record(
        self,
        *,
        effective_policy_hash: str | None,
        repository_override_applied: bool,
    ) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "organisation_policy_version": self.version,
            "organisation_policy_hash": self.policy_hash,
            "source": self.source,
            "applied": self.applied,
            "repository_override_applied": bool(repository_override_applied),
            "effective_policy_hash": effective_policy_hash if self.applied else None,
            "refreshed_at_run_start": True,
            "reason": self.reason,
        }


def _valid_string_list(value: Any, *, max_items: int = 100, max_len: int = 256) -> list[str] | None:
    if not isinstance(value, list) or len(value) > max_items:
        return None
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item or len(item) > max_len:
            return None
        out.append(item)
    return out


def _valid_write_patterns(value: Any) -> list[str] | None:
    parsed = _valid_string_list(value, max_len=200)
    if parsed is None:
        return None
    for item in parsed:
        norm = item.replace("\\", "/")
        if item != item.strip() or norm.startswith("/") or ":" in item or ".." in norm.split("/") or "\x00" in item:
            return None
    return parsed


def _valid_command_prefixes(value: Any) -> list[str] | None:
    parsed = _valid_string_list(value, max_len=200)
    if parsed is None:
        return None
    for item in parsed:
        if item != item.strip() or _COMMAND_META_RE.search(item):
            return None
    return parsed


def _parse_policy_document(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or set(value) not in (
        {"schema_version", "models", "budgets"},
        {"schema_version", "models", "budgets", "permissions"},
    ):
        return None
    if value.get("schema_version") != 1:
        return None
    models = value.get("models")
    budgets = value.get("budgets")
    permissions = value.get("permissions")
    if not isinstance(models, dict) or set(models) != _MODEL_KEYS or not isinstance(budgets, dict):
        return None
    if permissions is not None and (not isinstance(permissions, dict) or set(permissions) != set(_PERMISSION_KEYS)):
        return None
    if set(budgets) != set(_BUDGET_KEYS):
        return None

    parsed_models: dict[str, Any] = {}
    for key in ("allowed_models", "blocked_models"):
        parsed = _valid_string_list(models.get(key))
        if parsed is None:
            return None
        parsed_models[key] = parsed
    for key in ("allowed_providers", "blocked_providers"):
        parsed = _valid_string_list(models.get(key), max_len=64)
        if parsed is None:
            return None
        parsed_models[key] = parsed

    max_cost = models.get("max_cost_class")
    if max_cost is not None and max_cost not in _COST_CLASSES:
        return None
    parsed_models["max_cost_class"] = max_cost
    for key in (
        "allow_specialist", "allow_experimental", "allow_watchlist", "allow_deprecated",
        "allow_open_weight", "allow_fallback", "allow_openrouter_wide",
    ):
        if not isinstance(models.get(key), bool):
            return None
        parsed_models[key] = models[key]

    parsed_budgets: dict[str, int | float | None] = {}
    for key in _BUDGET_KEYS:
        raw = budgets.get(key)
        if raw is None:
            parsed_budgets[key] = None
            continue
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw) or raw < 0:
            return None
        if key != "max_spend_usd":
            if isinstance(raw, float) and not raw.is_integer():
                return None
            raw = int(raw)
        else:
            raw = float(raw)
        parsed_budgets[key] = raw

    parsed_permissions: dict[str, list[str]] = {
        "blocked_write_paths": [],
        "approval_write_paths": [],
        "blocked_command_prefixes": [],
    }
    if permissions is not None:
        blocked_paths = _valid_write_patterns(permissions.get("blocked_write_paths"))
        approval_paths = _valid_write_patterns(permissions.get("approval_write_paths"))
        blocked_commands = _valid_command_prefixes(permissions.get("blocked_command_prefixes"))
        if blocked_paths is None or approval_paths is None or blocked_commands is None:
            return None
        parsed_permissions = {
            "blocked_write_paths": blocked_paths,
            "approval_write_paths": approval_paths,
            "blocked_command_prefixes": blocked_commands,
        }

    return {
        "schema_version": 1,
        "models": parsed_models,
        "budgets": parsed_budgets,
        "permissions": parsed_permissions,
    }


def parse_policy_response(body: bytes, *, organisation_id: str) -> OrganisationPolicyState | None:
    try:
        data = json.loads(body[:_MAX_BODY_BYTES].decode("utf-8", "replace"))
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("organisation_id") != organisation_id:
        return None

    version = data.get("version")
    policy_hash = data.get("hash")
    document = data.get("policy")

    if document is None:
        if version is not None or policy_hash is not None:
            return None
        return OrganisationPolicyState(
            organisation_id=organisation_id,
            version=None,
            policy_hash=None,
            document=None,
            source=SOURCE_NONE,
            reason=REASON_NO_POLICY,
        )

    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        return None
    if not isinstance(policy_hash, str) or not _HASH_RE.match(policy_hash):
        return None
    parsed = _parse_policy_document(document)
    if parsed is None:
        return None
    return OrganisationPolicyState(
        organisation_id=organisation_id,
        version=version,
        policy_hash=policy_hash,
        document=parsed,
        source=SOURCE_FRESH,
    )


def fetch_organisation_policy(
    link: PlatformLink,
    *,
    user_agent: str = "openshard",
    timeout: float = TOTAL_TIMEOUT_SECONDS,
) -> OrganisationPolicyState | None:
    """Fetch the current policy for exactly this linked organisation. Never raises."""
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
            return None

    request = urllib.request.Request(
        link.policy_url(),
        method="GET",
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {link.api_key}",
            "User-Agent": user_agent,
        },
    )
    try:
        opener = urllib.request.build_opener(_NoRedirect)
        with opener.open(request, timeout=timeout) as response:  # noqa: S310 - endpoint already validated
            if int(response.status) != 200:
                return None
            body = response.read(_MAX_BODY_BYTES + 1)
    except Exception:
        return None
    if len(body) > _MAX_BODY_BYTES:
        return None
    return parse_policy_response(body, organisation_id=link.organisation_id)


def policy_link(env: dict | os._Environ | None = None) -> PlatformLink | None:
    """The link whose rules apply, None when there never was one. Raises ``PolicyUnavailable`` for a damaged login."""
    link = resolve_link(env)
    if link is None and link_unreadable(env):
        raise PolicyUnavailable(REASON_LOGIN_UNREADABLE)
    return link


def organisation_permissions(
    organisation: OrganisationPolicyState | None,
) -> OrganisationPermissions:
    if organisation is None or not organisation.applied:
        return OrganisationPermissions()
    assert organisation.document is not None
    raw = organisation.document.get("permissions") or {}
    return OrganisationPermissions(
        blocked_write_paths=tuple(raw.get("blocked_write_paths") or ()),
        approval_write_paths=tuple(raw.get("approval_write_paths") or ()),
        blocked_command_prefixes=tuple(raw.get("blocked_command_prefixes") or ()),
    )


__all__ = [
    "OrganisationPermissions",
    "OrganisationPolicyState",
    "PolicyUnavailable",
    "fetch_organisation_policy",
    "organisation_permissions",
]
