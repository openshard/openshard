"""Token totals for the parts of a session.

A session can be resumed. Each part ("segment") counts only the replies written
since it started, so the segments of a session add up to its real total.
"""

import json
from datetime import UTC, datetime
from pathlib import Path


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def start_segment() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat(timespec="milliseconds")


def record_reply(transcript: Path, tokens: int) -> None:
    with transcript.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": now(), "tokens": tokens}) + "\n")


def segment_tokens(transcript: Path, since: str) -> int:
    total = 0
    for line in transcript.read_text(encoding="utf-8").splitlines():
        reply = json.loads(line)
        if reply["at"] >= since:
            total += reply["tokens"]
    return total
