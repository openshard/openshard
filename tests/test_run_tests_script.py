"""scripts/run_tests.py: what it picks for a change, how it runs it, and what it says it did not run."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_tests.py"
SERVICE = "tests/test_codex_capture.py"


@pytest.fixture
def rt(monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec = importlib.util.spec_from_file_location("run_tests_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=root, check=True,
                   capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    files = {
        "openshard/__init__.py": "",
        "openshard/a.py": "X = 1\n",
        "openshard/hub.py": "from openshard import a\n",
        ".github/workflows/deploy.yml": "on: push\n",
        "README.md": "hi\n",
        "tests/test_shard_hash.py": "from openshard import hub\n",  # in the invariant suite
        "tests/test_near.py": "from openshard import a\n",
        "tests/test_far.py": "from openshard import hub\n",
        "tests/test_deploy.py": "from openshard import hub\nNAME = 'deploy.yml'\n",
        SERVICE: "from openshard import a\n",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path


def test_quick_runs_direct_importers_and_the_invariants_but_not_distant_tests(rt, repo):
    parallel, serial, total = rt.choose("quick", ["openshard/a.py"], repo)
    assert parallel == ["tests/test_near.py", "tests/test_shard_hash.py"]
    assert serial == [SERVICE]  # never mixed into the parallel run
    assert total == 5


def test_quick_finds_the_tests_that_name_a_changed_workflow(rt, repo):
    parallel, _serial, _total = rt.choose("quick", [".github/workflows/deploy.yml"], repo)
    assert "tests/test_deploy.py" in parallel


def test_documentation_alone_runs_nothing_and_all_runs_everything(rt, repo):
    assert rt.choose("quick", ["README.md"], repo)[:2] == ([], [])
    parallel, serial, total = rt.choose("all", [], repo)
    assert len(parallel) + len(serial) == total == 5


def test_a_change_is_commits_edits_new_files_and_both_names_of_a_move(rt, repo):
    _git(repo, "checkout", "-q", "-b", "work")
    (repo / "openshard/a.py").write_text("X = 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "edit")
    _git(repo, "mv", "tests/test_far.py", "tests/test_moved.py")
    (repo / "tests/test_new.py").write_text("", encoding="utf-8")
    assert rt.changed_files(repo, "main") == [
        "openshard/a.py", "tests/test_far.py", "tests/test_moved.py", "tests/test_new.py"]


def _run(rt, monkeypatch, codes: list[int], *argv: str) -> tuple[int, list[list[str]]]:
    calls: list[list[str]] = []

    def fake(cmd, **_kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, codes[len(calls) - 1])

    monkeypatch.setattr(rt, "changed_files", lambda root, base: ["openshard/a.py"])
    monkeypatch.setattr(rt, "choose", lambda mode, changed, root: (["tests/test_near.py"], [SERVICE], 9))
    monkeypatch.setattr(rt.subprocess, "run", fake)
    return rt.main(list(argv)), calls


def test_service_files_run_without_workers_and_the_rest_is_reported_as_not_run(rt, monkeypatch, capsys):
    code, (parallel, serial) = _run(rt, monkeypatch, [0, 0], "--", "-k", "name")
    assert code == 0
    assert parallel[3:] == ["-q", "-n", "auto", "tests/test_near.py", "-k", "name"]
    assert serial[3:] == ["-q", SERVICE, "-k", "name"]
    assert "2 test files run, 7 not run" in capsys.readouterr().out


@pytest.mark.parametrize(("codes", "expected"), [([1, 0], 1), ([0, 1], 1), ([5, 0], 0), ([5, 5], 5), ([5, 2], 2)])
def test_a_failure_in_either_part_fails_and_no_tests_at_all_is_not_a_pass(rt, monkeypatch, capsys, codes, expected):
    assert _run(rt, monkeypatch, codes)[0] == expected
    assert ("NOT passed" in capsys.readouterr().out) is (expected != 0)


def test_an_unknown_base_stops_instead_of_running_nothing(rt, monkeypatch, capsys):
    assert rt.main(["--base", "no-such-ref"]) == 2
    assert "--base" in capsys.readouterr().err
