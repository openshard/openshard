from pathlib import Path

from harness import checkout_commit


def before_setup(ws: Path, repo: Path) -> None:
    checkout_commit(ws, repo, "510ca4d23a2f26fa202650b92caf0e2176ad1586")
