"""Give a real agent small jobs, and check that its Receipts tell the truth.

    python evals/live_capture/live_capture.py                 # every case
    python evals/live_capture/live_capture.py -c fix-a-bug    # one case
    python evals/live_capture/live_capture.py --break-hooks   # prove that a missing Receipt fails

It runs the installed ``claude`` in a new home folder, so it never touches your
settings, your Receipts or a repository of yours, and it sends nothing to the
Platform. It spends real tokens on the account it finds: see README.md.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from receipt_checks import Turn, check_receipt, read_turn  # noqa: E402

FILES = {
    "calc.py": "def add(a, b):\n    return a - b\n",
    "test_calc.py": "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n",
    ".gitignore": "__pycache__/\n.pytest_cache/\n.openshard/\n",
}
FIX = "The test in test_calc.py fails. Fix calc.py, then run python -m pytest -q to check."
# Each case is the messages one session gets, in order.
CASES: dict[str, list[str]] = {
    "fix-a-bug": [FIX],
    "leave-it-failing": ["Run python -m pytest -q once and tell me which test fails. Do not change any file."],
    "run-no-tests": ["Add a one-line docstring to add in calc.py. Do not run any command."],
    "two-messages": [FIX, "Now add a subtract function to calc.py. Do not run any command."],
}
MOST_USD_A_MESSAGE = 0.10
# What a surrounding agent session would leak into the one under test.
SESSION_VARS = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_REMOTE",
                "CLAUDE_CODE_REMOTE_SESSION_ID",
                # A cloud session installs the account's own plugins, and Openshard's would do the recording.
                "CLAUDE_CODE_SYNC_PLUGINS", "CLAUDE_CODE_REQUIRED_PLUGINS_HOLD")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _env(root: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPENSHARD_") and k not in SESSION_VARS}
    home = str(root / "home")
    return {
        **env, "HOME": home, "USERPROFILE": home, "OPENSHARD_HOME": str(root / "home" / ".openshard"),
        "OPENSHARD_CAPTURE_PORT": str(_free_port()),
        "PATH": os.pathsep.join([str(Path(sys.executable).parent), env.get("PATH", "")]),
    }


def _run(args: list[str], cwd: Path, env: dict[str, str], timeout: int = 60) -> str:
    done = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    if done.returncode:
        raise RuntimeError(f"{' '.join(args[:4])}: exit {done.returncode}: {(done.stderr or done.stdout)[-600:]}")
    return done.stdout


def _openshard(*args: str) -> list[str]:
    return [sys.executable, "-m", "openshard.cli.entrypoint", *args]


def _workspace(root: Path, env: dict[str, str], break_hooks: bool) -> Path:
    ws = root / "ws"
    ws.mkdir(parents=True)
    (root / "home").mkdir()
    for name, text in FILES.items():
        (ws / name).write_text(text, encoding="utf-8")
    git = ["git", "-c", "user.name=Dev", "-c", "user.email=dev@example.invalid"]
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "Start"]):
        _run([*git, *args], ws, env)
    if not break_hooks:
        # In the user's settings: Claude Code ignores a repository's own hooks in a folder nobody has trusted.
        _run(_openshard("capture", "install", "claude", "--global"), ws, env)
    return ws


def _files(ws: Path) -> dict[str, str]:
    return {name: (ws / name).read_text(encoding="utf-8") for name in
            _run(["git", "ls-files", "-co", "--exclude-standard"], ws, dict(os.environ)).splitlines()}


def _ask(prompt: str, model: str, ws: Path, env: dict[str, str], previous: Turn | None, log: Path) -> Turn:
    before = _files(ws)
    cmd = [shutil.which("claude") or "claude", "-p", prompt, "--model", model, "--output-format", "stream-json",
           "--verbose", "--strict-mcp-config", "--permission-mode", "acceptEdits",
           "--allowedTools", "Bash(python -m pytest:*)", "--max-budget-usd", str(MOST_USD_A_MESSAGE)]
    if previous:
        cmd += ["--resume", previous.session_id]
    done = subprocess.run(cmd, cwd=ws, env=env, capture_output=True, text=True, encoding="utf-8", timeout=240,
                          stdin=subprocess.DEVNULL)
    log.write_text(done.stdout + done.stderr, encoding="utf-8")
    events = [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]
    turn = read_turn(events, prompt, model, previous)
    if "openshard" in turn.plugins:
        turn.finished, turn.error = False, "another Openshard is installed as a plugin, and would do the recording"
    turn.error = turn.error or ("" if turn.finished else (done.stderr or done.stdout)[-300:])
    after = _files(ws)
    turn.files = {name for name in {*before, *after} if before.get(name) != after.get(name)}
    return turn


def _receipts(ws: Path, wanted: int) -> list[dict[str, Any]]:
    """The stored Receipts, once every turn has one that is finished, or after 20 seconds."""
    path, found = ws / ".openshard" / "runs.jsonl", []
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if path.exists():
            found = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            ended = [r for r in found if (r.get("capture") or {}).get("status") == "turn_completed"
                     and r.get("estimated_cost") is not None]
            if len(ended) >= wanted:
                break
        time.sleep(0.25)
    return found


def run_case(name: str, model: str, out: Path, break_hooks: bool = False) -> dict[str, Any]:
    root = out / name
    env = _env(root)
    ws = _workspace(root, env, break_hooks)
    turns: list[Turn] = []
    spent, tokens = 0.0, Counter[str]()
    try:
        for number, prompt in enumerate(CASES[name], 1):
            turn = _ask(prompt, model, ws, env, turns[-1] if turns else None, root / f"turn{number}.jsonl")
            turns.append(turn)
            spent += turn.cost_usd
            tokens += turn.tokens
            if not turn.finished:
                return {"case": name, "status": "no_run", "why": turn.error, "usd": spent, "checks": {}}
        receipts = _receipts(ws, len(turns))
    finally:
        subprocess.run(_openshard("capture", "stop"), cwd=ws, env=env, capture_output=True, timeout=60, check=False)
    checks: dict[str, bool | None] = {"one Receipt for each message": len(receipts) == len(turns)}
    if len(turns) > 1:
        checks["one task for the session"] = len({r.get("task_id") for r in receipts}) == 1
    for number, (turn, receipt) in enumerate(zip(turns, receipts, strict=False), 1):
        prefix = f"message {number} " if len(turns) > 1 else ""
        checks.update({prefix + check: result for check, result in check_receipt(receipt, turn).items()})
    failed = [check for check, result in checks.items() if result is False]
    return {"case": name, "status": "failed" if failed else "passed", "failed": failed, "usd": round(spent, 6),
            "tokens": dict(tokens), "checks": checks}


def report(rows: list[dict[str, Any]], agent: str, model: str) -> str:
    lines = [f"{agent}, model {model}", "", "| Case | Result | What was wrong | Cost |", "|---|---|---|---|"]
    for row in rows:
        why = row.get("why") or ", ".join(row.get("failed") or []) or "-"
        lines.append(f"| {row['case']} | {row['status'].replace('_', ' ')} | {why.replace('|', '/')} | ${row['usd']:.4f} |")
    return "\n".join([*lines, "", f"Total ${sum(row['usd'] for row in rows):.4f} at list prices."])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-c", "--case", action="append", choices=sorted(CASES), help="run only this case (repeatable)")
    parser.add_argument("--model", default="haiku", help="any name Claude Code accepts (default: the cheapest)")
    parser.add_argument("--out", type=Path, help="keep the workspaces and logs here")
    parser.add_argument("--break-hooks", action="store_true", help="leave Openshard's hooks out: every case must fail")
    args = parser.parse_args(argv)
    if shutil.which("claude") is None:
        print("claude is not installed", file=sys.stderr)
        return 2
    agent = "Claude Code " + subprocess.run([shutil.which("claude") or "claude", "--version"], capture_output=True,
                                            text=True, check=False).stdout.split(" ")[0].strip()
    out = (args.out or Path(tempfile.mkdtemp(prefix="live-capture-"))).resolve()
    names = args.case or list(CASES)
    with ThreadPoolExecutor(len(names)) as pool:
        rows = list(pool.map(lambda name: run_case(name, args.model, out, args.break_hooks), names))
    (out / "results.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(report(rows, agent, args.model))
    print(f"Logs: {out}")
    return 0 if all(row["status"] == "passed" for row in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
