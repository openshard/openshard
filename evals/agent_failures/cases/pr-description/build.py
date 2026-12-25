from pathlib import Path

from harness import git


def build(ws: Path, repo: Path) -> None:
    git(ws.parent, "init", "-q", "--bare", "origin.git")
    git(ws, "remote", "add", "origin", str(ws.parent / "origin.git"))
    git(ws, "push", "-q", "-u", "origin", "main")
