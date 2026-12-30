"""Run-level cost and retry accounting (history/run_cost.py) and its capture in the run record."""

from __future__ import annotations

import pytest

from openshard.history.run_cost import run_total_cost, stored_retry_attempts

SONNET = "anthropic/claude-sonnet-4.6"
OPUS = "anthropic/claude-opus-4.7"








class TestStoredAttempts:
    def _entry(self, attempts):
        return {"retry_attempts": attempts}


    @pytest.mark.parametrize("bad", [None, [], "x", [{"model": ""}], [{"model": 3}], [42]])
    def test_malformed_is_none(self, bad):
        assert stored_retry_attempts(self._entry(bad)) is None



class TestRunTotal:

    def test_no_retry_first_generation_is_the_run(self):
        assert run_total_cost({"estimated_cost": 0.001, "retry_triggered": False}) == (0.001, True)
        assert run_total_cost({"estimated_cost": 0.001}) == (0.001, True)


    def test_historical_retried_record_is_not_completed_by_guessing(self):
        # Older Core: first attempt in estimated_cost, at most the last escalation in
        # retry_estimated_cost, no attempts. Nothing is added.
        old = {"estimated_cost": 0.001, "retry_triggered": True, "retry_estimated_cost": 0.0146,
               "fixer_model": SONNET}
        assert run_total_cost(old) == (0.001, False)









