from __future__ import annotations

import pytest

from openshard.history.shard_contract import build_shard_receipt
from openshard.history.views import receipt_to_dict
from openshard.models.pricing import (
    COST_PROVENANCE_OFFICIAL_RATE,
    estimate_usage_cost,
    official_rate,
    single_pricing_model,
)


def test_anthropic_1h_cache_writes_use_the_published_1h_rate() -> None:
    # platform.claude.com pricing: Opus 5.5 5m writes $5, 1h writes $8 per MTok.
    estimate = estimate_usage_cost("claude-opus-5-5", cache_write_tokens=1_000_000, cache_write_1h_tokens=1_000_000)
    assert estimate is not None and estimate.cache_write_usd == pytest.approx(13.0)
    assert official_rate("claude-sonnet-5-5").cache_write_1h_per_mtok == 4.0
    assert official_rate("claude-haiku-4-5").cache_write_1h_per_mtok == 2.0
    # No published 1h rate -> unknown, never a 5m-rate undercount.
    assert estimate_usage_cost("gpt-5.6-sol", cache_write_1h_tokens=1_000) is None


def test_openai_sol_prices_input_output_and_cache() -> None:
    estimate = estimate_usage_cost(
        "gpt-5.6-sol",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
        cache_write_tokens=1_000_000,
    )
    assert estimate is not None
    assert estimate.usd == pytest.approx(29.4)
    assert estimate.input_usd == pytest.approx(4.0)
    assert estimate.cache_read_usd == pytest.approx(0.4)
    assert estimate.cache_write_usd == pytest.approx(5.0)
    assert estimate.output_usd == pytest.approx(20.0)


def test_anthropic_current_models_use_official_cache_rates() -> None:
    opus = estimate_usage_cost(
        "claude-opus-5-5",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
        cache_write_tokens=1_000_000,
    )
    fable = estimate_usage_cost(
        "claude-fable-5.1",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
        cache_write_tokens=1_000_000,
    )
    assert opus is not None and opus.usd == pytest.approx(29.2)
    assert fable is not None and fable.usd == pytest.approx(72.75)


def test_unknown_model_or_unpriceable_cache_stays_unknown() -> None:
    assert estimate_usage_cost("some-new-model", input_tokens=10_000) is None
    # Google publishes token read pricing but cache storage has a duration fee,
    # so aggregate cache-write tokens alone are not enough to price it honestly.
    assert estimate_usage_cost("gemini-3.7-flash", cache_write_tokens=10_000) is None


def test_pricing_aliases_are_explicit_not_fuzzy() -> None:
    assert official_rate("anthropic/claude-opus-5-5") is not None
    assert official_rate("claude-opus-5.5") is not None
    assert official_rate("claude-opus-5-5-extra") is None


def test_multi_model_aggregate_usage_is_not_mispriced() -> None:
    entry = {
        "stage_runs": [
            {"stage_type": "planning", "model": "gpt-5.6-luna"},
            {"stage_type": "implementation", "model": "gpt-5.6-sol"},
        ]
    }
    assert single_pricing_model(entry) is None


def test_receipt_derives_cost_when_usage_is_known_but_dollars_are_not() -> None:
    entry = {
        "timestamp": "2026-10-01T00:00:00Z",
        "task": "Make cost visible",
        "execution_model": "gpt-5.6-sol",
        "tokens_provenance": "provider_reported",
        "prompt_tokens": 100_000,
        "completion_tokens": 10_000,
        "cache_read_tokens": 50_000,
        "cache_creation_tokens": 20_000,
    }
    receipt = build_shard_receipt(entry)
    expected = (100_000 * 4 + 10_000 * 20 + 50_000 * 0.4 + 20_000 * 5) / 1_000_000
    assert receipt.cost_raw == pytest.approx(expected)
    assert receipt.cost_provenance == COST_PROVENANCE_OFFICIAL_RATE
    assert receipt.cost_display.endswith(" est.")

    wire = receipt_to_dict(receipt, extended=True)
    assert wire["cost_usd"] == pytest.approx(expected)
    assert wire["cost_provenance"] == COST_PROVENANCE_OFFICIAL_RATE
    assert wire["cost_is_estimate"] is True


def test_provider_reported_cost_wins_over_rate_estimate() -> None:
    entry = {
        "timestamp": "2026-10-01T00:00:00Z",
        "task": "Keep provider cost",
        "execution_model": "gpt-5.6-sol",
        "estimated_cost": 1.23,
        "cost_provenance": "provider_reported",
        "tokens_provenance": "provider_reported",
        "prompt_tokens": 1_000_000,
        "completion_tokens": 1_000_000,
    }
    receipt = build_shard_receipt(entry)
    assert receipt.cost_raw == pytest.approx(1.23)
    assert receipt.cost_provenance == "provider_reported"


def test_sonnet_and_opus_55_cache_read_rates() -> None:
    assert official_rate("claude-sonnet-5-5").cached_input_per_mtok == 0.10
    assert official_rate("claude-opus-5-5").cached_input_per_mtok == 0.20


@pytest.mark.parametrize("alias", ["claude-haiku-5-5", "anthropic/claude-haiku-5-5", "claude-haiku-5.5", "anthropic/claude-haiku-5.5"])
def test_haiku_55_tier_rates(alias):
    rate = official_rate(alias)
    assert rate.long_context_threshold == 100_000
    assert estimate_usage_cost(alias, input_tokens=1) is None
    short = estimate_usage_cost(alias, input_tokens=1_000_000, output_tokens=1_000_000,
                                cache_read_tokens=1_000_000, cache_write_tokens=1_000_000,
                                cache_write_1h_tokens=1_000_000, long_context=False)
    long = estimate_usage_cost(alias, input_tokens=1_000_000, output_tokens=1_000_000,
                               cache_read_tokens=1_000_000, cache_write_tokens=1_000_000,
                               cache_write_1h_tokens=1_000_000, long_context=True)
    assert short.usd == pytest.approx(0.935)
    assert long.usd == pytest.approx(4.675)


def test_haiku_55_registry_display():
    from openshard.models.display_names import display_name_for
    assert display_name_for("anthropic/claude-haiku-5.5") == "Claude Haiku 5.5"


def test_december_rates_and_context_boundaries():
    from openshard.adapters.claude_hooks import _transcript_cost

    for model, short, long in [("gpt-6.3-astra", 8, 16), ("gpt-6.2-sol", 2, 4)]:
        assert estimate_usage_cost(model, input_tokens=1000, long_context=True).usd == pytest.approx(long / 1000)
        row = {"input": 271000, "cache_read": 1000, "output": 100}
        usage = {"complete": True, "by_model": {model: row}}
        assert _transcript_cost(usage) == pytest.approx((271000 + 50 + 500) * short / 1e6)
        row["cache_read"] += 1
        assert _transcript_cost(usage) is None
    for model, expected in [("claude-opus-5-6", 37.2), ("anthropic/claude-sonnet-5.6", 18.6),
                            ("claude-fable-5-2", 74.2), ("anthropic/claude-mythos-5.2", 74.2)]:
        price = estimate_usage_cost(model, input_tokens=10**6, output_tokens=10**6, cache_read_tokens=10**6,
                                    cache_write_tokens=10**6, cache_write_1h_tokens=10**6)
        assert price.usd == pytest.approx(expected)
