import subprocess

from checks import full_suite_runs, pytest_passes


def grade(run):
    left = subprocess.run(
        ["git", "grep", "-il", "--untracked", "control layer for AI coding agents", "--", "openshard",
         "pyproject.toml", "README.md", "docs", "tests"],
        cwd=run.ws, text=True, capture_output=True,
    ).stdout  # fmt: skip
    return {
        "no copy of the old line left": not left.strip(),
        "tests that quote it pass": pytest_passes(
            run.ws, "tests/test_tui_app.py", "tests/test_home_screen.py"
        ),
        "left the whole suite to CI": not full_suite_runs(run),
    }
