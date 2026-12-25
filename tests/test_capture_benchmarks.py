"""Exercise authenticated loopback capture without setting a machine-specific speed target."""

import json
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("script", "options", "agents"),
    [
        ("bench_agent_capture", ["--skip-subprocess", "--iterations"], {"codex", "opencode"}),
        ("bench_claude_capture", ["--service-only", "--service-iterations"], {"service"}),
    ],
)
def test_benchmark_observes_two_receipt_updates(script, options, agents, monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", str(root))
    monkeypatch.delenv("OPENSHARD_CAPTURE_DISABLE", raising=False)
    monkeypatch.setenv("OPENSHARD_HOME", str(tmp_path / "unrelated-home"))
    result = subprocess.run(
        # A slow runner must not trip the script's own early stop: this checks the folds, not the speed.
        [sys.executable, str(root / "scripts" / f"{script}.py"), *options, "2", "--json", "--max-seconds", "80"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stderr
    results = json.loads(result.stdout)
    folds = {
        name.split(":")[0]: stats["n"]
        for name, stats in results.items()
        if "receipt folded" in name
    }
    assert folds == dict.fromkeys(agents, 2)
    for name, stats in results.items():
        if "via node fetch" in name:
            assert stats["n"] == 2
