from __future__ import annotations

import unittest
from pathlib import Path

from click.testing import CliRunner

from openshard.cli.main import cli


class TestDemoCommand(unittest.TestCase):

    def test_demo_exits_zero(self):
        result = CliRunner().invoke(cli, ["demo"])
        self.assertEqual(result.exit_code, 0)

    def test_demo_default_contains_header(self):
        result = CliRunner().invoke(cli, ["demo"])
        self.assertIn("Openshard demo", result.output)

    def test_bare_demo_shows_the_example_receipt(self):
        out = CliRunner().invoke(cli, ["demo"]).output
        self.assertEqual(out, CliRunner().invoke(cli, ["demo", "shard"]).output)
        self.assertIn("Receipt:", out)

    def test_retired_scenarios_are_rejected(self):
        for scenario in ("readonly", "tier-dispatch"):
            self.assertEqual(CliRunner().invoke(cli, ["demo", "--scenario", scenario]).exit_code, 2)

    def test_scenario_feedback_mentions_real_subcommands(self):
        result = CliRunner().invoke(cli, ["demo", "--scenario", "feedback"])
        self.assertIn("openshard feedback accept", result.output)
        self.assertIn("openshard feedback retry --reason", result.output)
        self.assertIn("openshard feedback reject --reason", result.output)
        self.assertNotIn("--rating", result.output)
        self.assertNotIn("--outcome", result.output)

    def test_invalid_scenario_rejected(self):
        result = CliRunner().invoke(cli, ["demo", "--scenario", "bad"])
        self.assertNotEqual(result.exit_code, 0)

    def test_demo_does_not_create_runs_jsonl(self):
        runner = CliRunner()
        with runner.isolated_filesystem():
            runner.invoke(cli, ["demo"])
            self.assertFalse((Path(".openshard") / "runs.jsonl").exists())

    def test_demo_scenario_does_not_create_runs_jsonl(self):
        runner = CliRunner()
        with runner.isolated_filesystem():
            runner.invoke(cli, ["demo", "--scenario", "feedback"])
            self.assertFalse((Path(".openshard") / "runs.jsonl").exists())

    def test_default_output_no_forbidden_labels(self):
        result = CliRunner().invoke(cli, ["demo"])
        for label in ("[routing]", "[profile]", "[verification]"):
            self.assertNotIn(label, result.output)

    def test_all_scenarios_no_forbidden_labels(self):
        runner = CliRunner()
        forbidden = ["[routing]", "[profile]", "[verification]"]
        for scenario in ["feedback"]:
            result = runner.invoke(cli, ["demo", "--scenario", scenario])
            for label in forbidden:
                self.assertNotIn(
                    label,
                    result.output,
                    msg=f"Found '{label}' in --scenario {scenario} output",
                )
