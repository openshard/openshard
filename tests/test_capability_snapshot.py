"""One capability answer per run: a fresh read when asked, one read at most, and off when the Platform is unreachable."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from openshard.sync import capabilities as caps
from openshard.sync import config as sync_config

ORG = "0f1e2d3c-4b5a-4697-8877-665544332211"
KEY = "osk_abcdEFGH_0123456789abcdefghijklmnopqrstuvwxyz"


def _env(tmp_path) -> dict:
    return {"OPENSHARD_HOME": str(tmp_path / "home"), sync_config.ENDPOINT_ENV: "https://platform.example.test",
            sync_config.ORG_ENV: ORG, sync_config.API_KEY_ENV: KEY}


def _link() -> sync_config.PlatformLink:
    return sync_config.PlatformLink(endpoint="https://platform.example.test", organisation_id=ORG,
                                    api_key=KEY, linked_at=None, source="env")


class TestCapabilitySnapshot:
    def test_a_toggle_applies_to_the_next_run_despite_a_fresh_cache(self, tmp_path):
        env = _env(tmp_path)
        now = 1_800_000_000.0
        caps._write_cache(caps.cache_path(env), _link(), frozenset(), now=now)  # fresh: everything off
        with patch("openshard.sync.capabilities.time.time", return_value=now + 5):
            cached = caps.LazyCapabilities(env, fetcher=lambda link: frozenset({"advanced_osn"}))
            assert cached.enabled("advanced_osn") is False  # an ordinary command trusts the cache
            run = caps.LazyCapabilities(env, refresh=True, fetcher=lambda link: frozenset({"advanced_osn"}))
            assert run.enabled("advanced_osn") is True  # a new run reads the Platform once
            assert run.state.source == caps.SOURCE_FRESH

    def test_one_snapshot_is_used_throughout_a_run(self, tmp_path):
        env = _env(tmp_path)
        answers = [frozenset({"advanced_osn", "supervisor_routing"}), frozenset()]
        calls = []

        def fetcher(link):
            calls.append(1)
            return answers.pop(0)

        run = caps.LazyCapabilities(env, refresh=True, fetcher=fetcher)
        assert run.enabled("advanced_osn") and run.enabled("supervisor_routing")
        assert not run.enabled("agent_budgets")
        # The Platform flips mid-run; this run does not notice.
        assert run.enabled("advanced_osn") and run.enabled("supervisor_routing")
        assert calls == [1]

    def test_nothing_is_read_until_a_feature_asks(self, tmp_path):
        run = caps.LazyCapabilities(_env(tmp_path), refresh=True, fetcher=lambda link: frozenset({"x"}))
        assert not run.looked_up

    def test_offline_fails_closed_and_the_negative_cache_is_honoured(self, tmp_path):
        env = _env(tmp_path)
        calls = []

        def down(link):
            calls.append(1)
            return None

        now = 1_800_000_000.0
        with patch("openshard.sync.capabilities.time.time", return_value=now):
            first = caps.LazyCapabilities(env, refresh=True, fetcher=down)
            assert first.enabled("advanced_osn") is False and first.state.source == caps.SOURCE_UNAVAILABLE
        with patch("openshard.sync.capabilities.time.time", return_value=now + 10):
            second = caps.LazyCapabilities(env, refresh=True, fetcher=down)
            assert second.enabled("advanced_osn") is False
        assert calls == [1]  # the remembered failure spared a second request
        assert first.state.reason == caps.REASON_UNAVAILABLE

    def test_no_link_means_off_without_a_request(self, tmp_path):
        run = caps.LazyCapabilities({"OPENSHARD_HOME": str(tmp_path)}, refresh=True,
                                    fetcher=lambda link: pytest.fail("must not fetch"))
        assert run.enabled("advanced_osn") is False
        assert run.state.reason == caps.REASON_NO_LINK
