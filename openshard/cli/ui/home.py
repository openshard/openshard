from __future__ import annotations

import subprocess
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any

from rich import box
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from openshard.analysis.repo import RepoFacts, analyze_repo
from openshard.cli.run_entries import _LOG_PATH
from openshard.config.settings import load_config_safe

from .console import make_console
from .theme import ACCENT_STYLE, BORDER_STYLE, BRAND_STYLE, MUTED_STYLE, SECTION_STYLE, TIP_STYLE

TAGLINE = "Receipts for AI coding agents."

QUICK_COMMANDS = [
    ("setup",    "Connect your coding agents"),
    ("last",     "Inspect latest receipt"),
    ("history",  "Recent work in this repo"),
    ("context",  "What Openshard would surface for a task"),
    ("stats",    "Counts over recorded Shards"),
    ("demo shard", "Preview Openshard output"),
]


@dataclass
class HomeState:
    title: str
    mode: str
    repo_short: str
    git_state: str
    stack_state: str
    receipts: list[dict[str, Any]]


def gather_home_state() -> HomeState:
    cwd = Path.cwd()
    configured = _config_found()
    facts = _safe_analyze_repo(cwd)
    return HomeState(
        title=_title(),
        mode="Configured" if configured else "Not configured",
        repo_short=_repo_short(cwd),
        git_state=_git_state(cwd, facts),
        stack_state=_stack_state(facts),
        receipts=_recent_receipts(cwd / _LOG_PATH),
    )


def render_home_screen() -> None:
    """Render the Openshard home screen without provider/model side effects."""
    state = gather_home_state()
    console = make_console()
    console.print(_build_cockpit_panel(state))
    console.print()
    console.print(_build_quick_commands_panel())
    console.print()
    console.print(_build_prompt_hint_panel())
    console.print()
    console.print(render_controls_row())
    console.print()


render_home = render_home_screen  # backward-compat alias


def render_brand_panel(state: HomeState) -> Table:
    outer = Table.grid()
    outer.add_column()

    header = Text()
    header.append("* Openshard", style=BRAND_STYLE)
    outer.add_row(header)
    outer.add_row(Text(TAGLINE, style=MUTED_STYLE))
    outer.add_row(Text(""))

    status = Table.grid(padding=(0, 1))
    status.add_column(style=SECTION_STYLE, no_wrap=True)
    status.add_column()
    status.add_row("Mode:", state.mode)
    status.add_row("Repo:", state.repo_short)
    status.add_row("Git:", state.git_state)
    status.add_row("Stack:", state.stack_state)

    outer.add_row(status)
    return outer


def render_tips_panel() -> Text:
    t = Text()
    t.append("Tips for getting started\n", style=ACCENT_STYLE)
    for tip in (
        "openshard setup",
        "openshard last --full",
        "openshard demo shard",
        "openshard doctor",
    ):
        t.append(f"  > {tip}\n", style=TIP_STYLE)
    return t


def render_recent_receipts(receipts: list[dict[str, Any]]) -> Table:
    outer = Table.grid()
    outer.add_column()
    outer.add_row(Text("Recent receipts", style=ACCENT_STYLE))
    if not receipts:
        outer.add_row(Text("  No recent receipts yet.", style=MUTED_STYLE))
        return outer

    # Fixed columns keep each receipt on one clean row. no_wrap stops "no cost"
    # (and costs) from splitting across lines; min_width protects the Cost/Verify
    # columns so only the Task cell ellipsizes in a narrow panel.
    table = Table.grid(padding=(0, 2))
    table.add_column(style=SECTION_STYLE, no_wrap=True, overflow="ellipsis")  # Task
    table.add_column(style=MUTED_STYLE, no_wrap=True, justify="left", min_width=7)  # Cost
    table.add_column(style=MUTED_STYLE, no_wrap=True, min_width=7)  # Verify
    table.add_row("Task", "Cost", "Verify")
    attestations = _load_attestations(Path.cwd() / _LOG_PATH)
    for entry in reversed(receipts):
        task, cost, verify = _receipt_row(entry, attestations)
        table.add_row(task, cost, verify)

    outer.add_row(table)
    return outer


def render_controls_row() -> Text:
    t = Text()
    t.append("Openshard records:  ", style=SECTION_STYLE)
    for i, label in enumerate(("Risk", "Verify", "Cost", "Receipt")):
        if i:
            t.append("  ")
        t.append(label, style=BRAND_STYLE)
    return t


def _build_cockpit_panel(state: HomeState) -> Panel:
    right_col = Table.grid()
    right_col.add_column()
    right_col.add_row(render_tips_panel())
    right_col.add_row(Text(""))
    right_col.add_row(render_recent_receipts(state.receipts))

    grid = Table.grid(padding=(0, 3), expand=True)
    grid.add_column(ratio=1)
    grid.add_column(ratio=1)
    grid.add_row(render_brand_panel(state), right_col)

    return Panel(
        grid,
        title=state.title,
        title_align="center",
        border_style=BORDER_STYLE,
        box=box.ROUNDED,
        padding=(1, 2),
    )


def _build_quick_commands_panel() -> Panel:
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold", no_wrap=True, min_width=10)
    grid.add_column(style=MUTED_STYLE)
    for cmd, desc in QUICK_COMMANDS:
        grid.add_row(cmd, desc)
    return Panel(
        grid,
        title="Quick commands",
        title_align="left",
        border_style=BORDER_STYLE,
        box=box.ROUNDED,
        padding=(0, 2),
    )


def _build_prompt_hint_panel() -> Panel:
    t = Text()
    t.append("> ", style=BRAND_STYLE)
    t.append("Type a command or try: openshard last", style=MUTED_STYLE)
    return Panel(t, border_style=BORDER_STYLE, box=box.ROUNDED, padding=(0, 2))



def _title() -> str:
    try:
        version = metadata.version("openshard")
    except metadata.PackageNotFoundError:
        return "Openshard dev"
    return f"Openshard v{version}"


def _config_found() -> bool:
    """Whether this repository has a config file of its own."""
    try:
        return load_config_safe()[2] is not None
    except Exception:
        return False


def _safe_analyze_repo(path: Path) -> RepoFacts | None:
    try:
        return analyze_repo(path)
    except Exception:
        return None


def _repo_short(path: Path) -> str:
    parts = path.parts
    if len(parts) >= 2:
        return "/".join(parts[-2:])
    return path.name or str(path)


def _git_state(path: Path, facts: RepoFacts | None) -> str:
    try:
        result = subprocess.run(
            ["git", "status", "--short", "--branch"],
            cwd=str(path),
            capture_output=True,
            text=True,
            timeout=3,
        )
    except Exception:
        result = None

    if result is None or result.returncode != 0:
        changed = len(facts.changed_files) if facts else 0
        if changed:
            return f"{changed} changed file(s)"
        return "Git unavailable"

    lines = [line for line in result.stdout.splitlines() if line.strip()]
    changed = [line for line in lines if not line.startswith("##")]  # type: ignore[assignment]  # reuses name from early-return branch where changed was int
    branch = lines[0].removeprefix("## ").strip() if lines else "unknown branch"
    if changed:
        return f"{branch} · {len(changed)} changed"  # type: ignore[arg-type]  # changed is list[str] here; mypy infers int from earlier branch
    return f"{branch} · clean"


def _stack_state(facts: RepoFacts | None) -> str:
    if facts is None:
        return "repo analysis unavailable"

    parts: list[str] = []
    if facts.languages:
        parts.append(", ".join(lang.title() for lang in facts.languages))
    if facts.framework:
        parts.append(facts.framework)
    if facts.test_command:
        parts.append("tests detected")
    elif facts.package_files:
        parts.append(", ".join(facts.package_files[:3]))
    return " · ".join(parts) if parts else "stack not detected"


def _recent_receipts(log_path: Path) -> list[dict[str, Any]]:
    from openshard.history.store import newest_records

    try:
        return newest_records(log_path, 3)
    except Exception:
        return []


def _receipt_row(entry: dict[str, Any], attestations: list[dict[str, Any]] | None = None) -> tuple[str, str, str]:
    """Return (task, cost, verify) cells for one recent-receipt row."""
    task = _shorten(str(entry.get("task") or entry.get("summary") or "untitled run"), 16)
    cost = entry.get("estimated_cost")
    cost_label = f"${cost:.4f}" if isinstance(cost, (int, float)) else "no cost"
    return task, cost_label, _verify_label(entry, attestations)


def _load_attestations(log_path: Path) -> list[dict[str, Any]]:
    try:
        from openshard.verification.post_session import load_attestations

        return load_attestations(log_path.parent)
    except Exception:
        return []


def _verify_label(entry: dict[str, Any], attestations: list[dict[str, Any]] | None = None) -> str:
    """The Verify cell: the same interpretation ``last`` / ``proof`` / ``trust`` use.

    ``verified`` only when Openshard (or an independent system) observed the
    outcome; an agent's own reported pass is ``reported``, never ``verified``.
    """
    from openshard.history.shard_contract import build_shard_receipt
    from openshard.history.verification_truth import (
        STATE_AGENT_REPORTED_FAILED,
        STATE_AGENT_REPORTED_PARTIAL,
        STATE_AGENT_REPORTED_PASSED,
        STATE_ATTEMPTED_UNVERIFIED,
        STATE_NOT_RUN,
        STATE_SKIPPED,
        STATE_VERIFIED_FAILED,
        STATE_VERIFIED_PARTIAL,
        STATE_VERIFIED_PASSED,
        interpret_receipt,
    )

    try:
        from openshard.verification.post_session import latest_for_entry

        post = latest_for_entry(entry, attestations or [])
        receipt = build_shard_receipt(entry, index=None, post_session_verification=post)
        truth = interpret_receipt(receipt)
    except Exception:
        return "none"
    if truth.integrity_mismatch:
        return "edited"
    return {
        STATE_VERIFIED_PASSED: "verified",
        STATE_VERIFIED_FAILED: "failed",
        STATE_VERIFIED_PARTIAL: "partial",
        STATE_AGENT_REPORTED_PASSED: "reported",
        STATE_AGENT_REPORTED_PARTIAL: "reported",
        STATE_AGENT_REPORTED_FAILED: "failed*",
        STATE_ATTEMPTED_UNVERIFIED: "unverified",
        STATE_NOT_RUN: "skipped",
        STATE_SKIPPED: "skipped",
    }.get(truth.state, "none")


def _shorten(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[: limit - 3].rstrip() + "..."
