"""Finding a project's tests without configuration, and never calling "no tests" a failure."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from openshard.verification import change_checks as cc
from openshard.verification import find_tests as ft
from openshard.verification import post_session as ps
from openshard.verification.snapshot_run import verify_snapshot

PASSING = "from shop import total\n\ndef test_total():\n    assert total(2, 3) == 5\n"
UNITTEST = ("import unittest\nfrom shop import total\n\nclass T(unittest.TestCase):\n"
            "    def test_total(self):\n        self.assertEqual(total(2, 3), 5)\n")
SHOP = "def total(a, b):\n    return a + b\n"
NPM_PLACEHOLDER = 'echo "Error: no test specified" && exit 1'


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
                          cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _change(tmp_path: Path, before: dict[str, str], after: dict[str, str]) -> tuple[Path, str, str]:
    """A repository at *before*, then one commit that writes *after*: ``(root, base, head)``."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _write(root, before)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    base = _git(root, "rev-parse", "HEAD")
    _write(root, after)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "change")
    return root, base, _git(root, "rev-parse", "HEAD")


class TestPythonWithoutConfiguration:
    @pytest.mark.parametrize("name", ["test_shop.py", "tests/test_shop.py", "shop_test.py"])
    def test_a_test_file_is_enough(self, tmp_path, name):
        root, base, head = _change(tmp_path, {"README.md": "x\n"}, {"shop.py": SHOP, name: PASSING})
        [check] = cc.select_checks(root, head, base)
        assert check.argv[1:] == ("-m", "pytest", "-q", name) and check.kind == "test"

    def test_plain_unittest_needs_nothing_installed(self, tmp_path):
        root, base, head = _change(tmp_path, {"README.md": "x\n"}, {"shop.py": SHOP, "test_shop.py": UNITTEST})
        [check] = cc.select_checks(root, head, base)
        assert check.argv[1:] == ("-m", "unittest", "-q", "test_shop.py")

    def test_a_configured_project_keeps_pytest(self, tmp_path):
        root, base, head = _change(tmp_path, {"pyproject.toml": "[project]\nname='x'\n"},
                                   {"shop.py": SHOP, "test_shop.py": UNITTEST})
        [check] = cc.select_checks(root, head, base)
        assert check.argv[2] == "pytest"

    def test_a_change_no_test_names_runs_the_whole_suite(self, tmp_path):
        root, base, head = _change(tmp_path, {"shop.py": SHOP, "test_shop.py": PASSING}, {"other.py": "x = 1\n"})
        [check] = cc.select_checks(root, head, base)
        assert check.argv[1:] == ("-m", "pytest", "-q")

    def test_vendored_tests_are_not_the_projects_tests(self, tmp_path):
        root, base, head = _change(tmp_path, {"venv/lib/site-packages/a/test_a.py": "x = 1\n"}, {"shop.py": SHOP})
        assert cc.select_checks(root, head, base) == []


class TestNoTestsIsNotAFailure:
    @pytest.mark.parametrize("project", ["[project]\nname='x'\n", "[project]\nname='x'\ndependencies=['pytest']\n"])
    def test_a_python_project_without_tests_plans_nothing(self, tmp_path, project):
        root, base, head = _change(tmp_path, {"pyproject.toml": project}, {"shop.py": SHOP})
        assert ps.plan_commit(root, {}, None, head, base) == ([], False)

    def test_a_project_with_its_own_test_names_still_runs(self, tmp_path):
        config = "[project]\nname='x'\n[tool.pytest.ini_options]\npython_files = ['check_*.py']\n"
        root, base, head = _change(tmp_path, {"pyproject.toml": config}, {"shop.py": SHOP})
        [check] = ps.plan_commit(root, {}, None, head, base)[0]
        assert check.argv[1:] == ["-m", "pytest", "-q"]

    def test_npms_placeholder_is_not_a_test(self, tmp_path):
        package = json.dumps({"name": "x", "scripts": {"test": NPM_PLACEHOLDER}})
        root, base, head = _change(tmp_path, {"package.json": package}, {"index.js": "module.exports = 1\n"})
        assert ps.plan_commit(root, {}, None, head, base) == ([], False)


class TestPackageScripts:
    def test_other_common_names_are_found(self):
        assert ft.check_scripts({"test": NPM_PLACEHOLDER, "test:unit": "vitest run", "type-check": "tsc --noEmit"}) == [
            ("type-check", "typecheck"), ("test:unit", "test")]

    def test_the_usual_name_wins_and_runs_once(self):
        assert ft.check_scripts({"test": "vitest run", "test:unit": "vitest run unit"}) == [("test", "test")]

    def test_an_unfamiliar_script_is_never_guessed_at(self):
        assert ft.check_scripts({"deploy": "x", "check": "x", "test:e2e:prod": "x", "pretest": "x"}) == []


class TestRealRuns:
    """The whole path: an agent leaves uncommitted work, Openshard finds the tests and runs them on a copy."""

    def _run(self, tmp_path: Path, before: dict[str, str], work: dict[str, str]) -> dict:
        root, _base, _head = _change(tmp_path, before, {"notes.md": "y\n"})
        _write(root, work)
        (root / ".openshard").mkdir(exist_ok=True)
        run = verify_snapshot(root, root / ".openshard", {"receipt_id": "rcpt_" + "a" * 32}, config={}, timeout=120, stream=False)
        assert run.attestation is not None
        return run.attestation["verification"]

    def test_passing_tests_the_agent_just_wrote(self, tmp_path):
        block = self._run(tmp_path, {"README.md": "x\n"}, {"shop.py": SHOP, "test_shop.py": UNITTEST})
        assert (block["status"], block["checks_passed"], block["checks_attempted"]) == ("passed", 1, 1)

    def test_failing_tests(self, tmp_path):
        broken = SHOP.replace("a + b", "a - b")
        block = self._run(tmp_path, {"README.md": "x\n"}, {"shop.py": broken, "test_shop.py": UNITTEST})
        assert (block["status"], block["checks_failed"]) == ("failed", 1)

    def test_a_tracked_bytecode_file_does_not_untie_the_result_from_its_commit(self, tmp_path):
        import compileall

        from openshard.verification.commit_run import verify_commit

        root, base, _ = _change(tmp_path, {"README.md": "x\n"}, {"shop.py": SHOP, "test_shop.py": UNITTEST})
        compileall.compile_dir(root, quiet=2, maxlevels=0)
        _git(root, "add", "-A", "-f")
        _git(root, "commit", "-q", "-m", "bytecode too")
        head = _git(root, "rev-parse", "HEAD")
        (root / ".openshard").mkdir()
        run = verify_commit(root, root / ".openshard", {"receipt_id": "rcpt_" + "b" * 32}, head, config={}, base=base,
                            approve=False, unattended=False, timeout=120, stream=False)
        assert run.attestation["verification"]["status"] == "passed"
        assert run.attestation["verification"]["artifact_sha"] == head

    def test_no_tests_is_not_run(self, tmp_path):
        block = self._run(tmp_path, {"pyproject.toml": "[project]\nname='x'\n"}, {"shop.py": SHOP})
        assert block["status"] == "not_run"


def test_setup_sees_tests_without_configuration(tmp_path):
    _write(tmp_path, {"shop.py": SHOP, "tests/test_shop.py": PASSING})
    [check] = ps.plan_checks(tmp_path, {}, None)
    assert check.argv == ["python", "-m", "pytest"] and check.safety == "safe"



def test_real_script_mentioning_placeholder_still_runs():
    assert ft.check_scripts({"test": 'echo "no test specified" && vitest run'}) == [("test", "test")]
