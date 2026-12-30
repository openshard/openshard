"""Provider-aware dispatch enforcement v1.

Tests that resolve_routing_model_for_context() only selects models the user
can actually call given their API keys and executor, and that the result is
recorded correctly in RoutingTruth.
"""
from __future__ import annotations

ANTHROPIC_ONLY = {"ANTHROPIC_API_KEY": "k"}
OPENAI_ONLY = {"OPENAI_API_KEY": "k"}
OPENROUTER_ONLY = {"OPENROUTER_API_KEY": "k"}
ALL_KEYS = {"OPENROUTER_API_KEY": "k", "ANTHROPIC_API_KEY": "k", "OPENAI_API_KEY": "k"}
NO_KEYS: dict[str, str] = {}




def _vendor(model_id: str) -> str:
    return model_id.lstrip("~").split("/", 1)[0]


# ---------------------------------------------------------------------------
# Core enforcement: provider-constrained selection
# ---------------------------------------------------------------------------












# ---------------------------------------------------------------------------
# Specific model exclusion requirements
# ---------------------------------------------------------------------------







# ---------------------------------------------------------------------------
# Backward compatibility: original resolver unchanged without context
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# RoutingTruth records enforcement output
# ---------------------------------------------------------------------------

class TestShardRoutingTruthRecordsEnforcement:
    def test_enforcement_fields_populated_when_present(self):
        from openshard.history.routing_truth import build_routing_truth

        entry = {
            "execution_model": "anthropic/claude-sonnet-4.6",
            "provider_enforcement": {
                "applied": True,
                "source": "routable_pool",
                "selected_model": "anthropic/claude-sonnet-4.6",
                "rejected_model": "z-ai/glm-5.1",
                "routable_pool_size": 5,
            },
        }
        truth = build_routing_truth(entry)
        assert truth.provider_enforcement_applied is True
        assert truth.provider_enforcement_source == "routable_pool"
        assert truth.provider_enforcement_selected_model == "anthropic/claude-sonnet-4.6"
        assert truth.provider_enforcement_rejected_model == "z-ai/glm-5.1"
        assert truth.provider_enforcement_routable_size == 5

    def test_enforcement_fields_safe_defaults_when_absent(self):
        from openshard.history.routing_truth import build_routing_truth

        truth = build_routing_truth({"execution_model": "anthropic/claude-sonnet-4.6"})
        assert truth.provider_enforcement_applied is False
        assert truth.provider_enforcement_source is None
        assert truth.provider_enforcement_selected_model is None
        assert truth.provider_enforcement_rejected_model is None
        assert truth.provider_enforcement_routable_size == 0


# ---------------------------------------------------------------------------
# Policy integration: blocked model is never selected by resolver
# ---------------------------------------------------------------------------

