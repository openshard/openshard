"""Model policy config v1.

Covers: config parsing, apply_model_policy filtering, eligible_lifecycles,
policy_summary, build_routable_pool integration, Shard metadata recording,
and edge cases (invalid IDs, empty pool, provider_family mode).

All env access in pool-building helpers goes through the injected mapping
(same pattern as test_provider_eligibility.py).
"""
from __future__ import annotations

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

OPENROUTER_ONLY = {"OPENROUTER_API_KEY": "k"}
ANTHROPIC_ONLY = {"ANTHROPIC_API_KEY": "k"}
ALL_KEYS = {"OPENROUTER_API_KEY": "k", "ANTHROPIC_API_KEY": "k", "OPENAI_API_KEY": "k"}






# Stable model IDs from the registry used across tests.
SONNET_46 = "anthropic/claude-sonnet-4.6"
HAIKU_45 = "anthropic/claude-haiku-4.5"
MYTHOS_ID = "anthropic/claude-mythos-5"         # watchlist + RESTRICTED
OPEN_WEIGHT_ID = "google/gemma-4-26b-a4b-it"    # open_weight lifecycle
DEEPSEEK_ID = "deepseek/deepseek-v4.1-flash"     # active_default, cheap






# ---------------------------------------------------------------------------
# Default policy preserves current routable pool
# ---------------------------------------------------------------------------














# ---------------------------------------------------------------------------
# Mythos access restriction is upstream of policy
# ---------------------------------------------------------------------------














class TestRoutingTruthPolicySummary:

    def test_policy_summary_none_when_not_in_entry(self):
        from openshard.history.routing_truth import build_routing_truth

        truth = build_routing_truth({})
        assert truth.policy_summary is None

    def test_policy_summary_non_dict_falls_back_to_none(self):
        from openshard.history.routing_truth import build_routing_truth

        truth = build_routing_truth({"model_policy_summary": "bad_value"})
        assert truth.policy_summary is None


# ---------------------------------------------------------------------------
# Excluded accumulation: provider reasons are preserved alongside policy
# ---------------------------------------------------------------------------




# ---------------------------------------------------------------------------
# apply_model_policy does not reorder existing unavailable entries
# ---------------------------------------------------------------------------


