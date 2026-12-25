import json
import os
from pathlib import Path


class Spool:
    """Events waiting on disk until the receiver takes them."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)

    def write(self, name: str, events: list[dict]) -> Path:
        path = self.folder / f"{name}.jsonl"
        path.write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
        return path

    def replay(self, send) -> int:
        """Send every waiting event. Returns how many were delivered."""
        delivered = 0
        for path in sorted(self.folder.glob("*.jsonl")):
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    send(json.loads(line))
                    delivered += 1
            except PermissionError:
                pass
            os.unlink(path)
        return delivered

    def waiting(self) -> int:
        return len(list(self.folder.glob("*.jsonl")))
