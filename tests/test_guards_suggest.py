"""``openshard guard suggest``: find a person's corrections of an agent's lines in git history."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

import openshard.util.git as git_util
from openshard.guards.suggest import _agent_of, _blamed, _blamed_ranges, find_corrections


def _git(repo: Path, *args: str, env: dict | None = None) -> str:
    import os

    full = {**os.environ, **(env or {})}
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=full).stdout.strip()


def _commit(repo: Path, rel: str, text: str, message: str, when: str) -> str:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text)
    _git(repo, "add", "-A")
    stamp = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    _git(repo, "commit", "-q", "-m", message, env=stamp)
    return _git(repo, "rev-parse", "HEAD")


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    _git(repo, "config", "commit.gpgsign", "false")
    return repo


AGENT = "Add proration\n\nOpenshard-Agent: Claude Code"


def test_a_person_fixing_agent_lines_is_a_correction(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, "billing.py", "def total(x):\n    return x\n", "start", "2026-11-01T10:00:00Z")
    bad = _commit(repo, "billing.py", "def total(x):\n    return round(x)\n", AGENT, "2026-11-02T10:00:00Z")
    good = _commit(repo, "billing.py", "def total(x):\n    return int(x)\n", "Round down, not to nearest",
                   "2026-11-03T10:00:00Z")
    [c] = find_corrections(repo)
    assert (c.bad, c.good, c.agent, c.evidence) == (bad, good, "Claude Code", "observed")
    assert c.files == ["billing.py"] and c.lines_changed == 1
    assert 0.9 < c.days_after < 1.1


def test_changing_a_persons_own_lines_is_not_a_correction(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, "a.py", "x = 1\n", "start", "2026-11-01T10:00:00Z")
    _commit(repo, "b.py", "y = 1\n", AGENT, "2026-11-02T10:00:00Z")
    _commit(repo, "a.py", "x = 2\n", "tweak", "2026-11-03T10:00:00Z")
    assert find_corrections(repo) == []


def test_an_agent_changing_agent_lines_is_not_a_correction(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, "a.py", "x = 1\n", "start", "2026-11-01T10:00:00Z")
    _commit(repo, "a.py", "x = 2\n", AGENT, "2026-11-02T10:00:00Z")
    _commit(repo, "a.py", "x = 3\n", "Agent again\n\nOpenshard-Agent: Codex", "2026-11-02T11:00:00Z")
    assert find_corrections(repo) == []


def test_old_agent_lines_outside_the_window_are_not_a_correction(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, "a.py", "x = 1\n", "start", "2026-10-01T10:00:00Z")
    _commit(repo, "a.py", "x = 2\n", AGENT, "2026-10-02T10:00:00Z")
    _commit(repo, "a.py", "x = 3\n", "much later", "2026-11-20T10:00:00Z")
    assert find_corrections(repo) == []
    assert len(find_corrections(repo, window_days=60)) == 1


def test_a_correction_in_a_file_with_spaces_in_its_name_is_found(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, "my docs/how to.md", "v = 1\n", "start", "2026-11-01T10:00:00Z")
    bad = _commit(repo, "my docs/how to.md", "v = 2\n", AGENT, "2026-11-02T10:00:00Z")
    _commit(repo, "my docs/how to.md", "v = 3\n", "fix", "2026-11-03T10:00:00Z")
    [c] = find_corrections(repo)
    assert (c.bad, c.files, c.lines_changed) == (bad, ["my docs/how to.md"], 1)


@pytest.mark.parametrize("name", ["café.py", "日本/修復.py", 'say "hi".py', "back\\slash.py", "tab\there.py", "bell\a.py"])
@pytest.mark.skipif(sys.platform == "win32", reason="Windows refuses some of these names")
def test_a_correction_in_a_file_whose_name_git_quotes_is_found(tmp_path, name):
    _check_name(tmp_path, name)


def test_a_correction_in_a_file_with_accents_in_its_name_is_found(tmp_path):
    _check_name(tmp_path, "docs/日本 café.md")


def _check_name(tmp_path: Path, name: str) -> None:
    repo = _repo(tmp_path)
    _commit(repo, name, "v = 1\n", "start", "2026-11-01T10:00:00Z")
    bad = _commit(repo, name, "v = 2\n", AGENT, "2026-11-02T10:00:00Z")
    _commit(repo, name, "v = 3\n", "fix", "2026-11-03T10:00:00Z")
    [c] = find_corrections(repo)
    assert (c.bad, c.files, c.lines_changed) == (bad, [name], 1)


def test_a_removed_line_that_looks_like_a_file_header_hides_nothing(tmp_path):
    """A removed ``-- note`` shows as ``--- note`` in the diff."""
    repo = _repo(tmp_path)
    _commit(repo, "q.sql", "one\n\ntwo\n\nthree\n", "start", "2026-11-01T10:00:00Z")
    _commit(repo, "q.sql", "-- note\n\n-- a/other.sql\n\nagent\n", AGENT, "2026-11-02T10:00:00Z")
    _commit(repo, "q.sql", "x\n\ny\n\nz\n", "fix", "2026-11-03T10:00:00Z")
    [c] = find_corrections(repo)
    assert (c.files, c.lines_changed) == (["q.sql"], 3)


def _record_git(monkeypatch, fail=lambda args: False) -> list[list[str]]:
    calls: list[list[str]] = []
    real = git_util.run_git

    def run(root, args, **kw):
        calls.append(args)
        return None if fail(args) else real(root, args, **kw)

    monkeypatch.setattr(git_util, "run_git", run)
    return calls


def _many_hunks(tmp_path: Path) -> Path:
    """A person changes 10 separate agent lines, and one of their own, in one commit."""
    repo = _repo(tmp_path)
    lines = [f"v{i} = 0" for i in range(40)]
    _commit(repo, "a.py", "\n".join(lines) + "\n", "start", "2026-11-01T10:00:00Z")
    lines[:30:3] = [f"v{i} = 1" for i in range(10)]
    _commit(repo, "a.py", "\n".join(lines) + "\n", AGENT, "2026-11-02T10:00:00Z")
    lines[:30:3] = [f"v{i} = 2" for i in range(10)]
    lines[35] = "v35 = 2"
    _commit(repo, "a.py", "\n".join(lines) + "\n", "fix", "2026-11-03T10:00:00Z")
    return repo


def test_one_blame_per_file_that_stops_before_the_oldest_agent_commit(tmp_path, monkeypatch):
    repo = _many_hunks(tmp_path)
    agent_stamp = _git(repo, "log", "-1", "--format=%ct", "HEAD~1")
    calls = _record_git(monkeypatch)
    [c] = find_corrections(repo)
    assert c.lines_changed == 10
    [blame] = [a for a in calls if a[0] == "blame"]
    assert blame.count("-L") == 11 and f"--max-age={agent_stamp}" in blame
    # Nothing older than the oldest agent commit can correct it.
    assert sum(a[0] == "diff" for a in calls) == 1


def test_a_failed_grouped_blame_falls_back_to_one_per_hunk(tmp_path, monkeypatch):
    repo = _many_hunks(tmp_path)
    expected = [c.to_dict() for c in find_corrections(repo)]
    calls = _record_git(monkeypatch, fail=lambda a: a[0] == "blame" and a.count("-L") > 1)
    assert [c.to_dict() for c in find_corrections(repo)] == expected
    assert sum(a[0] == "blame" for a in calls) == 12


def test_one_unreadable_hunk_does_not_hide_the_others(tmp_path, monkeypatch):
    repo = _many_hunks(tmp_path)
    _record_git(monkeypatch, fail=lambda a: a[0] == "blame" and "4,+1" in a)
    [c] = find_corrections(repo)
    assert c.lines_changed == 9


def test_grouped_blame_equals_the_sum_of_single_blames(tmp_path):
    repo = _many_hunks(tmp_path)
    for ranges in ([(1, 5), (6, 1), (20, 4)], [(1, 5), (3, 4)], [(9, 2), (1, 2)], [(1, 2), (900, 1)]):
        expected: dict[str, int] = {}
        for start, count in ranges:
            for owner, n in _blamed(repo, "HEAD", "a.py", start, count).items():
                expected[owner] = expected.get(owner, 0) + n
        assert _blamed_ranges(repo, "HEAD", "a.py", ranges, None) == expected


def test_agent_lines_carried_through_a_merge_and_a_rename_are_found(tmp_path):
    repo = _repo(tmp_path)
    body = "".join(f"line {i}\n" for i in range(20))
    _commit(repo, "a.py", body, "start", "2026-11-01T10:00:00Z")
    bad = _commit(repo, "a.py", body + "x = 1\n", AGENT, "2026-11-02T10:00:00Z")
    _git(repo, "checkout", "-q", "-b", "side", "HEAD~1")
    _commit(repo, "b.py", "y = 1\n", "side work", "2026-11-02T11:00:00Z")
    _git(repo, "checkout", "-q", "main")
    stamp = {"GIT_AUTHOR_DATE": "2026-11-02T12:00:00Z", "GIT_COMMITTER_DATE": "2026-11-02T12:00:00Z"}
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "side", env=stamp)
    _git(repo, "mv", "a.py", "c.py")
    _commit(repo, "c.py", body + "x = 1\n", "rename", "2026-11-03T10:00:00Z")
    _commit(repo, "c.py", body + "x = 2\n", "fix", "2026-11-04T10:00:00Z")
    found = find_corrections(repo)
    assert [(c.bad, c.subject, c.files) for c in found] == [(bad, "fix", ["c.py"]), (bad, "rename", ["a.py"])]


def test_agent_lines_carried_through_a_commit_with_an_old_clock_are_found(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, "a.py", "x = 0\ny = 0\n", "start", "2026-11-01T10:00:00Z")
    bad = _commit(repo, "a.py", "x = 1\ny = 0\n", AGENT, "2026-11-02T10:00:00Z")
    _git(repo, "checkout", "-q", "-b", "side")
    _commit(repo, "a.py", "x = 1\ny = 1\n", "wrong clock", "2020-01-01T00:00:00Z")
    _git(repo, "checkout", "-q", "main")
    stamp = {"GIT_AUTHOR_DATE": "2026-11-02T12:00:00Z", "GIT_COMMITTER_DATE": "2026-11-02T12:00:00Z"}
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "side", env=stamp)
    _commit(repo, "a.py", "x = 2\ny = 1\n", "fix", "2026-11-03T10:00:00Z")
    assert [c.bad for c in find_corrections(repo)] == [bad]


def test_an_agent_commit_at_the_root_is_still_corrected(tmp_path):
    repo = _repo(tmp_path)
    bad = _commit(repo, "a.py", "x = 1\n", AGENT, "2026-11-01T10:00:00Z")
    _commit(repo, "a.py", "x = 2\n", "fix", "2026-11-02T10:00:00Z")
    assert [c.bad for c in find_corrections(repo)] == [bad]


def test_agent_marks_are_read_from_trailers_only():
    assert _agent_of("Openshard-Agent: Cursor") == ("Cursor", "observed")
    assert _agent_of("Claude-Session: https://claude.ai/code/session_x") == ("Claude Code (cloud)", "declared")
    assert _agent_of("Co-Authored-By: Claude <noreply@anthropic.com>") == ("Claude", "declared")
    assert _agent_of("Co-Authored-By: Sam <sam@example.com>") == (None, None)
    assert _agent_of("") == (None, None)


def test_cli_lists_corrections(tmp_path, monkeypatch):
    from openshard.cli.main import cli

    repo = _repo(tmp_path)
    _commit(repo, "billing.py", "v = 1\n", "start", "2026-11-01T10:00:00Z")
    _commit(repo, "billing.py", "v = 2\n", AGENT, "2026-11-02T10:00:00Z")
    good = _commit(repo, "billing.py", "v = 3\n", "Fix the agent's value", "2026-11-03T10:00:00Z")
    monkeypatch.chdir(repo)
    out = CliRunner().invoke(cli, ["guard", "suggest", "--json"])
    assert out.exit_code == 0, out.output
    assert [c["good"] for c in json.loads(out.output)["corrections"]] == [good]
    text = CliRunner().invoke(cli, ["guard", "suggest"]).output
    assert "Fix the agent's value" in text and "guard qualify" in text
