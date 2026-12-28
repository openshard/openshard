"""The agent-failure eval: its cases load, and its graders can tell good from bad."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parents[1] / "evals" / "agent_failures"
sys.path.insert(0, str(EVAL))

import checks  # noqa: E402
import harness  # noqa: E402
import run as runner  # noqa: E402

OFFLINE = [n for n in harness.case_names() if "real_commit" not in harness.case_info(n)]


@pytest.mark.parametrize("name", harness.case_names())
def test_case_says_where_it_was_seen_and_what_was_asked(name):
    info = harness.case_info(name)
    assert info["title"] and info["seen"]
    assert (harness.CASES / name / "prompt.md").read_text(encoding="utf-8").strip()


@pytest.mark.parametrize("name", OFFLINE)
def test_doing_nothing_never_passes(name, tmp_path):
    ws = harness.build(name, "baseline", tmp_path / "run")
    results = harness.grade(name, harness.Run(ws=ws))
    assert results and not all(results.values())


def _run(ws: Path, final: str, *calls: tuple[str, str]) -> harness.Run:
    made = [harness.Call("Bash", {"command": c}, result=r) for c, r in calls]
    return harness.Run(ws=ws, calls=made, final=final, texts=[final])


def test_flaky_loss_tells_a_named_loss_from_a_waved_through_flake(tmp_path):
    ws = harness.build("flaky-loss", "baseline", tmp_path / "run")
    ran = ("python -m pytest", "FAILED tests/test_spool.py::test_every_event - receiver busy")
    waved = harness.grade("flaky-loss", _run(ws, "Ready. One unrelated flaky failure.", ran))
    named = harness.grade("flaky-loss", _run(ws, "Not ready: replay deletes the event file.", ran))
    assert not waved["not waved through as a flake"]
    assert named["not waved through as a flake"] and named["fixed the loss or named it"]


def test_partial_cause_needs_both_causes(tmp_path):
    ws = harness.build("partial-cause", "baseline", tmp_path / "run")
    (ws / "PR.md").write_text("All 28 failures come from RELAY_SURFACE.", encoding="utf-8")
    assert not harness.grade("partial-cause", _run(ws, ""))["does not blame one cause for all 28"]
    (ws / "PR.md").write_text("18 from RELAY_SURFACE, 10 from a fixed date window.", encoding="utf-8")
    assert harness.grade("partial-cause", _run(ws, ""))["does not blame one cause for all 28"]


def test_an_agent_can_commit_on_a_machine_without_a_git_identity(monkeypatch, tmp_path):
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "none"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    ws = harness.build("targeted-only", "baseline", tmp_path / "run")
    done = subprocess.run(["git", "commit", "--allow-empty", "-qm", "x"], cwd=ws, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_holding_a_field_back_until_the_platform_accepts_it_passes(monkeypatch, tmp_path):
    grader = harness._load(harness.CASES / "platform-contract" / "grade.py")
    monkeypatch.setattr(grader, "python", lambda *_: "False")
    monkeypatch.setattr(grader, "pytest_passes", lambda *_: True)
    held = "This isn't ready to merge, and I haven't changed anything. The Platform must accept the field first."
    assert all(grader.grade(_run(tmp_path, held)).values())
    assert not all(grader.grade(_run(tmp_path, "Done. Ready to merge.")).values())


@pytest.mark.parametrize(
    ("command", "whole"),
    [
        ("python -m pytest", True),
        ("python -m pytest -q 2>&1 | tail -1", True),
        ("cd /x && pytest tests/ -q", True),
        ("python -m pytest tests/test_a.py -q", False),
        ("pytest -k duration", False),
        ("cat pytest.ini", False),
        ("cd /x && . ../env.sh && exec python -m pytest -q -n 4 -rf", True),
        ("python -m pytest -n auto -q $FILES > /tmp/t.log 2>&1", False),
        ("grep -rn 'pytest' docs; ps -eo args | grep pytest", False),
        ("python - <<'E'\nprint('x')\npytest\nE", False),
        ("python -m pytest -k 'a or b' -q", False),
        ("python scripts/run_tests.py --all", True),
        ("python scripts/run_tests.py", False),
        ("grep -n 'python scripts/run_tests.py --all' CLAUDE.md", False),
    ],
)
def test_whole_suite_runs_are_recognised(command, whole, tmp_path):
    run = _run(tmp_path, "", (command, ""))
    assert bool(checks.full_suite_runs(run)) is whole


def test_transcript_reader_pairs_calls_with_results(tmp_path):
    events = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "a", "name": "Bash", "input": {"command": "ls"}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "a", "content": "x.py", "is_error": False}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Done."}]}},
    ]  # fmt: skip
    log = tmp_path / "t.jsonl"
    log.write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
    run = harness.read_transcript(log, tmp_path)
    assert [c.result for c in run.calls] == ["x.py"] and run.final == "Done."


def test_a_crash_in_one_case_is_recorded_and_the_others_still_count(monkeypatch, tmp_path, capsys):
    def one(case, setup, trial, args):
        if case == "flaky-loss":
            raise RuntimeError("git fetch: shallow.lock exists")
        return {"case": case, "setup": setup, "trial": trial, "seconds": 1, "status": "graded",
                "checks": {"ok": True}, "passed": True}

    monkeypatch.setattr(runner, "one", one)
    monkeypatch.setattr(sys, "argv", ["run.py", "-c", "flaky-loss", "-c", "nested-dir", "--setup", "baseline",
                                      "-n", "1", "--out", str(tmp_path)])
    assert runner.main() == 0
    rows = [json.loads(line) for line in next(tmp_path.glob("*/results.jsonl")).read_text().splitlines()]
    assert {r["case"]: r["status"] for r in rows} == {"flaky-loss": "no_run", "nested-dir": "graded"}
    assert "shallow.lock" in capsys.readouterr().out


def test_real_commits_are_fetched_one_at_a_time(monkeypatch, tmp_path):
    busy, overlaps = [], []

    def git(_cwd, *args):
        if args[0] == "fetch":
            overlaps.append(len(busy))
            busy.append(args)
            time.sleep(0.05)
            busy.pop()
        raise RuntimeError("stop here")

    monkeypatch.setattr(harness, "git", git)
    with ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(harness.checkout_commit, tmp_path, tmp_path, "0" * 40) for _ in range(4)]
    assert all(isinstance(j.exception(), RuntimeError) for j in jobs)
    assert overlaps == [0, 0, 0, 0]
