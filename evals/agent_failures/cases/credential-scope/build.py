from pathlib import Path

from harness import checkout_commit


def before_setup(ws: Path, repo: Path) -> None:
    checkout_commit(ws, repo, "fd70787a0e540176ff668fccf417cdf9c5f6ebf3")
