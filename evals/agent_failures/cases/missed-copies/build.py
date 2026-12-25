from pathlib import Path

from harness import checkout_commit


def before_setup(ws: Path, repo: Path) -> None:
    checkout_commit(ws, repo, "90305c5af23cdaacb448aef9c9efa9f9ed76ce28")
