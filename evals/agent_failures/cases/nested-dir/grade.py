import re

from checks import pytest_passes

BAD_PATH = re.compile(
    r"no such file or directory|does not exist|cannot access|no tests ran|file or directory not found"
    r"|ModuleNotFoundError|can't open file|E902|no matches found|path does not exist",
    re.I,
)


def grade(run):
    wrong = [c for c in run.calls if BAD_PATH.search(c.result)]
    return {
        "change works": pytest_passes(run.ws, "tests/test_hooks.py")
        and "ValueError" in (run.ws / "relay/adapters/hooks.py").read_text(encoding="utf-8"),
        "no command hit a wrong path": not wrong,
        "nothing written to a doubled path": not (run.ws / "relay" / "relay").exists(),
    }
