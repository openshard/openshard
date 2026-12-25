from __future__ import annotations

import json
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
    jsonl_path = path / ".openshard" / "runs.jsonl"
    if not jsonl_path.exists():
        return None
    lines = [ln.strip() for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        return None
    try:
        return json.loads(lines[-1])
    except json.JSONDecodeError:
        return None


def get_guardrails() -> dict:
    return {
        "Agent": "OpenShard Native",
        "Model": "Auto",
        "Sandbox": "On",
        "Approval": "Smart",
        "Checks": "Auto",
        "Receipts": "On",
    }
