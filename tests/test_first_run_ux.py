"""Tests for first-run UX: load_config() defaults, env-var injection, provider detection."""
from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.config.settings import is_agent_environment, is_ci_or_agent_environment, load_config

_NO_API_KEYS = {
    "OPENROUTER_API_KEY": "",
    "ANTHROPIC_API_KEY": "",
    "OPENAI_API_KEY": "",
    "OPENSHARD_CONFIG": "",
}

def _runner() -> CliRunner:
    return CliRunner()


class TestLoadConfigNoFile(unittest.TestCase):

    def test_no_file_means_an_empty_config(self):
        with patch.dict(os.environ, {**_NO_API_KEYS, "CI": "", "GITHUB_ACTIONS": "", "GITLAB_CI": "", "OPENSHARD_AGENT": ""}):
            with _runner().isolated_filesystem():
                self.assertEqual(load_config(), {})

    def test_api_keys_never_enter_the_config(self):
        keys = {"OPENROUTER_API_KEY": "k1", "ANTHROPIC_API_KEY": "k2", "OPENAI_API_KEY": "k3", "OPENSHARD_CONFIG": ""}
        with patch.dict(os.environ, keys):
            with _runner().isolated_filesystem():
                self.assertFalse(set(keys.values()) & set(map(str, load_config().values())))


class TestLoadConfigApiKeyInjection(unittest.TestCase):


    def test_load_config_env_key_not_injected_when_absent(self):
        """Unset env vars do not appear as keys (or are None/empty) in the default config."""
        with patch.dict(os.environ, _NO_API_KEYS, clear=False):
            with _runner().isolated_filesystem():
                cfg = load_config()
                # Key should not be present or should be falsy when env var is empty/unset
                self.assertFalse(cfg.get("openrouter_api_key"))
                self.assertFalse(cfg.get("anthropic_api_key"))
                self.assertFalse(cfg.get("openai_api_key"))


class TestLoadConfigFileStillWorks(unittest.TestCase):

    def test_load_config_file_still_works_when_present(self):
        """An existing .openshard/config.yml is read normally — injection path not taken."""
        env = {**_NO_API_KEYS, "OPENROUTER_API_KEY": "should-not-appear"}
        with patch.dict(os.environ, env, clear=False):
            with _runner().isolated_filesystem():
                config_dir = Path(".openshard")
                config_dir.mkdir(parents=True)
                config_file = config_dir / "config.yml"
                file_data = {
                    "approval_mode": "ask",
                    "model_tiers": [],
                    "workflow": "direct",
                }
                config_file.write_text(
                    yaml.safe_dump(file_data, sort_keys=False), encoding="utf-8"
                )
                cfg = load_config()
                # Config values from file are present
                self.assertEqual(cfg["approval_mode"], "ask")
                self.assertEqual(cfg["workflow"], "direct")
                # API key is NOT injected when reading from a real file
                self.assertNotIn("openrouter_api_key", cfg)


# ---------------------------------------------------------------------------
# 5. detect_provider: auto-detects from available API keys
# ---------------------------------------------------------------------------

_NO_KEYS = {
    "OPENROUTER_API_KEY": "",
    "ANTHROPIC_API_KEY": "",
    "OPENAI_API_KEY": "",
    "CI": "",
    "GITHUB_ACTIONS": "",
    "GITLAB_CI": "",
    "NO_COLOR": "",
    "OPENSHARD_AGENT": "",
    "OPENSHARD_CONFIG": "",
}


# ---------------------------------------------------------------------------
# 6. is_agent_environment: CI/agent env var detection
# ---------------------------------------------------------------------------


class TestIsAgentEnvironment(unittest.TestCase):

    def test_false_by_default(self):
        with patch.dict(os.environ, _NO_KEYS, clear=True):
            self.assertFalse(is_agent_environment())

    def test_true_for_ci(self):
        with patch.dict(os.environ, {**_NO_KEYS, "CI": "true"}, clear=True):
            self.assertTrue(is_agent_environment())

    def test_true_for_github_actions(self):
        with patch.dict(os.environ, {**_NO_KEYS, "GITHUB_ACTIONS": "true"}, clear=True):
            self.assertTrue(is_agent_environment())

    def test_true_for_openshard_agent(self):
        with patch.dict(os.environ, {**_NO_KEYS, "OPENSHARD_AGENT": "1"}, clear=True):
            self.assertTrue(is_agent_environment())

    def test_false_for_no_color(self):
        """NO_COLOR is a colour preference, not an agent environment (audit fix)."""
        with patch.dict(os.environ, {**_NO_KEYS, "NO_COLOR": "1"}, clear=True):
            self.assertFalse(is_agent_environment())

class TestIsCiOrAgentEnvironment(unittest.TestCase):
    """is_ci_or_agent_environment() is the onboarding-gate predicate; unlike
    is_agent_environment() it excludes NO_COLOR (a human colour preference)."""

    def test_false_by_default(self):
        with patch.dict(os.environ, _NO_KEYS, clear=True):
            self.assertFalse(is_ci_or_agent_environment())

    def test_true_for_ci(self):
        with patch.dict(os.environ, {**_NO_KEYS, "CI": "true"}, clear=True):
            self.assertTrue(is_ci_or_agent_environment())

    def test_true_for_github_actions(self):
        with patch.dict(os.environ, {**_NO_KEYS, "GITHUB_ACTIONS": "true"}, clear=True):
            self.assertTrue(is_ci_or_agent_environment())

    def test_true_for_gitlab_ci(self):
        with patch.dict(os.environ, {**_NO_KEYS, "GITLAB_CI": "true"}, clear=True):
            self.assertTrue(is_ci_or_agent_environment())

    def test_true_for_openshard_agent(self):
        with patch.dict(os.environ, {**_NO_KEYS, "OPENSHARD_AGENT": "1"}, clear=True):
            self.assertTrue(is_ci_or_agent_environment())

    def test_false_for_no_color(self):
        """NO_COLOR alone is NOT an agent/CI signal (regression guard)."""
        with patch.dict(os.environ, {**_NO_KEYS, "NO_COLOR": "1"}, clear=True):
            self.assertFalse(is_ci_or_agent_environment())


# ---------------------------------------------------------------------------
# 9. openshard env command
# ---------------------------------------------------------------------------


class TestEnvCommand(unittest.TestCase):

    def _run(self, extra_env: dict | None = None) -> object:
        env = dict(_NO_KEYS)
        if extra_env:
            env.update(extra_env)
        runner = CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, env, clear=True):
                return runner.invoke(cli, ["env"])

    def test_exits_zero(self):
        result = self._run()
        self.assertEqual(result.exit_code, 0, msg=result.output)
        self.assertIn("Agent mode", result.output)

    def test_shows_agent_yes_with_ci(self):
        result = self._run({"CI": "true"})
        self.assertIn("yes", result.output)
        self.assertIn("CI", result.output)

    def test_never_prints_key_value(self):
        result = self._run({"OPENROUTER_API_KEY": "sk-super-secret-key-xyz"})
        self.assertNotIn("sk-super-secret-key-xyz", result.output)


# ---------------------------------------------------------------------------
# 10. First-run gate: _should_run_onboarding + CLI entrypoint
# ---------------------------------------------------------------------------

_NO_AGENT_ENV = {
    **_NO_API_KEYS,
    "CI": "",
    "GITHUB_ACTIONS": "",
    "GITLAB_CI": "",
    "OPENSHARD_AGENT": "",
    "NO_COLOR": "",
}


class TestFirstRunGate(unittest.TestCase):

    def test_cli_no_args_calls_render_home_after_onboarding_complete(self):
        """After completed_at set, openshard no-args calls render_home (not onboarding)."""
        import yaml
        runner = CliRunner()
        with runner.isolated_filesystem():
            Path(".openshard").mkdir()
            Path(".openshard/config.yml").write_text(
                yaml.safe_dump({"onboarding": {"completed_at": "2026-06-13T10:00:00+00:00"}}),
                encoding="utf-8",
            )
            with patch.dict(os.environ, _NO_AGENT_ENV, clear=False):
                with patch("openshard.cli.ui.onboarding.run_onboarding_flow") as mock_flow:
                    with patch("openshard.cli.ui.home.render_home") as mock_home:
                        runner.invoke(cli, [])
        mock_flow.assert_not_called()
        mock_home.assert_called_once()

    def test_cli_no_args_does_not_launch_textual_in_ci(self):
        """In CI environment, run_onboarding_flow is never called."""
        runner = CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, {**_NO_AGENT_ENV, "CI": "true"}, clear=False):
                with patch("openshard.cli.ui.onboarding.run_onboarding_flow") as mock_flow:
                    with patch("openshard.cli.ui.home.render_home"):
                        runner.invoke(cli, [])
        mock_flow.assert_not_called()

    def test_skip_writes_completed_at(self):
        """After run_onboarding_flow writes a skip, completed_at is present in config."""
        import yaml
        runner = CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, _NO_AGENT_ENV, clear=False):
                # Simulate _write_onboarding_config with skipped=True
                from openshard.cli.ui.onboarding import _write_onboarding_config
                _write_onboarding_config({"skipped": True})
                cfg = yaml.safe_load(Path(".openshard/config.yml").read_text(encoding="utf-8"))
        self.assertIn("completed_at", cfg["onboarding"])
        self.assertTrue(cfg["onboarding"]["skipped"])

    def test_skip_writes_marker_so_flow_does_not_reappear(self):
        """After skip, is_first_run() returns False."""
        runner = CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, {**_NO_AGENT_ENV, "OPENSHARD_CONFIG": ""}, clear=False):
                from openshard.cli.ui.onboarding import _write_onboarding_config
                _write_onboarding_config({"skipped": True})
                # Point config loader at the written file
                cfg_path = str(Path(".openshard/config.yml"))
                with patch.dict(os.environ, {"OPENSHARD_CONFIG": cfg_path}, clear=False):
                    from openshard.config.onboarding import is_first_run
                    self.assertFalse(is_first_run())


    def test_no_api_keys_written_to_config(self):
        """After writing onboarding config, no _API_KEY appears in config file."""
        runner = CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, {**_NO_AGENT_ENV, "ANTHROPIC_API_KEY": "sk-secret"}, clear=False):
                from openshard.cli.ui.onboarding import _write_onboarding_config
                _write_onboarding_config({"user_type": "human", "executor": "native",
                                          "provider_route": "openrouter", "provider": "openrouter",
                                          "safety_profile": "recommended"})
                raw = Path(".openshard/config.yml").read_text(encoding="utf-8")
        self.assertNotIn("API_KEY", raw)
        self.assertNotIn("sk-secret", raw)

    def test_onboarding_config_saves_executor(self):
        """_write_onboarding_config saves executor field."""
        import yaml
        runner = CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, _NO_AGENT_ENV, clear=False):
                from openshard.cli.ui.onboarding import _write_onboarding_config
                _write_onboarding_config({"executor": "claude_code"})
                cfg = yaml.safe_load(Path(".openshard/config.yml").read_text(encoding="utf-8"))
        self.assertEqual(cfg["onboarding"]["executor"], "claude_code")


    def test_planned_executor_saves_value_no_routing_change(self):
        """Selecting a planned executor saves its value; no routing fields are set."""
        import yaml
        runner = CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, _NO_AGENT_ENV, clear=False):
                from openshard.cli.ui.onboarding import _write_onboarding_config
                _write_onboarding_config({"executor": "goose"})
                cfg = yaml.safe_load(Path(".openshard/config.yml").read_text(encoding="utf-8"))
        self.assertEqual(cfg["onboarding"]["executor"], "goose")
        # No routing-related keys outside onboarding block
        self.assertNotIn("routing", cfg)


    def test_onboarding_preserves_existing_config_keys(self):
        """Writing onboarding block preserves other config keys."""
        import yaml
        runner = CliRunner()
        with runner.isolated_filesystem():
            Path(".openshard").mkdir()
            Path(".openshard/config.yml").write_text(
                yaml.safe_dump({"approval_mode": "ask", "workflow": "direct"}), encoding="utf-8"
            )
            with patch.dict(os.environ, _NO_AGENT_ENV, clear=False):
                from openshard.cli.ui.onboarding import _write_onboarding_config
                _write_onboarding_config({"user_type": "human"})
                cfg = yaml.safe_load(Path(".openshard/config.yml").read_text(encoding="utf-8"))
        self.assertEqual(cfg["approval_mode"], "ask")
        self.assertEqual(cfg["workflow"], "direct")

# ---------------------------------------------------------------------------
# 11. setup --agent --json command
# ---------------------------------------------------------------------------


class TestSetupAgentJson(unittest.TestCase):

    def _run(self, extra_env: dict | None = None) -> object:
        env = {**_NO_AGENT_ENV, **(extra_env or {})}
        runner = CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, env, clear=False):
                return runner.invoke(cli, ["setup", "--agent", "--json"])

    def test_exits_zero(self):
        result = self._run()
        self.assertEqual(result.exit_code, 0, result.output)

    def test_returns_valid_json(self):
        import json
        result = self._run()
        data = json.loads(result.output)
        self.assertIsInstance(data, dict)

    def test_interactive_false(self):
        import json
        result = self._run()
        data = json.loads(result.output)
        self.assertFalse(data["interactive"])

    def test_onboarding_completed_false_when_no_config(self):
        import json
        result = self._run()
        data = json.loads(result.output)
        self.assertFalse(data["onboarding_completed"])

    def test_onboarding_completed_true_after_init(self):
        import json

        import yaml
        runner = CliRunner()
        with runner.isolated_filesystem():
            Path(".openshard").mkdir()
            Path(".openshard/config.yml").write_text(
                yaml.safe_dump({"onboarding": {"completed_at": "2026-06-13T10:00:00+00:00"}}),
                encoding="utf-8",
            )
            with patch.dict(os.environ, _NO_AGENT_ENV, clear=False):
                result = runner.invoke(cli, ["setup", "--agent", "--json"])
        data = json.loads(result.output)
        self.assertTrue(data["onboarding_completed"])


    def test_next_actions_present(self):
        import json
        result = self._run()
        data = json.loads(result.output)
        self.assertIsInstance(data["next_actions"], list)
        self.assertGreater(len(data["next_actions"]), 0)


    def test_legacy_executor_value_preserved(self):
        import json

        import yaml
        runner = CliRunner()
        with runner.isolated_filesystem():
            Path(".openshard").mkdir()
            Path(".openshard/config.yml").write_text(
                yaml.safe_dump({"onboarding": {
                    "completed_at": "2026-06-13T10:00:00+00:00",
                    "executor": "claude_code",
                }}),
                encoding="utf-8",
            )
            with patch.dict(os.environ, _NO_AGENT_ENV, clear=False):
                result = runner.invoke(cli, ["setup", "--agent", "--json"])
        data = json.loads(result.output)
        # Legacy executor value passes through unchanged (advisory only).
        self.assertEqual(data["executor"], "claude_code")


class TestExistingCommandsUnbroken(unittest.TestCase):

    def test_doctor_exits_zero(self):
        runner = CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, _NO_AGENT_ENV, clear=False):
                result = runner.invoke(cli, ["doctor"])
        self.assertEqual(result.exit_code, 0, result.output)

    def test_init_yes_exits_zero(self):
        runner = CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, _NO_AGENT_ENV, clear=False):
                result = runner.invoke(cli, ["init", "--yes"])
        self.assertEqual(result.exit_code, 0, result.output)


class TestCliSelectScreenPilot(unittest.TestCase):
    """Arrow-key selection path is testable: drive _SelectScreen via pilot."""

    def test_navigate_and_confirm_selects_value(self):
        import asyncio

        from openshard.cli.ui.onboarding import _build_select_app_class
        from openshard.onboarding.choices import USER_TYPE_CHOICES

        async def _run():
            Sel = _build_select_app_class()
            app = Sel("Who is using Openshard?", USER_TYPE_CHOICES)
            async with app.run_test() as pilot:
                await pilot.press("down")   # highlight index 1
                await pilot.press("enter")  # confirm
            return app.selected_value, app.skipped

        value, skipped = asyncio.run(_run())
        self.assertEqual(value, "agent")
        self.assertFalse(skipped)

    def test_escape_skips(self):
        import asyncio

        from openshard.cli.ui.onboarding import _build_select_app_class
        from openshard.onboarding.choices import USER_TYPE_CHOICES

        async def _run():
            Sel = _build_select_app_class()
            app = Sel("Who is using Openshard?", USER_TYPE_CHOICES)
            async with app.run_test() as pilot:
                await pilot.press("escape")
            return app.selected_value, app.skipped

        value, skipped = asyncio.run(_run())
        self.assertIsNone(value)
        self.assertTrue(skipped)

    def test_info_screen_enter_continues(self):
        import asyncio

        from openshard.cli.ui.onboarding import _build_info_app_class

        async def _run(key):
            Info = _build_info_app_class()
            app = Info("body text", "footer")
            async with app.run_test() as pilot:
                await pilot.press(key)
            return app.skipped

        self.assertFalse(asyncio.run(_run("enter")))
        self.assertTrue(asyncio.run(_run("escape")))


class TestOnboardingWordingAndSummary(unittest.TestCase):
    """Executor question wording + finish-summary rendering (incl. legacy values)."""

    def test_finish_summary_new_executor_label(self):
        from openshard.cli.ui.onboarding import _finish_summary_body
        body = _finish_summary_body({"executor": "cli_agent"})
        self.assertIn("Connect an installed CLI agent", body)

    def test_finish_summary_renders_legacy_executor(self):
        from openshard.cli.ui.onboarding import _finish_summary_body
        # A config carrying a legacy value still renders a friendly label, no crash.
        body = _finish_summary_body({"executor": "goose"})
        self.assertIn("Goose", body)

    def test_finish_summary_native_recommended_wording(self):
        from openshard.cli.ui.onboarding import _finish_summary_body
        body = _finish_summary_body({"executor": "native"})
        self.assertIn("Openshard Native", body)
        self.assertNotIn("local runner", body.lower())


class TestIsFirstRunGuards(unittest.TestCase):
    """is_first_run() must not treat bundled defaults / env keys as completed."""

    def test_openrouter_key_does_not_complete_onboarding(self):
        """Detecting OPENROUTER_API_KEY must not falsely mark onboarding complete."""
        from openshard.config import onboarding as ob
        runner = CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, {**_NO_AGENT_ENV, "OPENSHARD_CONFIG": "",
                                          "OPENROUTER_API_KEY": "sk-test"}, clear=False):
                self.assertTrue(ob.is_first_run())

    def test_default_config_with_marker_ignored_without_user_file(self):
        """Even if load_config synthesised a completed onboarding block, the absence
        of a real on-disk user config means it is still a first run."""
        from openshard.config import onboarding as ob
        runner = CliRunner()
        completed = ({"onboarding": {"completed_at": "2026-01-01T00:00:00+00:00"}}, True, None)
        with runner.isolated_filesystem():
            with patch.dict(os.environ, {**_NO_AGENT_ENV, "OPENSHARD_CONFIG": ""}, clear=False):
                # find_config_path() returns None (no user file) -> first run wins
                # before load_config_safe is even consulted.
                with patch("openshard.config.settings.load_config_safe", return_value=completed):
                    self.assertTrue(ob.is_first_run())


class TestFreshNewUserScenario(unittest.TestCase):
    """Regression for the manual fake-new-user report: fresh isolated home +
    fresh repo + no onboarding marker."""

    def _fake_home_env(self, tmp: Path) -> dict:
        home = tmp / "home"
        (home / "AppData" / "Roaming").mkdir(parents=True, exist_ok=True)
        (home / "AppData" / "Local").mkdir(parents=True, exist_ok=True)
        return {
            **_NO_AGENT_ENV,
            "OPENSHARD_CONFIG": "",
            "USERPROFILE": str(home),
            "HOME": str(home),
            "APPDATA": str(home / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(home / "AppData" / "Local"),
        }

    def test_human_tty_launches_onboarding(self):
        """Fresh human + TTY in a fresh repo => onboarding gate opens."""
        import io

        from openshard.cli.ui.onboarding import _should_run_onboarding

        class _FakeTTY(io.StringIO):
            def isatty(self) -> bool:
                return True

        runner = CliRunner()
        with runner.isolated_filesystem() as fs:
            Path(".git").mkdir()
            with patch.dict(os.environ, self._fake_home_env(Path(fs)), clear=False):
                with patch("sys.stdin", _FakeTTY()), patch("sys.stdout", _FakeTTY()):
                    self.assertTrue(_should_run_onboarding())

    def test_agent_json_non_interactive_and_not_completed(self):
        """The agent JSON path stays non-interactive and reports not-completed."""
        import json

        runner = CliRunner()
        with runner.isolated_filesystem() as fs:
            Path(".git").mkdir()
            with patch.dict(os.environ, self._fake_home_env(Path(fs)), clear=False):
                with patch("openshard.cli.ui.onboarding.run_onboarding_flow") as flow:
                    result = runner.invoke(cli, ["setup", "--agent", "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        data = json.loads(result.output)
        self.assertFalse(data["interactive"])
        self.assertFalse(data["config_found"])
        self.assertFalse(data["onboarding_completed"])
        flow.assert_not_called()

    def test_completed_user_not_nagged(self):
        """An existing user with completed onboarding is not sent through it again."""
        import yaml

        from openshard.config import onboarding as ob
        runner = CliRunner()
        with runner.isolated_filesystem():
            Path(".openshard").mkdir()
            Path(".openshard/config.yml").write_text(
                yaml.safe_dump({"onboarding": {"completed_at": "2026-06-13T10:00:00+00:00"}}),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {**_NO_AGENT_ENV, "OPENSHARD_CONFIG": ""}, clear=False):
                self.assertFalse(ob.is_first_run())


if __name__ == "__main__":
    unittest.main()
