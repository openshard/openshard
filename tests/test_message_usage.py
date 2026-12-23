"""Every message counts towards a session's tokens and price, however long it runs."""

import pytest

from openshard.adapters.message_usage import MAX_KEYS, record_message, settled_or_none

OPUS, SOL, HAIKU = "anthropic/claude-opus-5-6", "openai/gpt-6-sol", "claude-haiku-5-5"


def report(model=SOL, cost=None, input=1000, output=100, read=0, write=0):
    return {"cost": cost, "input": input, "output": output, "cache_creation": write, "cache_read": read, "model": model}


def session(*reports, excludes=True):
    buf: dict = {}
    for i, item in enumerate(reports):
        record_message(buf, f"m{i}", item, input_excludes_cache=excludes)
    return buf


def test_a_long_session_keeps_every_token_and_dollar():
    n = MAX_KEYS * 3 + 7
    buf = session(*[report(cost=0.01)] * n)
    assert buf["tokens_current"] == {"input": 1000 * n, "output": 100 * n, "cache_read": 0, "cache_creation": 0}
    assert buf["cost_total_usd"] == pytest.approx(0.01 * n)
    assert len(buf["usage_by_key"]) == MAX_KEYS and buf["usage_settled"]["messages"] == n - MAX_KEYS


def test_a_message_sent_again_replaces_itself():
    buf = session(report(output=1))
    assert record_message(buf, "m0", report(output=100), input_excludes_cache=True)
    assert not record_message(buf, "m0", report(output=100), input_excludes_cache=True)
    assert buf["tokens_current"]["output"] == 100


def test_no_price_from_the_agent_uses_the_list_rate_and_says_so():
    buf = session(report(cost=0), report())
    assert buf["cost_total_usd"] == pytest.approx(2 * (1000 * 2 + 100 * 10) / 1e6)
    assert buf["message_cost_source"] == "official_rate_estimate"


def test_an_agents_own_price_is_kept_and_the_gaps_are_filled():
    buf = session(report(cost=0.5), report())
    assert buf["cost_total_usd"] == pytest.approx(0.503)
    assert buf["message_cost_source"] is None


def test_the_length_of_each_message_picks_its_rate():
    short, long = report(HAIKU, input=90_000), report(HAIKU, input=60_000, read=50_000)
    buf = session(short, long)
    expected = (90_000 * 0.10 + 100 * 0.50 + 60_000 * 0.50 + 100 * 2.50 + 50_000 * 0.05) / 1e6
    assert buf["cost_total_usd"] == pytest.approx(expected)


@pytest.mark.parametrize(("bad", "excludes"), [
    (report("someone/unknown-model"), True),  # no published rate
    (report(None), True),
    (report(OPUS, write=500), True),  # two possible prices for a cache write
    (report(OPUS, write=None), True),  # not said whether there were any
    (report(SOL, read=500), False),  # not said whether input already counts them
])
def test_one_message_with_no_price_leaves_the_total_unknown_not_low(bad, excludes):
    buf = session(report(), bad, excludes=excludes)
    assert buf["cost_total_usd"] is None and buf["message_cost_missing"] is True
    assert buf["tokens_current"]["input"] == 2000


def test_a_message_with_no_tokens_needs_no_price():
    assert session(report(), report(None, input=0, output=0))["cost_total_usd"] is not None


def test_a_stored_total_is_checked_on_read():
    assert settled_or_none({"messages": 2, "input": 5, "output": True, "reported_usd": -1, "evil": "x"}) == {
        "input": 5, "output": 0, "cache_read": 0, "cache_creation": None, "reported": 0, "listed": 0, "unpriced": 0,
        "messages": 2, "reported_usd": 0.0, "listed_usd": 0.0}
    assert settled_or_none("x") is None and settled_or_none({"messages": 0}) is None
