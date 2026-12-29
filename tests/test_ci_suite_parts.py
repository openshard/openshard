"""The merge gate's test run, split over machines: a gap between the parts must never read as a pass."""
import importlib
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/openshard-cloud-receipts.yml"
SHA = "a" * 40


@pytest.fixture
def parts(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts" / "ci"))
    monkeypatch.delitem(sys.modules, "select_tests", raising=False)
    monkeypatch.delitem(sys.modules, "suite_parts", raising=False)
    return importlib.import_module("suite_parts")


@pytest.fixture
def folder(parts, tmp_path):
    for index in (1, 2, 3):
        parallel_safe, service = parts.select_tests.full_suite_shard(index, 3, "linux")
        record = {"sha": SHA, "part": index, "parts": 3, "files": [*parallel_safe, *service], "exit_code": 0,
                  "started_at": f"2026-12-29T20:0{index}:00Z", "completed_at": "2026-12-29T20:09:00Z"}
        (tmp_path / f"part-{index}.json").write_text(json.dumps(record))
        (tmp_path / f"part-{index}.txt").write_text(f"output of {index}\n")
    return tmp_path


def _change(folder, index, **values):
    path = folder / f"part-{index}.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **values}))


def test_whole_passing_suite_reads_as_passed(parts, folder, capfd):
    assert parts.main(["check", str(folder), "--sha", SHA]) == 0
    assert capfd.readouterr().out == "2026-12-29T20:01:00Z\n"
    assert parts.main(["report", str(folder), "--sha", SHA]) == 0
    assert "output of 3" in capfd.readouterr().out


def test_one_failed_part_fails_the_suite(parts, folder):
    _change(folder, 2, exit_code=1)
    assert parts.main(["check", str(folder), "--sha", SHA]) == 0
    assert parts.main(["report", str(folder), "--sha", SHA]) == 1


@pytest.mark.parametrize("problem", ["no parts", "missing part", "missing last part", "other commit", "missing file", "no output", "broken record"])
@pytest.mark.parametrize("command", ["check", "report"])
def test_anything_less_than_the_whole_suite_is_refused(parts, folder, problem, command):
    if problem == "no parts":
        for path in folder.iterdir():
            path.unlink()
    elif problem == "missing part":
        (folder / "part-1.json").unlink()
    elif problem == "missing last part":
        (folder / "part-3.json").unlink()
    elif problem == "other commit":
        _change(folder, 1, sha="b" * 40)
    elif problem == "missing file":
        _change(folder, 1, files=json.loads((folder / "part-1.json").read_text())["files"][1:])
    elif problem == "no output":
        (folder / "part-1.txt").unlink()
    else:
        (folder / "part-1.json").write_text("{")
    assert parts.main([command, str(folder), "--sha", SHA]) != 0


def test_a_part_records_what_it_ran_and_how_it_ended(parts, tmp_path, monkeypatch):
    test_file = tmp_path / "test_sample.py"
    test_file.write_text("def test_one():\n    assert False\n")
    monkeypatch.setattr(parts.select_tests, "full_suite_shard", lambda *_: ([str(test_file)], []))
    assert parts.main(["run", str(tmp_path / "out"), "--sha", SHA, "--part", "1/1", "--", "-q"]) == 1
    record = json.loads((tmp_path / "out" / "part-1.json").read_text())
    assert (record["sha"], record["files"], record["exit_code"]) == (SHA, [str(test_file)], 1)
    assert "1 failed" in (tmp_path / "out" / "part-1.txt").read_text()


def test_the_workflow_asks_for_a_complete_set_and_falls_back_to_the_whole_suite():
    text = WORKFLOW.read_text(encoding="utf-8")
    jobs = yaml.safe_load(text)["jobs"]
    asked = jobs["test"]["strategy"]["matrix"]["part"]
    assert asked == [f"{i}/{len(asked)}" for i in range(1, len(asked) + 1)]
    assert "-- -n auto" in jobs["test"]["steps"][4]["run"]
    assert jobs["test"]["permissions"] == {"contents": "read"}
    assert jobs["capture"]["needs"] == "test" and "!cancelled()" in jobs["capture"]["if"]
    script = jobs["capture"]["steps"][-1]["run"]
    checked, fallback = script.index("suite_parts.py check"), script.index("python -m pytest -p pytest_evidence")
    assert checked < script.index("suite_parts.py report") < fallback
