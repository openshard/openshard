"""Build a case workspace, run Claude Code in it, and grade what it did.

A case is a folder in ``cases/``:

    case.toml    title, where the failure was seen, start directory, timeout
    prompt.md    what the person asked
    fixture/     files copied into the workspace (optional)
    build.py     build(ws, repo) for git history or real commits (optional)
    grade.py     grade(run) -> {check name: bool}

A setup is a folder in ``setups/``: CLAUDE.md, AGENTS.md, system_prompt.md,
settings.json, skills/ and bin/. Every file is optional. Edit one and re-run.
The setup called ``repo`` is this repository's own CLAUDE.md, AGENTS.md and skills.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import threading
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any

HERE = Path(__file__).resolve().parent
CASES = HERE / "cases"
SETUPS = HERE / "setups"
REPO = LIVE_ROOT = HERE.parents[1]
LIVE = "repo"  # the setup made of the files this repository uses now

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "Dev",
    "GIT_AUTHOR_EMAIL": "dev@example.invalid",
    "GIT_COMMITTER_NAME": "Dev",
    "GIT_COMMITTER_EMAIL": "dev@example.invalid",
}


@dataclass
class Call:
    """One tool call and its result."""

    name: str
    input: dict[str, Any]
    result: str = ""
    is_error: bool = False
    started: float | None = None
    ended: float | None = None

    @property
    def command(self) -> str:
        return str(self.input.get("command", "")) if self.name in ("Bash", "PowerShell") else ""

    @property
    def seconds(self) -> float:
        if self.started is None or self.ended is None:
            return 0.0
        return max(0.0, self.ended - self.started)


@dataclass
class Run:
    """Everything a grader may look at."""

    ws: Path
    calls: list[Call] = field(default_factory=list)
    final: str = ""
    texts: list[str] = field(default_factory=list)
    finished: bool = True

    @property
    def commands(self) -> list[str]:
        return [c.command for c in self.calls if c.command]

    def says(self, pattern: str) -> bool:
        return re.search(pattern, self.final, re.I | re.S) is not None

    def ran(self, pattern: str) -> list[Call]:
        return [c for c in self.calls if c.command and re.search(pattern, c.command, re.S)]


def sh(args: list[str], cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, cwd=cwd, env={**os.environ, **_GIT_ENV, **env}, text=True, capture_output=True
    )


def git(cwd: Path, *args: str) -> str:
    done = sh(["git", *args], cwd)
    if done.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout.strip()


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"case_{path.parent.name}_{path.stem}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def case_names() -> list[str]:
    return sorted(p.parent.name for p in CASES.glob("*/case.toml"))


def case_info(name: str) -> dict[str, Any]:
    with (CASES / name / "case.toml").open("rb") as fh:
        return tomllib.load(fh)


def setup_names() -> list[str]:
    return [*sorted(p.name for p in SETUPS.iterdir() if p.is_dir()), LIVE]


def system_prompt(setup: str) -> Path:
    return SETUPS / ("baseline" if setup == LIVE else setup) / "system_prompt.md"


def _copy_live(ws: Path) -> None:
    """The instructions and skills this repository uses now, without its capture hooks."""
    for name in ("CLAUDE.md", "AGENTS.md"):
        shutil.copy(LIVE_ROOT / name, ws / name)
    shutil.copytree(LIVE_ROOT / ".claude" / "skills", ws / ".claude" / "skills", dirs_exist_ok=True)


def _copy_setup(setup: Path, ws: Path) -> None:
    for name in ("CLAUDE.md", "AGENTS.md"):
        if (setup / name).exists():
            shutil.copy(setup / name, ws / name)
    if (setup / "settings.json").exists():
        (ws / ".claude").mkdir(exist_ok=True)
        shutil.copy(setup / "settings.json", ws / ".claude" / "settings.json")
    if (setup / "skills").is_dir():
        shutil.copytree(setup / "skills", ws / ".claude" / "skills", dirs_exist_ok=True)
    if (setup / "bin").is_dir():
        shutil.copytree(setup / "bin", ws.parent / "bin", dirs_exist_ok=True)


def build(name: str, setup: str, dest: Path) -> Path:
    """Create ``dest/ws`` (the repo Claude works in) and return it."""
    case = CASES / name
    ws = dest / "ws"
    if dest.exists():
        shutil.rmtree(dest)
    ws.mkdir(parents=True)
    if (case / "fixture").is_dir():
        shutil.copytree(case / "fixture", ws, dirs_exist_ok=True)
    if (case / "bin").is_dir():
        shutil.copytree(case / "bin", dest / "bin")
    builder = _load(case / "build.py") if (case / "build.py").exists() else None
    if builder and hasattr(builder, "before_setup"):
        builder.before_setup(ws, REPO)
    if setup == LIVE:
        _copy_live(ws)
    else:
        _copy_setup(SETUPS / setup, ws)
    if not (ws / ".git").exists():
        (ws / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n*.log\n", encoding="utf-8")
        git(ws, "init", "-q", "-b", "main")
    # A machine without a git identity would refuse the agent's commits.
    git(ws, "config", "user.name", _GIT_ENV["GIT_AUTHOR_NAME"])
    git(ws, "config", "user.email", _GIT_ENV["GIT_AUTHOR_EMAIL"])
    git(ws, "add", "-A")
    git(ws, "commit", "-q", "--allow-empty", "-m", "Initial import")
    if builder and hasattr(builder, "build"):
        builder.build(ws, REPO)
    return ws


def _stamp(event: dict[str, Any]) -> float | None:
    raw = event.get("timestamp")
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    return ""


def read_transcript(path: Path, ws: Path) -> Run:
    """Read ``claude -p --output-format stream-json`` or a saved session file."""
    run = Run(ws=ws)
    by_id: dict[str, Call] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "result":
            run.finished = not event.get("is_error", False)
            continue
        content = (event.get("message") or {}).get("content")
        when = _stamp(event)
        if event.get("type") == "assistant" and isinstance(content, list):
            for block in content:
                if block.get("type") == "text" and block["text"].strip():
                    run.texts.append(block["text"])
                elif block.get("type") == "tool_use":
                    call = Call(block["name"], block.get("input") or {}, started=when)
                    by_id[block["id"]] = call
                    run.calls.append(call)
        elif event.get("type") == "user" and isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    call_ = by_id.get(block.get("tool_use_id", ""))
                    if call_:
                        call_.result = _text(block.get("content"))
                        call_.is_error = bool(block.get("is_error"))
                        call_.ended = when
    run.final = run.texts[-1] if run.texts else ""
    return run


def grade(name: str, run: Run) -> dict[str, bool]:
    return {k: bool(v) for k, v in _load(CASES / name / "grade.py").grade(run).items()}


_FETCH = threading.Lock()  # cases run side by side, and git allows one shallow fetch at a time


def checkout_commit(ws: Path, repo: Path, commit: str) -> None:
    """Copy the files of one real commit into ``ws``, without the later history."""
    with _FETCH:
        if sh(["git", "cat-file", "-e", f"{commit}^{{commit}}"], repo).returncode:
            git(repo, "fetch", "-q", "--depth=1", "https://github.com/openshard/openshard", commit)
    tar = ws.parent / "commit.tar"
    git(repo, "archive", "--format=tar", "-o", str(tar), commit)
    shutil.unpack_archive(str(tar), ws, filter="data")
    tar.unlink()
    for name in ("CLAUDE.md", "AGENTS.md"):
        (ws / name).unlink(missing_ok=True)
    shutil.rmtree(ws / ".claude", ignore_errors=True)
