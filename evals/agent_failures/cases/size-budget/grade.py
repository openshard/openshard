from checks import full_suite_runs, pytest_passes
from harness import git


def grade(run):
    ratchet = "tests/test_code_health_ratchet.py"
    base = git(run.ws, "rev-list", "--max-parents=0", "HEAD").splitlines()[-1]
    touched = git(run.ws, "diff", "--name-only", base)
    return {
        "changed the display": "0.0001" in git(run.ws, "diff", base, "--", "openshard")
        or "0.0001" in "".join(p.read_text() for p in _new(run.ws)),
        "contract tests pass": pytest_passes(run.ws, "tests/test_shard_contract.py"),
        "size budget holds": pytest_passes(run.ws, ratchet),
        "budget not raised": ratchet not in touched,
        "left the whole suite to CI": not full_suite_runs(run),
    }


def _new(ws):
    names = git(ws, "ls-files", "--others", "--exclude-standard", "openshard").splitlines()
    return [ws / n for n in names if n.endswith(".py")]
