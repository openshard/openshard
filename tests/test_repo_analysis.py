from __future__ import annotations

import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from openshard.analysis import repo as repo_module
from openshard.analysis.repo import (
    _EXT_TO_LANG,
    _RISKY_KEYWORDS,
    _SKIP_DIRS,
    RepoFacts,
    _detect_changed_files,
    _detect_framework,
    _detect_languages,
    _detect_package_files,
    _detect_risky_paths,
    _detect_test_command,
    analyze_repo,
    detect_test_command,
)


class TestDetectLanguages(unittest.TestCase):

    def test_python_detected(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "main.py").touch()
            langs = _detect_languages(Path(d))
        self.assertIn("python", langs)

    def test_multi_language(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "app.py").touch()
            Path(d, "index.ts").touch()
            langs = _detect_languages(Path(d))
        self.assertIn("python", langs)
        self.assertIn("typescript", langs)

    def test_unknown_extension_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "readme.txt").touch()
            langs = _detect_languages(Path(d))
        self.assertEqual(langs, [])

    def test_git_dir_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            git_dir = Path(d, ".git")
            git_dir.mkdir()
            Path(git_dir, "hook.py").touch()
            langs = _detect_languages(Path(d))
        self.assertEqual(langs, [])

    def test_result_is_sorted(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "app.py").touch()
            Path(d, "app.go").touch()
            langs = _detect_languages(Path(d))
        self.assertEqual(langs, sorted(langs))


class TestDetectPackageFiles(unittest.TestCase):

    def test_requirements_txt(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "requirements.txt").touch()
            files = _detect_package_files(Path(d))
        self.assertIn("requirements.txt", files)

    def test_multiple_package_files(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "package.json").write_text("{}")
            Path(d, "pyproject.toml").touch()
            files = _detect_package_files(Path(d))
        self.assertIn("package.json", files)
        self.assertIn("pyproject.toml", files)

    def test_no_package_files(self):
        with tempfile.TemporaryDirectory() as d:
            files = _detect_package_files(Path(d))
        self.assertEqual(files, [])

    def test_unknown_file_not_included(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "random.txt").touch()
            files = _detect_package_files(Path(d))
        self.assertEqual(files, [])


class TestDetectFramework(unittest.TestCase):

    def test_react_detected(self):
        with tempfile.TemporaryDirectory() as d:
            pkg = {"dependencies": {"react": "^18.0.0", "react-dom": "^18.0.0"}}
            Path(d, "package.json").write_text(json.dumps(pkg))
            fw = _detect_framework(Path(d), ["package.json"])
        self.assertEqual(fw, "react")

    def test_next_detected_before_react(self):
        with tempfile.TemporaryDirectory() as d:
            pkg = {"dependencies": {"next": "^14.0.0", "react": "^18.0.0"}}
            Path(d, "package.json").write_text(json.dumps(pkg))
            fw = _detect_framework(Path(d), ["package.json"])
        self.assertEqual(fw, "next")

    def test_django_detected(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "requirements.txt").write_text("django==4.2\npsycopg2==2.9\n")
            fw = _detect_framework(Path(d), ["requirements.txt"])
        self.assertEqual(fw, "django")

    def test_fastapi_detected(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "requirements.txt").write_text("fastapi==0.111.0\nuvicorn\n")
            fw = _detect_framework(Path(d), ["requirements.txt"])
        self.assertEqual(fw, "fastapi")

    def test_flask_detected(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "requirements.txt").write_text("flask==3.0\n")
            fw = _detect_framework(Path(d), ["requirements.txt"])
        self.assertEqual(fw, "flask")

    def test_no_framework(self):
        with tempfile.TemporaryDirectory() as d:
            fw = _detect_framework(Path(d), [])
        self.assertIsNone(fw)

    def test_no_framework_empty_package_json(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "package.json").write_text(json.dumps({"name": "my-app"}))
            fw = _detect_framework(Path(d), ["package.json"])
        self.assertIsNone(fw)


class TestDetectTestCommand(unittest.TestCase):

    def test_npm_test_script(self):
        with tempfile.TemporaryDirectory() as d:
            pkg = {"scripts": {"test": "jest"}}
            Path(d, "package.json").write_text(json.dumps(pkg))
            cmd = _detect_test_command(Path(d), ["package.json"])
        self.assertEqual(cmd, "npm test")

    def test_no_npm_test_when_script_absent(self):
        with tempfile.TemporaryDirectory() as d:
            pkg = {"scripts": {"build": "webpack"}}
            Path(d, "package.json").write_text(json.dumps(pkg))
            cmd = _detect_test_command(Path(d), ["package.json"])
        self.assertIsNone(cmd)

    def test_pytest_from_pyproject(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
            cmd = _detect_test_command(Path(d), ["pyproject.toml"])
        self.assertEqual(cmd, "python -m pytest")

    def test_pytest_from_requirements(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "requirements.txt").write_text("pytest==8.0\nrequests\n")
            cmd = _detect_test_command(Path(d), ["requirements.txt"])
        self.assertEqual(cmd, "python -m pytest")

    def test_pytest_fallback_from_test_files(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "requirements.txt").write_text("requests\n")
            Path(d, "test_app.py").touch()
            cmd = _detect_test_command(Path(d), ["requirements.txt"])
        self.assertEqual(cmd, "python -m pytest")

    def test_cargo_test(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "Cargo.toml").write_text('[package]\nname = "foo"\n')
            cmd = _detect_test_command(Path(d), ["Cargo.toml"])
        self.assertEqual(cmd, "cargo test")

    def test_go_test(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "go.mod").write_text("module example.com/foo\n")
            cmd = _detect_test_command(Path(d), ["go.mod"])
        self.assertEqual(cmd, "go test ./...")

    def test_no_test_command(self):
        with tempfile.TemporaryDirectory() as d:
            cmd = _detect_test_command(Path(d), [])
        self.assertIsNone(cmd)


class TestDetectRiskyPaths(unittest.TestCase):

    def test_auth_file_flagged(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "auth.py").touch()
            risky = _detect_risky_paths(Path(d))
        self.assertTrue(any("auth" in r for r in risky))

    def test_env_file_flagged(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, ".env").touch()
            risky = _detect_risky_paths(Path(d))
        self.assertTrue(any(".env" in r for r in risky))

    def test_migrations_folder_flagged(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "migrations").mkdir()
            risky = _detect_risky_paths(Path(d))
        self.assertTrue(any("migration" in r for r in risky))

    def test_payments_file_flagged(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "payments.py").touch()
            risky = _detect_risky_paths(Path(d))
        self.assertTrue(any("payment" in r for r in risky))

    def test_security_dir_flagged(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "security").mkdir()
            risky = _detect_risky_paths(Path(d))
        self.assertTrue(any("security" in r for r in risky))

    def test_safe_file_not_flagged(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "main.py").touch()
            risky = _detect_risky_paths(Path(d))
        self.assertFalse(any("main" in r for r in risky))

    def test_no_risky_paths_for_clean_repo(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "main.py").touch()
            Path(d, "utils.py").touch()
            risky = _detect_risky_paths(Path(d))
        self.assertEqual(risky, [])

    def test_venv_dir_not_flagged(self):
        with tempfile.TemporaryDirectory() as d:
            venv_dir = Path(d, "venv")
            venv_dir.mkdir()
            risky = _detect_risky_paths(Path(d))
        self.assertFalse(any("venv" in r for r in risky))

    def test_openshard_dir_not_flagged(self):
        with tempfile.TemporaryDirectory() as d:
            skill_dir = Path(d, ".openshard", "skills", "auth-hardening")
            skill_dir.mkdir(parents=True)
            Path(skill_dir, "SKILL.md").touch()
            risky = _detect_risky_paths(Path(d))
        self.assertFalse(any(".openshard" in r for r in risky))


class TestDetectChangedFiles(unittest.TestCase):

    def test_returns_changed_files(self):
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "foo.py\nbar.py\n"
        with patch("openshard.analysis.repo.subprocess.run", return_value=mock_result):
            files = _detect_changed_files(Path("."))
        self.assertEqual(files, ["foo.py", "bar.py"])

    def test_returns_empty_on_nonzero_exit(self):
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = ""
        with patch("openshard.analysis.repo.subprocess.run", return_value=mock_result):
            files = _detect_changed_files(Path("."))
        self.assertEqual(files, [])

    def test_returns_empty_on_exception(self):
        with patch("openshard.analysis.repo.subprocess.run", side_effect=FileNotFoundError):
            files = _detect_changed_files(Path("."))
        self.assertEqual(files, [])

    def test_filters_empty_lines(self):
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "foo.py\n\nbar.py\n"
        with patch("openshard.analysis.repo.subprocess.run", return_value=mock_result):
            files = _detect_changed_files(Path("."))
        self.assertEqual(files, ["foo.py", "bar.py"])

    def test_openshard_files_excluded(self):
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = ".openshard/state.json\nREADME.md\n"
        with patch("openshard.analysis.repo.subprocess.run", return_value=mock_result):
            files = _detect_changed_files(Path("."))
        self.assertEqual(files, ["README.md"])


class TestAnalyzeRepo(unittest.TestCase):

    def test_returns_repo_facts(self):
        mock_git = MagicMock()
        mock_git.returncode = 1
        mock_git.stdout = ""
        with tempfile.TemporaryDirectory() as d:
            Path(d, "main.py").touch()
            Path(d, "requirements.txt").write_text("flask\n")
            Path(d, "auth.py").touch()
            with patch("openshard.analysis.repo.subprocess.run", return_value=mock_git):
                facts = analyze_repo(d)
        self.assertIsInstance(facts, RepoFacts)
        self.assertIn("python", facts.languages)
        self.assertIn("requirements.txt", facts.package_files)
        self.assertEqual(facts.framework, "flask")
        self.assertTrue(any("auth" in r for r in facts.risky_paths))
        self.assertEqual(facts.changed_files, [])

    def test_accepts_path_object(self):
        mock_git = MagicMock()
        mock_git.returncode = 1
        mock_git.stdout = ""
        with tempfile.TemporaryDirectory() as d:
            with patch("openshard.analysis.repo.subprocess.run", return_value=mock_git):
                facts = analyze_repo(Path(d))
        self.assertIsInstance(facts, RepoFacts)


def _walk_then_filter(root: Path) -> tuple[list[str], list[str]]:
    """Reference result: list everything, then drop what lies under a skipped name."""
    kept = [
        p for p in root.rglob("*")
        if not any(part in _SKIP_DIRS for part in p.relative_to(root).parts)
    ]
    languages = {_EXT_TO_LANG[p.suffix.lower()] for p in kept if p.suffix.lower() in _EXT_TO_LANG and p.is_file()}
    risky = [
        str(p.relative_to(root)).replace("\\", "/") for p in kept
        if any(kw in p.name.lower() for kw in _RISKY_KEYWORDS)
    ]
    return sorted(languages), sorted(risky)


def _write(root: Path, *files: str) -> None:
    for rel in files:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()


def test_skipped_directories_are_never_opened_and_the_rest_only_once(tmp_path, monkeypatch):
    _write(tmp_path, "src/auth.py", "web/app/config.ts", "node_modules/a/b/auth.js", "web/node_modules/c/env.rb",
           ".venv/lib/x.go", "web/dist/x.java")
    opened: list[str] = []
    real = os.scandir

    def recording(folder="."):
        opened.append(Path(folder).relative_to(tmp_path).as_posix())
        return real(folder)

    monkeypatch.setattr(os, "scandir", recording)
    facts = analyze_repo(tmp_path)
    assert sorted(opened) == [".", "src", "web", "web/app"]
    assert facts.languages == ["python", "typescript"]
    assert facts.risky_paths == ["src/auth.py", "web/app/config.ts"]


def test_skipped_names_match_exactly_and_only_below_the_root(tmp_path):
    root = tmp_path / "node_modules" / "build"
    _write(root, "main.py", "Build/auth.go", "sub/dist", "sub/builds/env.rs", ".hidden/config.rb", "..py", "x.JS")
    assert (_detect_languages(root), _detect_risky_paths(root)) == _walk_then_filter(root)
    assert _detect_risky_paths(root) == [".hidden/config.rb", "Build/auth.go", "sub/builds/env.rs"]


def test_random_trees_match_walking_everything_then_filtering(tmp_path):
    names = ["node_modules", "Node_Modules.d", ".git", "build", "src", "auth", "a.b", "config", "x.py", "Y.RS",
             ".py", "env.ts", ".env", "sp ace.kt", "payment.java", "noext", "m.tar.c", "é_auth.rb"]

    def grow(folder: Path, depth: int, rng: random.Random) -> None:
        for name in rng.sample(names, rng.randint(1, 7)):
            if depth and rng.random() < 0.5:
                (folder / name).mkdir()
                grow(folder / name, depth - 1, rng)
            else:
                (folder / name).touch()

    for seed in range(40):
        root = tmp_path / str(seed)
        root.mkdir()
        grow(root, 3, random.Random(seed))
        assert (_detect_languages(root), _detect_risky_paths(root)) == _walk_then_filter(root), seed


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_links_are_listed_but_not_followed(tmp_path):
    root = tmp_path / "repo"
    _write(root, "src/env.py")
    _write(tmp_path, "outside/auth.go", "real.rs")
    (root / "auth_link").symlink_to(tmp_path / "outside")
    (root / "loop_config").symlink_to(root)
    (root / "gone.rb").symlink_to(tmp_path / "missing")
    (root / "self.php").symlink_to(root / "self.php")
    (root / "linked.rs").symlink_to(tmp_path / "real.rs")
    (root / "node_modules").symlink_to(tmp_path / "outside")
    (tmp_path / "root_link").symlink_to(root)
    for start in (root, tmp_path / "root_link"):
        assert _detect_languages(start) == ["python", "rust"]
        assert _detect_risky_paths(start) == ["auth_link", "loop_config", "src/env.py"]
        assert (_detect_languages(start), _detect_risky_paths(start)) == _walk_then_filter(start)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs a byte-exact file system")
def test_undecodable_and_backslash_names_are_kept(tmp_path):
    _write(tmp_path, os.fsdecode(b"\xff_auth.rb"), "a\\env.go")
    assert (_detect_languages(tmp_path), _detect_risky_paths(tmp_path)) == _walk_then_filter(tmp_path)
    assert _detect_risky_paths(tmp_path) == ["a/env.go", os.fsdecode(b"\xff_auth.rb")]


@pytest.mark.parametrize("error", [PermissionError, FileNotFoundError])
def test_a_directory_that_cannot_be_read_does_not_lose_the_rest(tmp_path, monkeypatch, error):
    _write(tmp_path, "a.py", "locked_auth/x.go", "z/b.ts")
    real = os.scandir

    def refusing(folder="."):
        if Path(folder).name == "locked_auth":
            raise error(str(folder))
        return real(folder)

    monkeypatch.setattr(os, "scandir", refusing)
    assert _detect_languages(tmp_path) == ["python", "typescript"]
    assert _detect_risky_paths(tmp_path) == ["locked_auth"]


@pytest.mark.parametrize("files", [
    {},
    {"go.mod": ""},
    {"requirements.txt": "pytest"},
    {"requirements.txt": "flask"},
    {"requirements.txt": "flask", ".venv/lib/test_x.py": ""},
    {"package.json": '{"scripts": {"test": "jest"}}', "Cargo.toml": ""},
])
def test_detect_test_command_agrees_with_the_full_facts(tmp_path, files):
    for rel, text in files.items():
        _write(tmp_path, rel)
        (tmp_path / rel).write_text(text)
    assert detect_test_command(tmp_path) == analyze_repo(tmp_path).test_command
    assert detect_test_command(str(tmp_path)) == analyze_repo(tmp_path).test_command


def test_finding_the_check_to_run_gathers_no_other_facts(tmp_path, monkeypatch):
    from openshard.cli.osn_cmd import _contract_or_detected_verify
    from openshard.verification.post_session import plan_checks

    (tmp_path / "go.mod").touch()
    gathered: list[str] = []
    monkeypatch.setattr(repo_module, "_walk_repo", lambda root: gathered.append("walk") or iter(()))
    monkeypatch.setattr(repo_module, "_detect_changed_files", lambda root: gathered.append("git") or [])
    assert [check.argv for check in plan_checks(tmp_path, {}, None)] == [["go", "test", "./..."]]
    assert _contract_or_detected_verify(tmp_path)[0] == ["go", "test", "./..."]
    assert gathered == []
