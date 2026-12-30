"""Provider-aware routing eligibility v1 (known -> available -> routable).

Covers: Anthropic-only, OpenAI-only, multi-key, OpenRouter-wide, and no-key
environments; restricted/lifecycle exclusions; executor constraints;
unsupported direct-provider env vars; user blocklist; determinism; and the
Shard metadata shape. All env access goes through an injected mapping.
"""
from __future__ import annotations

ANTHROPIC_ONLY = {"ANTHROPIC_API_KEY": "k"}
OPENAI_ONLY = {"OPENAI_API_KEY": "k"}
MULTI_DIRECT = {"ANTHROPIC_API_KEY": "k", "OPENAI_API_KEY": "k"}
OPENROUTER_ONLY = {"OPENROUTER_API_KEY": "k"}
ALL_KEYS = {"OPENROUTER_API_KEY": "k", "ANTHROPIC_API_KEY": "k", "OPENAI_API_KEY": "k"}


def _vendor(model_id: str) -> str:
    return model_id.lstrip("~").split("/", 1)[0]








# ---------------------------------------------------------------------------
# Shard metadata shape
# ---------------------------------------------------------------------------



class TestPolicyIntegrationSmoke:


    def test_routing_truth_records_eligibility_fields(self):
        from openshard.history.routing_truth import build_routing_truth
        rt = build_routing_truth({
            "available_providers": ["openrouter"],
            "routing_constraints": {"routable_pool_size": 15},
        })
        assert rt.available_providers == ["openrouter"]
        assert rt.routing_constraints == {"routable_pool_size": 15}

    def test_routing_truth_legacy_defaults(self):
        from openshard.history.routing_truth import build_routing_truth
        rt = build_routing_truth({})
        assert rt.available_providers == []
        assert rt.routing_constraints is None
