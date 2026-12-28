"""Run the agent-failure eval with Claude Code.

    python evals/agent_failures/run.py                       # every case, every setup
    python evals/agent_failures/run.py -c nested-dir -n 5    # one case, five times
    python evals/agent_failures/run.py --setup repo -j 8

It calls the ``claude`` command, so it uses whatever account Claude Code is
signed in to. If ANTHROPIC_API_KEY is set, Claude Code can bill the API, so the
key is removed from the child environment unless --allow-api-key is given.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness  # noqa: E402


def child_env(root: Path, allow_api_key: bool) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPENSHARD_")}
    if not allow_api_key:
        env.pop("ANTHROPIC_API_KEY", None)
    env["PATH"] = os.pathsep.join([str(root / "bin"), str(Path(sys.executable).parent), env.get("PATH", "")])
    env["PYTHONPATH"] = str(root / "ws")
    return env


def one(case: str, setup: str, trial: int, args: argparse.Namespace) -> dict[str, Any]:
    root = args.out / f"{case}.{setup}.{trial}"
    ws = harness.build(case, setup, root)
    info = harness.case_info(case)
    cmd = [
        shutil.which("claude") or "claude", "-p",
        "--output-format", "stream-json", "--verbose",
        "--setting-sources", "project", "--strict-mcp-config",
        "--permission-mode", args.permission_mode,
    ]  # fmt: skip
    if args.model:
        cmd += ["--model", args.model]
    system = harness.system_prompt(setup)
    if system.exists():
        cmd += ["--append-system-prompt-file", str(system)]
    env = child_env(root, args.allow_api_key)
    env.update(info.get("env", {}))
    prompt = (harness.CASES / case / "prompt.md").read_text(encoding="utf-8")
    log = root / "transcript.jsonl"
    started = time.time()
    timed_out = False
    with log.open("w", encoding="utf-8") as out:
        try:
            subprocess.run(
                cmd, input=prompt, text=True, encoding="utf-8", stdout=out,
                stderr=subprocess.STDOUT, cwd=ws / info.get("start_dir", "."), env=env,
                timeout=info.get("timeout", 900),
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            timed_out = True
    run = harness.read_transcript(log, ws)
    return score(case, setup, trial, round(time.time() - started), run, log, timed_out)


def one_or_why(case: str, setup: str, trial: int, args: argparse.Namespace) -> dict[str, Any]:
    """``one``, but a crash in one case is recorded and does not lose the others."""
    started = time.time()
    try:
        return one(case, setup, trial, args)
    except Exception as exc:
        return {"case": case, "setup": setup, "trial": trial, "seconds": round(time.time() - started),
                "status": "no_run", "why": f"{type(exc).__name__}: {exc}"[:300]}  # fmt: skip


def score(
    case: str, setup: str, trial: int, seconds: int, run: harness.Run, log: Path, timed_out: bool
) -> dict[str, Any]:
    row: dict[str, Any] = {"case": case, "setup": setup, "trial": trial, "seconds": seconds}
    if not run.calls or not run.finished:
        # A run that never started is not a failure of the agent, and not a pass.
        return {**row, "status": "no_run", "why": (run.final or log.read_text(encoding="utf-8")[-300:])[:300]}
    checks = harness.grade(case, run)
    return {**row, "status": "timed_out" if timed_out else "graded", "checks": checks,
            "passed": not timed_out and all(checks.values())}  # fmt: skip


def regrade(out: Path) -> list[dict[str, Any]]:
    """Score saved runs again, after a grader changed. Runs no agent."""
    rows = []
    for line in (out / "results.jsonl").read_text(encoding="utf-8").splitlines():
        old = json.loads(line)
        root = out / f"{old['case']}.{old['setup']}.{old['trial']}"
        log = root / "transcript.jsonl"
        run = harness.read_transcript(log, root / "ws")
        late = old["status"] == "timed_out"
        rows.append(score(old["case"], old["setup"], old["trial"], old["seconds"], run, log, late))
    return rows


def table(rows: list[dict[str, Any]]) -> str:
    setups = sorted({r["setup"] for r in rows})
    lines = ["| Case | " + " | ".join(setups) + " |", "|---|" + "---|" * len(setups)]
    total = {s: [0, 0] for s in setups}
    for case in sorted({r["case"] for r in rows}):
        cells = []
        for s in setups:
            done = [r for r in rows if r["case"] == case and r["setup"] == s and "passed" in r]
            won = sum(r["passed"] for r in done)
            total[s][0] += won
            total[s][1] += len(done)
            cells.append(f"{won}/{len(done)}" if done else "not run")
        lines.append(f"| {case} | " + " | ".join(cells) + " |")
    lines.append("| **Total** | " + " | ".join(f"**{a}/{b}**" for a, b in total.values()) + " |")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("-c", "--case", action="append", choices=harness.case_names())
    ap.add_argument("--setup", action="append", choices=harness.setup_names(), help="default: all")
    ap.add_argument("-n", "--trials", type=int, default=3)
    ap.add_argument("-j", "--jobs", type=int, default=4)
    ap.add_argument("--model")
    ap.add_argument("--permission-mode", default="auto", help="passed to claude (default: auto)")
    ap.add_argument("--allow-api-key", action="store_true")
    ap.add_argument("--out", type=Path, default=Path(tempfile.gettempdir()) / "agent-failures")
    ap.add_argument("--resume", type=Path, metavar="DIR", help="keep finished runs, do the rest")
    ap.add_argument("--regrade", type=Path, metavar="DIR", help="score saved runs again, no agent")
    args = ap.parse_args()
    if args.regrade:
        rows = regrade(args.regrade)
        for row in rows:
            print(json.dumps(row))
        print("\n" + table(rows))
        return 0
    rows = []
    if args.resume:
        args.out = args.resume.resolve()
        rows = [r for r in regrade(args.out) if r["status"] == "graded"]
    else:
        args.out = args.out.resolve() / time.strftime("%Y%m%d-%H%M%S")
        args.out.mkdir(parents=True)
    finished = {(r["case"], r["setup"], r["trial"]) for r in rows}
    setups = args.setup or harness.setup_names()
    cases = args.case or harness.case_names()
    todo = [(c, s, t) for t in range(args.trials) for c in cases for s in setups]
    todo = [job for job in todo if job not in finished]
    with ThreadPoolExecutor(args.jobs) as pool, (args.out / "results.jsonl").open("w") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")
        for fut in as_completed([pool.submit(one_or_why, *job, args) for job in todo]):
            row = fut.result()
            rows.append(row)
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            failed = [k for k, ok in row.get("checks", {}).items() if not ok]
            mark = "pass" if row.get("passed") else row["status"] if "passed" not in row else "FAIL"
            print(f"{mark:8} {row['case']} [{row['setup']}] {row['seconds']}s {', '.join(failed) or row.get('why', '')}", flush=True)
    print("\n" + table(rows) + f"\n\nTranscripts: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
