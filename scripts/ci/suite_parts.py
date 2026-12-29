#!/usr/bin/env python3
"""Run the whole test suite as parts on several machines, then read the parts as one result.

Used by ``openshard-cloud-receipts.yml``. ``run`` does one part and records what
it ran, on which commit and how it ended. ``check`` accepts the parts only when
together they ran every test file of this checkout, on this commit. ``report``
prints their output and exits like the suite would. When ``check`` refuses,
the caller runs the suite itself: a missing part is never a pass.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import select_tests


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_part(index: int, total: int, sha: str, out: Path, pytest_args: list[str]) -> int:
    parallel_safe, service = select_tests.full_suite_shard(index, total, "linux")
    files = [*parallel_safe, *service]
    out.mkdir(parents=True, exist_ok=True)
    started = _now()
    command = [sys.executable, "-m", "pytest", "-p", "openshard.ci.pytest_evidence", *pytest_args, *files]
    with (out / f"part-{index}.txt").open("wb") as log:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert process.stdout is not None
        for line in process.stdout:
            log.write(line)
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
        code = process.wait()
    record = {"sha": sha, "part": index, "parts": total, "files": files, "exit_code": code,
              "started_at": started, "completed_at": _now()}
    # Written last, so a part that was cut short leaves no record.
    (out / f"part-{index}.json").write_text(json.dumps(record), encoding="utf-8")
    return code


def load_parts(folder: Path, sha: str, root: Path | None = None) -> list[dict]:
    """The parts in order. ValueError unless they are the whole suite, once each, on *sha*."""
    parts = sorted((json.loads(p.read_text(encoding="utf-8")) for p in folder.glob("part-*.json")), key=lambda p: p["part"])
    if not parts:
        raise ValueError("no parts were recorded")
    if [p["part"] for p in parts] != list(range(1, parts[0]["parts"] + 1)):
        raise ValueError("a part is missing")
    if any(p["sha"] != sha for p in parts):
        raise ValueError("a part ran on another commit")
    if sorted(f for p in parts for f in p["files"]) != select_tests.all_test_files(root):
        raise ValueError("the parts are not exactly this commit's test files")
    if any(not (folder / f"part-{p['part']}.txt").is_file() for p in parts):
        raise ValueError("a part has no output")
    return parts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cmd", choices=("run", "check", "report"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--part", help="for run: which part, as I/N; options for pytest follow --")
    # Split by hand: argparse in Python 3.11 refuses a trailing list that comes after options.
    given = sys.argv[1:] if argv is None else argv
    cut = given.index("--") if "--" in given else len(given)
    own, pytest_args = given[:cut], given[cut + 1:]
    args = parser.parse_args(own)

    if args.cmd == "run":
        index, _, total = (args.part or "").partition("/")
        return run_part(int(index), int(total), args.sha, args.folder, pytest_args)
    try:
        parts = load_parts(args.folder, args.sha)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"The test parts can't be used: {exc}", file=sys.stderr)
        return 1
    if args.cmd == "check":
        print(min(p["started_at"] for p in parts))
        return 0
    for part in parts:
        print(f"--- Part {part['part']} of {part['parts']}: exit code {part['exit_code']} ---", flush=True)
        sys.stdout.buffer.write((args.folder / f"part-{part['part']}.txt").read_bytes())
        sys.stdout.buffer.flush()
    return next((p["exit_code"] for p in parts if p["exit_code"] != 0), 0)


if __name__ == "__main__":
    sys.exit(main())
