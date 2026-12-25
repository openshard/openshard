"""``pytest -q; echo "exit $?"``: the number the line prints is the check's own exit status."""

import pytest

from openshard.adapters.claude_hooks import extract_hook_payload, reduce_hook_payload
from openshard.verification import check_command as cc

PASS = "..\n2 passed in 0.01s\nexit 0\n"
FAIL = ".F\n1 failed, 1 passed in 0.01s\nexit 1\n"
HEREDOC = ("mkdir -p x && cd $_ && cat > test_owner_tick.py <<'E'\ndef test_a():\n    assert True\nE\n"
           'python3 -m pytest -q test_owner_tick.py; echo "exit $?"')
LOG = 'python3 -m pytest -n auto t.py > /tmp/t.log 2>&1; echo "exit $?"; tail -40 /tmp/t.log'


def outcomes(command, output, outcome="passed"):
    exits = cc.echoed_exits(command, output)
    items = cc.queued_check_commands(cc.check_command_items(command, lambda seg, kind: seg or kind, exits=exits))
    return [cc.item_outcome(item, outcome)[0] for item in items]


@pytest.mark.parametrize("command,output,expected", [
    ('pytest -q; echo "exit $?"', PASS, ["passed"]),
    ('pytest -q; echo "exit $?"', FAIL, ["failed"]),
    ('cd x && python3 -m pytest -q t.py; echo "exit $?"', PASS + "Shell cwd was reset to /home/user\n", ["passed"]),
    (HEREDOC, PASS, ["passed"]),
    (LOG, "exit 0\n2 passed in 0.01s\n", ["passed"]),
    (LOG, "exit 1\n1 failed in 0.01s\n", ["failed"]),
    ("ruff check .\necho EXIT=$?", "Found 2 errors.\nEXIT=1\n", ["failed"]),
    ('ruff check .; echo "ruff $?"; pytest -q; echo "tests $?"', "ruff 1\n2 passed in 1s\ntests 0\n", ["failed", "passed"]),
    ('ruff check .; echo "exit $?"; pytest -q; echo "exit $?"', "exit 0\n1 failed in 1s\nexit 1\n", ["passed", "failed"]),
    ("set -o pipefail; pytest -q | tail -3; echo $?", "2 passed in 1s\n0\n", ["passed"]),
])
def test_the_printed_status_is_the_checks(command, output, expected):
    assert outcomes(command, output) == expected


@pytest.mark.parametrize("command,output", [
    ('pytest -q; echo "exit $?"', "2 passed in 0.01s\n"),  # not printed
    (LOG, "exit 0\nexit 0\n2 passed in 0.01s\n"),  # the log prints one too
    ('pytest -q | tail -3; echo "exit $?"', PASS),  # tail's status
    ('pytest -q || true; echo "exit $?"', PASS),
    ('pytest -q & echo "exit $?"', PASS),
    ('pytest -q; ls; echo "exit $?"', PASS),  # ls's status
    ("pytest -q; echo 'exit $?'", "2 passed in 1s\nexit $?\n"),  # never expanded
    ('pytest -q; echo "exit $? $(date)"', PASS),
    ('pytest -q; echo "exit $?" > out.txt', PASS),
    ('set -e; pytest -q; echo "exit $?"', PASS),
    ('for t in a b; do pytest -q $t; echo "exit $?"; done', PASS),
    ('make gen && pytest -q; echo "exit $?"', FAIL),  # may be make's
    ('pytest -q; echo "exit $?"', "exit 999\n"),
])
def test_anything_less_stays_unknown(command, output):
    assert outcomes(command, output) == ["unknown"]


def test_an_interrupted_command_stays_unknown():
    assert outcomes('pytest -q; echo "exit $?"', PASS, outcome="unknown") == ["unknown"]


def test_a_forged_queue_value_is_dropped():
    for value in (True, "0", -1, 256):
        (item,) = cc.queued_check_commands([{"kind": "test", "name": "pytest", "echoed_exit": value}])
        assert "echoed_exit" not in item


def _reduced(tmp_path, response):
    data = {"hook_event_name": "PostToolUse", "session_id": "s-1", "cwd": str(tmp_path), "tool_name": "Bash",
            "tool_input": {"command": 'pytest -q; echo "exit $?"'}, "tool_response": response}
    return reduce_hook_payload(extract_hook_payload(data), tmp_path)


def test_claude_output_carries_the_status_and_nothing_else(tmp_path):
    reduced = _reduced(tmp_path, {"stdout": PASS, "stderr": "", "interrupted": False})
    assert reduced.check_commands[0]["echoed_exit"] == 0
    assert "2 passed" not in str(reduced.to_dict())


def test_shortened_output_is_not_read(tmp_path):
    for response in ({"stdout": PASS, "persistedOutputPath": "/x"}, {"stdout": "x\n" * 15_000 + PASS}):
        assert "echoed_exit" not in _reduced(tmp_path, response).check_commands[0]


@pytest.mark.parametrize("command,kind", [
    ("python scripts/run_tests.py", "test"), ("python3 runtests.py --all", "test"),
    ("python scripts/run_tests.py --list", "other"), ("python scripts/make_report.py", "other"),
])
def test_a_projects_own_test_script_is_a_test(command, kind):
    assert cc.classify_check_command(command).kind == kind


def test_a_line_with_many_printed_statuses_is_scanned_once(monkeypatch):
    """Each check once rescanned the line for every echo in it: 200 of each took seconds."""
    scans = []
    real = cc._block_depth
    monkeypatch.setattr(cc, "_block_depth", lambda *args: scans.append(1) or real(*args))
    checks = cc.classify_check_commands("; ".join(f'pytest -q t{i}.py; echo "exit $?"' for i in range(60)))
    assert [(c.status_echo.index, c.status_echo.total) for c in checks] == [(i, 60) for i in range(60)]
    assert len(scans) <= 180
