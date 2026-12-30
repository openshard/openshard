from __future__ import annotations

import pytest

from openshard.cost.baseline import compute_cost

_FAKE_CACHE = {
    "cached_at": 9999999999.0,
    "models": {
        "openrouter": [
            {
                "id": "openai/gpt-5.4-mini",
                "pricing": {"prompt": "0.00000075", "completion": "0.0000045"},
            },
            {
                "id": "bad/malformed",
                "pricing": {"prompt": "not-a-number", "completion": "0.001"},
            },
            {
                "id": "bad/empty-pricing",
                "pricing": {},
            },
        ]
    },
}


def test_known_model_uses_model_pricing():
    # anthropic/claude-sonnet-4.6 is in MODEL_PRICING — no cache access needed
    cost = compute_cost("anthropic/claude-sonnet-4.6", 1_000_000, 1_000_000)
    assert cost == pytest.approx(3.00 + 15.00)












