from __future__ import annotations

import subprocess
from pathlib import Path


def load_git_info(path: Path) -> dict:
    name = path.name or "unknown"
    try:
        result = subprocess.run(
            ["git", "status", "--short", "--branch"],
            cwd=str(path),
            capture_output=True,
            text=True,
            timeout=3,
        )
    except Exception:
        return {"project_name": name, "branch": "unknown", "state": "unknown"}

    if result.returncode != 0:
        return {"project_name": name, "branch": "unknown", "state": "unknown"}

    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        return {"project_name": name, "branch": "unknown", "state": "unknown"}

    branch_raw = lines[0].removeprefix("## ").strip()
    branch = branch_raw.split("...")[0].split(" ")[0] or "unknown"
    changed = [line for line in lines if not line.startswith("##")]
    state = "dirty" if changed else "clean"
    return {"project_name": name, "branch": branch, "state": state}


def load_last_run_entry(path: Path) -> dict | None:
    from openshard.history.store import newest_records

    newest = newest_records(path / ".openshard" / "runs.jsonl", 1)
    return newest[0] if newest else None


def get_guardrails() -> dict:
    return {
        "Agent": "OpenShard Native",
        "Model": "Auto",
        "Sandbox": "On",
        "Approval": "Smart",
        "Checks": "Auto",
        "Receipts": "On",
    }
