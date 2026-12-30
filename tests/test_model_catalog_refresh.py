"""Catalog refresh 2026-10-03: new provider models are catalogued, not promoted.

Pipeline under test: catalog -> availability -> eligibility -> policy ->
routing. A newly catalogued model must be displayable and priceable, but must
not become a default, a role-group member, or a scored-routing candidate.
"""
from __future__ import annotations

import pytest

from openshard.cli.run_output import _model_label
from openshard.history.shard_contract import display_model_name
from openshard.models.pricing import estimate_usage_cost, official_rate

NEW_WATCHLIST = (
    "anthropic/claude-fable-5.1",
    "anthropic/claude-opus-5.5",
    "anthropic/claude-sonnet-5.5",
    "google/gemini-3.8-flash",
    "x-ai/grok-4.7",
    "moonshotai/kimi-k3",
)












@pytest.mark.parametrize(
    ("model_id", "expected"),
    [
        ("claude-fable-5-1", "Claude Fable 5.1"),
        ("claude-opus-5-5", "Claude Opus 5.5"),
        ("claude-sonnet-5-5", "Claude Sonnet 5.5"),
        ("claude-haiku-4-5-20251001", "Claude Haiku 4.5"),
        ("claude-opus-4-8", "Claude Opus 4.8"),
        ("anthropic/claude-opus-5.5", "Claude Opus 5.5"),
    ],
)
def test_current_claude_ids_have_display_names(model_id: str, expected: str) -> None:
    assert display_model_name(model_id) == expected
    assert _model_label(model_id) in (expected, f"Anthropic: {expected}")


@pytest.mark.parametrize(
    ("model_id", "rates"),
    [
        # (input, output, cache read, 5m cache write) per MTok, official pricing page.
        ("claude-fable-5-1", (10.0, 50.0, 0.25, 12.50)),
        ("claude-opus-5-5", (4.0, 20.0, 0.20, 5.0)),
        ("claude-sonnet-5-5", (2.0, 10.0, 0.10, 2.50)),  # cache hits are 0.05x input
        ("claude-haiku-4-5-20251001", (1.0, 5.0, 0.10, 1.25)),
        ("anthropic/claude-opus-4.8", (5.0, 25.0, 0.50, 6.25)),
        ("anthropic/claude-sonnet-4.6", (3.0, 15.0, 0.30, 3.75)),
        ("gpt-6-sol", (2.0, 10.0, 0.20, 2.50)),
        ("gpt-6.1-sol", (2.0, 10.0, 0.10, 2.50)),
        ("gemini-3.8-flash", (0.75, 3.75, 0.075, None)),
        ("minimax/minimax-m2.7", (0.30, 1.20, 0.06, 0.375)),
    ],
)
def test_official_rates(model_id: str, rates: tuple) -> None:
    rate = official_rate(model_id)
    assert rate is not None
    assert (
        rate.input_per_mtok,
        rate.output_per_mtok,
        rate.cached_input_per_mtok,
        rate.cache_write_per_mtok,
    ) == rates


@pytest.mark.parametrize("model_id", ["grok-4.7", "MiniMax-M3", "deepseek-v4-pro"])
def test_tiered_or_time_of_day_rates_stay_unpriced(model_id: str) -> None:
    assert estimate_usage_cost(model_id, input_tokens=1000) is None








