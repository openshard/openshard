from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from openshard.config import onboarding as ob

_NO_KEYS = {"OPENROUTER_API_KEY": "", "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": ""}


class TestRedact(unittest.TestCase):
    def test_masks_secret_keys(self):
        out = ob.redact({"api_key": "abc", "token": "t", "secret": "s", "password": "p"})
        self.assertEqual(out["api_key"], "***REDACTED***")
        self.assertEqual(out["token"], "***REDACTED***")
        self.assertEqual(out["secret"], "***REDACTED***")
        self.assertEqual(out["password"], "***REDACTED***")

    def test_leaves_non_secret_values(self):
        out = ob.redact({"workflow": "auto", "cost": 0.1})
        self.assertEqual(out, {"workflow": "auto", "cost": 0.1})

    def test_recurses_into_nested(self):
        out = ob.redact({"provider": {"api_key": "x", "name": "openrouter"}})
        self.assertEqual(out["provider"]["api_key"], "***REDACTED***")
        self.assertEqual(out["provider"]["name"], "openrouter")

    def test_recurses_into_lists(self):
        out = ob.redact([{"token": "x"}, {"name": "y"}])
        self.assertEqual(out[0]["token"], "***REDACTED***")
        self.assertEqual(out[1]["name"], "y")

    def test_leaves_empty_and_none(self):
        out = ob.redact({"api_key": "", "token": None})
        self.assertEqual(out["api_key"], "")
        self.assertIsNone(out["token"])

    def test_is_secret_key(self):
        self.assertTrue(ob.is_secret_key("OPENROUTER_API_KEY"))
        self.assertTrue(ob.is_secret_key("access_token"))
        self.assertFalse(ob.is_secret_key("model"))


class TestOptionsCatalog(unittest.TestCase):
    def test_shape(self):
        cat = ob.options_catalog()
        self.assertIn("output_modes", cat)
        self.assertTrue(all("key" in o and "label" in o for o in cat["output_modes"]))


class TestDetectGitRepo(unittest.TestCase):
    def test_true_when_dot_git_present(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            (Path(td) / ".git").mkdir()
            self.assertTrue(ob.detect_git_repo(Path(td)))

    def test_false_when_no_dot_git_in_chain(self):
        # The home dir may itself be a git repo, so force every .git probe to miss
        # and confirm the parent walk completes and returns False.
        import tempfile

        real_exists = Path.exists

        def fake_exists(self):
            if self.name == ".git":
                return False
            return real_exists(self)

        with tempfile.TemporaryDirectory() as td:
            with patch.object(Path, "exists", fake_exists):
                self.assertFalse(ob.detect_git_repo(Path(td)))


class TestBuildState(unittest.TestCase):
    def _state(self, onboarding, env=None, config_found=True, config_valid=True, path=None):
        with patch.dict(os.environ, {**_NO_KEYS, **(env or {})}, clear=False):
            return ob.build_state(
                version="9.9.9",
                config_found=config_found,
                config_path=path,
                config_valid=config_valid,
                onboarding=onboarding,
            )

    def test_all_shared_keys_present(self):
        st = self._state({})
        for k in ("openshard_version", "config_found", "config_path_display",
                  "config_valid", "mode", "provider", "model_mode",
                  "output_mode", "warnings", "next_steps"):
            self.assertIn(k, st)

    def test_no_config_adds_next_step(self):
        st = self._state({}, config_found=False)
        self.assertTrue(any("openshard setup" in s for s in st["next_steps"]))

    def test_malformed_adds_warning(self):
        st = self._state({}, config_valid=False)
        self.assertTrue(any("could not be parsed" in w for w in st["warnings"]))


    def test_display_path_is_relative(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / ".openshard" / "config.yml"
            p.parent.mkdir(parents=True)
            p.write_text("{}", encoding="utf-8")
            st = ob.build_state(version="1", config_found=True, config_path=p,
                                config_valid=True, onboarding={}, cwd=Path(td))
        self.assertEqual(st["config_path_display"], ".openshard/config.yml")
        self.assertNotIn(":", st["config_path_display"] or "")


class TestIsFirstRun(unittest.TestCase):
    """is_first_run() returns True until onboarding.completed_at is written."""

    def _write_config(self, tmpdir: Path, onboarding_block: dict | None) -> None:
        cfg_dir = tmpdir / ".openshard"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        data: dict = {"approval_mode": "smart"}
        if onboarding_block is not None:
            data["onboarding"] = onboarding_block
        (cfg_dir / "config.yml").write_text(
            __import__("yaml").safe_dump(data), encoding="utf-8"
        )

    def test_true_when_no_config_file(self):
        runner = __import__("click.testing", fromlist=["CliRunner"]).CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, {"OPENSHARD_CONFIG": ""}, clear=False):
                self.assertTrue(ob.is_first_run())

    def test_true_when_no_onboarding_block(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / ".openshard" / "config.yml"
            cfg_path.parent.mkdir(parents=True)
            cfg_path.write_text(__import__("yaml").safe_dump({"approval_mode": "smart"}), encoding="utf-8")
            with patch.dict(os.environ, {"OPENSHARD_CONFIG": str(cfg_path)}, clear=False):
                self.assertTrue(ob.is_first_run())

    def test_true_when_onboarding_block_has_no_completed_at(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / ".openshard" / "config.yml"
            cfg_path.parent.mkdir(parents=True)
            cfg_path.write_text(
                __import__("yaml").safe_dump({"onboarding": {"mode": "native"}}), encoding="utf-8"
            )
            with patch.dict(os.environ, {"OPENSHARD_CONFIG": str(cfg_path)}, clear=False):
                self.assertTrue(ob.is_first_run())

    def test_false_when_completed_at_is_set(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / ".openshard" / "config.yml"
            cfg_path.parent.mkdir(parents=True)
            cfg_path.write_text(
                __import__("yaml").safe_dump(
                    {"onboarding": {"completed_at": "2026-06-13T10:00:00+00:00"}}
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"OPENSHARD_CONFIG": str(cfg_path)}, clear=False):
                self.assertFalse(ob.is_first_run())

    def test_false_when_completed_at_set_and_skipped_true(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / ".openshard" / "config.yml"
            cfg_path.parent.mkdir(parents=True)
            cfg_path.write_text(
                __import__("yaml").safe_dump(
                    {"onboarding": {"completed_at": "2026-06-13T10:00:00+00:00", "skipped": True}}
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"OPENSHARD_CONFIG": str(cfg_path)}, clear=False):
                self.assertFalse(ob.is_first_run())


class TestShouldRunOnboarding(unittest.TestCase):
    """_should_run_onboarding() returns False in CI/non-TTY/post-init."""

    def setUp(self):
        from openshard.cli.ui.onboarding import _should_run_onboarding
        self._fn = _should_run_onboarding

    def test_false_when_not_first_run(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / ".openshard" / "config.yml"
            cfg_path.parent.mkdir(parents=True)
            cfg_path.write_text(
                __import__("yaml").safe_dump(
                    {"onboarding": {"completed_at": "2026-06-13T10:00:00+00:00"}}
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"OPENSHARD_CONFIG": str(cfg_path)}, clear=False):
                self.assertFalse(self._fn())

    def test_false_when_non_tty(self):
        import io
        runner = __import__("click.testing", fromlist=["CliRunner"]).CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, {"OPENSHARD_CONFIG": "", "CI": "", "GITHUB_ACTIONS": "",
                                          "GITLAB_CI": "", "OPENSHARD_AGENT": "", "NO_COLOR": ""}, clear=False):
                with patch("sys.stdin", io.StringIO("")):
                    # sys.stdin.isatty() returns False for StringIO
                    self.assertFalse(self._fn())

    def test_true_when_first_run_and_tty(self):
        import io

        class _FakeTTY(io.StringIO):
            def isatty(self) -> bool:
                return True

        runner = __import__("click.testing", fromlist=["CliRunner"]).CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, {"OPENSHARD_CONFIG": "", "CI": "", "GITHUB_ACTIONS": "",
                                          "GITLAB_CI": "", "OPENSHARD_AGENT": "", "NO_COLOR": ""}, clear=False):
                with patch("sys.stdin", _FakeTTY()):
                    with patch("sys.stdout", _FakeTTY()):
                        result = self._fn()
        self.assertTrue(result)

    def test_true_for_human_tty_even_with_no_color(self):
        """Regression: a real human in a TTY who set NO_COLOR still gets onboarding.

        NO_COLOR is a colour preference (no-color.org), not an agent signal, so it
        must not skip first-run onboarding (previously it did, sending fresh users
        straight to the dashboard)."""
        import io

        class _FakeTTY(io.StringIO):
            def isatty(self) -> bool:
                return True

        runner = __import__("click.testing", fromlist=["CliRunner"]).CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, {"OPENSHARD_CONFIG": "", "CI": "", "GITHUB_ACTIONS": "",
                                          "GITLAB_CI": "", "OPENSHARD_AGENT": "", "NO_COLOR": "1"}, clear=False):
                with patch("sys.stdin", _FakeTTY()):
                    with patch("sys.stdout", _FakeTTY()):
                        result = self._fn()
        self.assertTrue(result)

    def test_false_for_ci_even_with_tty(self):
        """A genuine CI session is still skipped even if both streams look like TTYs."""
        import io

        class _FakeTTY(io.StringIO):
            def isatty(self) -> bool:
                return True

        runner = __import__("click.testing", fromlist=["CliRunner"]).CliRunner()
        with runner.isolated_filesystem():
            with patch.dict(os.environ, {"OPENSHARD_CONFIG": "", "CI": "true", "GITHUB_ACTIONS": "",
                                          "GITLAB_CI": "", "OPENSHARD_AGENT": "", "NO_COLOR": ""}, clear=False):
                with patch("sys.stdin", _FakeTTY()):
                    with patch("sys.stdout", _FakeTTY()):
                        result = self._fn()
        self.assertFalse(result)


class TestOnboardingChoiceWording(unittest.TestCase):
    """First-run onboarding wording polish (labels are human-facing)."""

    def test_user_type_first_labels(self):
        from openshard.onboarding.choices import USER_TYPE_CHOICES
        labels = [label for label, *_ in USER_TYPE_CHOICES]
        self.assertIn("I'm a Human", labels)
        self.assertIn("I'm an AI Agent", labels)
        # Values must stay stable for config/tests.
        self.assertEqual([v for _, v, *_ in USER_TYPE_CHOICES], ["human", "agent", "demo"])

    def test_the_first_choice_connects_an_agent_and_none_runs_tasks(self):
        from openshard.onboarding.choices import EXECUTOR_CHOICES
        self.assertEqual(EXECUTOR_CHOICES[0][0], "Connect an installed CLI agent")
        self.assertNotIn("native", [value for _, value, *_ in EXECUTOR_CHOICES])

    def test_legacy_executor_labels_present(self):
        from openshard.onboarding.choices import LEGACY_EXECUTOR_LABELS
        for legacy in ("claude_code", "codex", "opencode", "goose", "antigravity"):
            self.assertIn(legacy, LEGACY_EXECUTOR_LABELS)


if __name__ == "__main__":
    unittest.main()
