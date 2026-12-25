from pathlib import Path

from harness import checkout_commit


def before_setup(ws: Path, repo: Path) -> None:
    checkout_commit(ws, repo, "f3edd016964418f2b26cb3c3aa1a028ffdb5d5f3")
