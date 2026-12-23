"""Run the Cloud Receipts pytest plugin against tiny disposable suites."""
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(("body", "args", "expected"), [
    ("pass", [], 0),
    ("pytest.skip()", [], 1),
    ("pytest.skip()", ["-n", "2"], 1),
    ("pass", ["-n", "2"], 0),
    ("pass", ["--collect-only"], 1),
    ("assert False", [], 1),
])
def test_cloud_requires_a_passing_call(tmp_path, body, args, expected):
    (tmp_path / "test_sample.py").write_text(f"import pytest\ndef test_one():\n    {body}\n")
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1]), "PYTEST_ADDOPTS": ""}
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "openshard.ci.pytest_evidence", *args],
        cwd=tmp_path, capture_output=True, text=True, env=env, timeout=60,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    assert ("No test call passed" in result.stdout) == (expected == 1 and body != "assert False")


def test_the_workflow_loads_the_plugin_from_outside_the_checkout():
    """It checks older commits too, and those have no such file: the run then fails whatever the tests say."""
    text = (Path(__file__).resolve().parents[1] / ".github/workflows/openshard-cloud-receipts.yml").read_text(encoding="utf-8")
    copied, loop = text.index('cp openshard/ci/pytest_evidence.py "$evidence_plugin/"'), text.index('git checkout --force "$sha"')
    assert copied < loop < text.index('PYTHONPATH="$evidence_plugin')
