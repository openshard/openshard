"""Per-profile counts and rates over recorded runs."""
from __future__ import annotations

import unittest

from openshard.history.metrics import ALL_PROFILES, compute_profile_stats


def _prun(**kwargs) -> dict:
    defaults = {
        "timestamp": "2026-04-25T10:00:00Z",
        "task": "do something",
        "execution_profile": "native_light",
        "execution_model": "openrouter/fast-model",
        "duration_seconds": 5.0,
        "verification_passed": None,
        "estimated_cost": 0.01,
        "retry_triggered": False,
    }
    defaults.update(kwargs)
    return defaults


class TestComputeProfileStats(unittest.TestCase):

    def test_empty_input_all_zero_counts(self):
        stats = compute_profile_stats([])
        for p in ALL_PROFILES:
            self.assertEqual(stats[p]["runs_count"], 0)

    def test_empty_input_sensible_none_values(self):
        stats = compute_profile_stats([])
        for p in ALL_PROFILES:
            self.assertIsNone(stats[p]["avg_cost"])
            self.assertIsNone(stats[p]["avg_duration"])
            self.assertIsNone(stats[p]["verification_pass_rate"])
            self.assertIsNone(stats[p]["retry_rate"])

    def test_run_without_profile_ignored(self):
        entry = _prun()
        del entry["execution_profile"]
        stats = compute_profile_stats([entry])
        for p in ALL_PROFILES:
            self.assertEqual(stats[p]["runs_count"], 0)

    def test_unknown_profile_ignored(self):
        entry = _prun(execution_profile="turbo_agent")
        stats = compute_profile_stats([entry])
        for p in ALL_PROFILES:
            self.assertEqual(stats[p]["runs_count"], 0)

    def test_runs_counted_per_profile(self):
        runs = [
            _prun(execution_profile="native_light"),
            _prun(execution_profile="native_light"),
            _prun(execution_profile="native_deep"),
        ]
        stats = compute_profile_stats(runs)
        self.assertEqual(stats["native_light"]["runs_count"], 2)
        self.assertEqual(stats["native_deep"]["runs_count"], 1)
        self.assertEqual(stats["native_swarm"]["runs_count"], 0)

    def test_avg_cost_correct(self):
        runs = [
            _prun(execution_profile="native_deep", estimated_cost=0.02),
            _prun(execution_profile="native_deep", estimated_cost=0.04),
        ]
        self.assertAlmostEqual(compute_profile_stats(runs)["native_deep"]["avg_cost"], 0.03)

    def test_avg_cost_none_when_missing(self):
        entry = _prun(execution_profile="native_light")
        del entry["estimated_cost"]
        self.assertIsNone(compute_profile_stats([entry])["native_light"]["avg_cost"])

    def test_avg_cost_partial_missing(self):
        e1 = _prun(execution_profile="native_light", estimated_cost=0.04)
        e2 = _prun(execution_profile="native_light")
        del e2["estimated_cost"]
        self.assertAlmostEqual(compute_profile_stats([e1, e2])["native_light"]["avg_cost"], 0.04)

    def test_avg_duration_correct(self):
        runs = [
            _prun(execution_profile="native_light", duration_seconds=4.0),
            _prun(execution_profile="native_light", duration_seconds=8.0),
        ]
        self.assertAlmostEqual(compute_profile_stats(runs)["native_light"]["avg_duration"], 6.0)

    def test_avg_duration_none_when_missing(self):
        entry = _prun(execution_profile="native_light")
        del entry["duration_seconds"]
        self.assertIsNone(compute_profile_stats([entry])["native_light"]["avg_duration"])

    def test_verification_pass_rate_correct(self):
        runs = [
            _prun(execution_profile="native_deep", verification_passed=True),
            _prun(execution_profile="native_deep", verification_passed=True),
            _prun(execution_profile="native_deep", verification_passed=False),
        ]
        self.assertAlmostEqual(
            compute_profile_stats(runs)["native_deep"]["verification_pass_rate"], 2 / 3
        )

    def test_verification_pass_rate_none_when_all_null(self):
        runs = [_prun(verification_passed=None), _prun(verification_passed=None)]
        self.assertIsNone(compute_profile_stats(runs)["native_light"]["verification_pass_rate"])

    def test_verification_pass_rate_ignores_nulls(self):
        runs = [
            _prun(execution_profile="native_light", verification_passed=True),
            _prun(execution_profile="native_light", verification_passed=None),
        ]
        self.assertAlmostEqual(
            compute_profile_stats(runs)["native_light"]["verification_pass_rate"], 1.0
        )

    def test_retry_rate_correct(self):
        runs = [
            _prun(execution_profile="native_swarm", retry_triggered=True),
            _prun(execution_profile="native_swarm", retry_triggered=False),
            _prun(execution_profile="native_swarm", retry_triggered=False),
            _prun(execution_profile="native_swarm", retry_triggered=False),
        ]
        self.assertAlmostEqual(compute_profile_stats(runs)["native_swarm"]["retry_rate"], 0.25)

    def test_retry_rate_zero_when_none_triggered(self):
        runs = [_prun(execution_profile="native_light", retry_triggered=False)]
        self.assertAlmostEqual(compute_profile_stats(runs)["native_light"]["retry_rate"], 0.0)

    def test_profiles_isolated_from_each_other(self):
        runs = [
            _prun(execution_profile="native_light", estimated_cost=0.01),
            _prun(execution_profile="native_deep", estimated_cost=0.99),
        ]
        stats = compute_profile_stats(runs)
        self.assertAlmostEqual(stats["native_light"]["avg_cost"], 0.01)
        self.assertAlmostEqual(stats["native_deep"]["avg_cost"], 0.99)
        self.assertIsNone(stats["native_swarm"]["avg_cost"])
