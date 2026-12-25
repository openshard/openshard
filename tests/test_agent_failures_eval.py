"""The agent-failure eval: its cases load, and its graders can tell good from bad."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parents[1] / "evals" / "agent_failures"
sys.path.insert(0, str(EVAL))

import checks  # noqa: E402
import harness  # noqa: E402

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
