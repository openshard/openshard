from __future__ import annotations

from openshard.history.receipt_evidence import organisation_policy_block
from openshard.sync.policies import OrganisationPolicyState, organisation_permissions

SONNET = "anthropic/claude-sonnet-4.6"
GPT = "openai/gpt-5.6-sol"
HASH_A = "sha256:" + "a" * 64


def _document(
    *,
    models: dict | None = None,
    budgets: dict | None = None,
    permissions: dict | None = None,
) -> dict:
    base_models = {
        "allowed_models": [],
        "blocked_models": [],
        "allowed_providers": [],
        "blocked_providers": [],
        "max_cost_class": None,
        "allow_specialist": False,
        "allow_experimental": False,
        "allow_watchlist": False,
        "allow_deprecated": False,
        "allow_open_weight": False,
        "allow_fallback": False,
        "allow_openrouter_wide": True,
    }
    if models:
        base_models.update(models)
    base_budgets = {
        "max_spend_usd": None,
        "max_attempts": None,
        "max_commands": None,
        "max_writes": None,
    }
    if budgets:
        base_budgets.update(budgets)
    document = {"schema_version": 1, "models": base_models, "budgets": base_budgets}
    if permissions is not None:
        document["permissions"] = {
            "blocked_write_paths": [],
            "approval_write_paths": [],
            "blocked_command_prefixes": [],
            **permissions,
        }
    return document


def _state(document: dict | None = None) -> OrganisationPolicyState:
    if document is None:
        return OrganisationPolicyState("org", None, None, None, "none", "no_organisation_policy")
    return OrganisationPolicyState("org", 7, HASH_A, document, "fresh")








def test_permission_policy_defaults_old_documents_and_reads_new_rules() -> None:
    old = organisation_permissions(_state(_document()))
    assert old.blocked_write_paths == ()
    assert old.approval_write_paths == ()
    assert old.blocked_command_prefixes == ()

    new = organisation_permissions(_state(_document(permissions={
        "blocked_write_paths": ["infra/prod/**"],
        "approval_write_paths": [".github/**"],
        "blocked_command_prefixes": ["npm run deploy"],
    })))
    assert new.blocked_write_paths == ("infra/prod/**",)
    assert new.approval_write_paths == (".github/**",)
    assert new.blocked_command_prefixes == ("npm run deploy",)






def test_receipt_record_contains_identity_not_document() -> None:
    state = _state(_document(models={"blocked_models": [GPT]}))
    record = state.receipt_record(
        effective_policy_hash="sha256:" + "b" * 64,
        repository_override_applied=True,
    )
    assert record["organisation_policy_version"] == 7
    assert record["organisation_policy_hash"] == HASH_A
    assert record["applied"] is True
    assert record["repository_override_applied"] is True
    assert "document" not in record and "policy" not in record


def test_receipt_projector_rejects_malformed_hash_but_keeps_safe_identity() -> None:
    raw = {
        "organisation_policy": {
            "schema_version": 1,
            "organisation_policy_version": 3,
            "organisation_policy_hash": "bad",
            "source": "fresh",
            "applied": True,
            "repository_override_applied": False,
            "effective_policy_hash": "sha256:" + "c" * 64,
            "refreshed_at_run_start": True,
            "reason": None,
        }
    }
    block = organisation_policy_block(raw)
    assert block is not None
    assert block["organisation_policy_hash"] is None
    assert block["effective_policy_hash"] == "sha256:" + "c" * 64
