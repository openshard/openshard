"""A malformed organisation policy response is never accepted."""
from __future__ import annotations

import json

import pytest

from openshard.sync import policies

ORG = "0f1e2d3c-4b5a-4697-8877-665544332211"
POLICY_HASH = "sha256:" + "ab" * 32


def _policy_document(*, permissions=None, models=None, budgets=None) -> dict:
    doc = {
        "schema_version": 1,
        "models": {
            "allowed_models": [], "blocked_models": [], "allowed_providers": [], "blocked_providers": [],
            "max_cost_class": None,
            # Lifecycle flags gate the routing pool and are ANDed with local
            # config; True leaves the local defaults in charge.
            "allow_specialist": True, "allow_experimental": True, "allow_watchlist": True,
            "allow_deprecated": True, "allow_open_weight": True, "allow_fallback": True,
            "allow_openrouter_wide": True,
            **(models or {}),
        },
        "budgets": {"max_spend_usd": None, "max_attempts": None, "max_commands": None, "max_writes": None,
                    **(budgets or {})},
    }
    if permissions is not None:
        doc["permissions"] = {"blocked_write_paths": [], "approval_write_paths": [], "blocked_command_prefixes": [],
                              **permissions}
    return doc


class TestPolicyResponsesFailClosed:
    @pytest.mark.parametrize("body", [
        {"organisation_id": ORG, "version": 7, "hash": POLICY_HASH, "policy": {"schema_version": 2}},
        {"organisation_id": ORG, "version": 7, "hash": "md5:x", "policy": _policy_document()},
        {"organisation_id": ORG, "version": 0, "hash": POLICY_HASH, "policy": _policy_document()},
        {"organisation_id": "someone-else", "version": 7, "hash": POLICY_HASH, "policy": _policy_document()},
        {"organisation_id": ORG, "version": None, "hash": POLICY_HASH, "policy": None},
        {"organisation_id": ORG, "version": 7, "hash": POLICY_HASH,
         "policy": _policy_document(permissions={"blocked_command_prefixes": ["npm; rm -rf /"]})},
        {"organisation_id": ORG, "version": 7, "hash": POLICY_HASH,
         "policy": _policy_document(permissions={"blocked_write_paths": ["../outside"]})},
    ])
    def test_a_malformed_policy_response_is_never_accepted(self, body):
        assert policies.parse_policy_response(json.dumps(body).encode(), organisation_id=ORG) is None

    def test_a_valid_policy_response_is_parsed(self):
        state = policies.parse_policy_response(json.dumps({
            "organisation_id": ORG, "version": 7, "hash": POLICY_HASH,
            "policy": _policy_document(permissions={"approval_write_paths": ["src/**"]}),
        }).encode(), organisation_id=ORG)
        assert state is not None and state.applied and state.version == 7
