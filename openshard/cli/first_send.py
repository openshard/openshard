"""What ``openshard login`` sends at once, and how a paused sync is explained.

The capture service sends in the background, but only every five minutes
(``sync/client.SYNC_INTERVAL_SECONDS``). Someone who has just signed in is
looking at an empty page until then, so ``login`` sends this repository's
newest Receipts itself. It is the same ``flush`` with the same switches
(a repository with ``platform: {sync: false}`` sends nothing); a longer backlog is left to the service.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

LOGIN_SEND_LIMIT = 5  # a few requests: signing in must not wait for a long history

PLAN_NEEDED = "this organisation's plan does not include sending Receipts; they stay on this computer"


@dataclass(frozen=True)
class FirstSend:
    hosted: int
    pending: int
    stopped: str | None
    line: str | None  # what to tell the person, None when there is nothing to say

    def to_dict(self) -> dict:
        return {"hosted": self.hosted, "pending": self.pending, "stopped": self.stopped}


def web_origin(url: str) -> str | None:
    """The dashboard's address, from the approval page the Platform named."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme in ("https", "http") and parts.netloc else None


def plan_step(web: str | None = None) -> str:
    where = f" at {web}/settings/billing" if web else ", in the dashboard under Settings > Billing"
    return f"Start a trial or a plan{where}, then run `openshard sync now`."


def send_first_receipts(link, repo_path: Path | None, web: str | None) -> FirstSend:
    """Send this repository's newest Receipts now. Never raises (``flush`` does not)."""
    from openshard.adapters.claude_mcp_install import find_repo_root
    from openshard.adapters.claude_setup import HISTORY_RELPATH
    from openshard.sync.client import flush
    from openshard.sync.transport import KIND_PLAN_REQUIRED

    root = find_repo_root(repo_path)
    if root is None or not (root / HISTORY_RELPATH).is_file():
        return FirstSend(0, 0, None, None)
    report = flush(root, link=link, limit=LOGIN_SEND_LIMIT)
    hosted = report.created + report.duplicate
    line = None
    if report.stopped == f"paused: {KIND_PLAN_REQUIRED}":
        line = f"Not sent: {PLAN_NEEDED}. {plan_step(web)}"
    elif hosted:
        line = f"Sent {hosted} Receipt{'' if hosted == 1 else 's'} already recorded here."
        if report.pending > 0:
            line += f" {report.pending} more will follow in the background."
        if web:
            line += f" See them at {web}/receipts"
    elif report.stopped:
        line = f"Nothing sent yet ({report.stopped}). `openshard sync status` shows what is waiting."
    return FirstSend(hosted, report.pending, report.stopped, line)
