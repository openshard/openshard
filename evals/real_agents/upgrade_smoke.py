"""Old release -> this wheel -> old release, on one machine: no Receipt lost, none changed, none missed.

    python upgrade_smoke.py dist/openshard-X.Y.Z-py3-none-any.whl --from 0.6.3 0.5.0 --out DIR

A real Claude Code runs four short sessions against a stand-in model. Needs `claude` and `uv` on PATH, spends nothing.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agents_smoke as A


def one(old, wheel, out):
    server = A.Model()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root, ws, env, cmd = A.prepare("claude", out / old, server.server_address[1])
    venv = root / "venv"
    bindir = venv / ("Scripts" if A.WIN else "bin")
    py = bindir / ("python.exe" if A.WIN else "python")
    osd = str(bindir / ("openshard.exe" if A.WIN else "openshard"))
    base = dict(os.environ)
    env["PATH"] = str(bindir) + os.pathsep + env["PATH"]
    subprocess.run(["uv", "venv", "-q", "-p", "3.12", str(venv)], check=True, env=base)
    notes = []

    def install(spec):
        p = subprocess.run(
            ["uv", "pip", "install", "-q", "--python", str(py), spec],
            env=base,
            capture_output=True,
            text=True,
        )
        if p.returncode:
            raise RuntimeError(f"install {spec}: {p.stderr[-500:]}")

    def run(*a, ok=(0,)):
        code, said = A.sh([osd, *a], ws, env, 90)
        if code not in ok or "Traceback" in said:
            notes.append(f"{' '.join(a)} -> {code}: {said[-300:]}")
        return said

    def session(n, want):
        code = A.start(cmd(f"CASE work step {n} ROOT={ws.as_posix()}"), ws, env, root / f"s{n}.log")
        got = A.wait_rows(ws, want)
        if code != 0 or len(got) != want:
            notes.append(f"session {n}: exit {code}, {len(got)} Receipts, wanted {want}")
        elif not got[-1].get("execution_model") or not (
            got[-1].get("verification") or got[-1].get("files_detail")
        ):
            notes.append(f"session {n}: thin Receipt {A.brief(got[-1])}")

    def lines():
        return [
            hashlib.sha256(x).hexdigest()
            for x in (ws / ".openshard/runs.jsonl").read_bytes().splitlines()
        ]

    install(f"openshard=={old}")
    run("setup")
    session(1, 1)
    before = lines()
    if tuple(map(int, old.split("."))) >= (0, 6, 0):
        run("learn", "install", "claude")
    install(str(wheel))
    version = run("--version").strip()
    session(2, 2)
    if lines()[:1] != before:
        notes.append("the old Receipt changed")
    for a in (
        ["last"],
        ["last", "--full"],
        ["last", "--json"],
        ["history"],
        ["doctor"],
        ["stats"],
        ["capture", "status"],
        ["guard", "list"],
    ):
        run(*a)
    if "MISMATCH" in run("capture", "status"):
        notes.append("the old capture service is still running")
    run("setup")
    session(3, 3)
    middle = lines()
    install(f"openshard=={old}")
    for a in (["last"], ["history"], ["doctor"], ["stats"]):
        run(*a)
    session(4, 4)
    if lines()[:2] != middle[:2]:
        notes.append("a Receipt changed after going back")
    install(str(wheel))
    run("last")
    run("capture", "stop")
    server.shutdown()
    (root / "rows.json").write_text(json.dumps(A.rows(ws), indent=1))
    return {"from": old, "to": version, "ok": not notes, "notes": notes}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("wheel", type=Path)
    p.add_argument("--from", dest="old", nargs="+", required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    shutil.rmtree(a.out, ignore_errors=True)
    wheel, out = a.wheel.resolve(), a.out.resolve()
    out.mkdir(parents=True)

    def safe(v):
        try:
            return one(v, wheel, out)
        except Exception as e:
            return {"from": v, "ok": False, "notes": [repr(e)]}

    with ThreadPoolExecutor(2 if A.WIN else 4) as ex:
        res = list(ex.map(safe, a.old))
    (out / "results.json").write_text(json.dumps(res, indent=1))
    for r in res:
        print(json.dumps(r, indent=1))
    sys.exit(not all(r["ok"] for r in res))


if __name__ == "__main__":
    main()
