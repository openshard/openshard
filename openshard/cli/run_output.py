
import click


def _render_repo_map(
    repo_map: dict,
    *,
    cache_hit: bool,
    cache_path_display: str,
) -> None:
    """Render a repo-map dict (the ``repo_map`` body) as a short human summary.

    Mirrors ``_render_repo_summary`` style (count + 3-sample truncation). Paths
    are already relative/sanitised by construction.
    """
    summary = repo_map.get("summary", {}) or {}
    click.echo("\nRepo map")

    stack: list[str] = []
    stack.extend(summary.get("languages", []) or [])
    stack.extend(summary.get("frameworks", []) or [])
    if stack:
        click.echo(f"  Stack: {', '.join(stack)}")

    managers = summary.get("package_managers", []) or []
    if managers:
        click.echo(f"  Package managers: {', '.join(managers)}")

    click.echo(
        f"  Files: {summary.get('file_count', 0)}  "
        f"Dirs: {summary.get('directory_count', 0)}"
    )

    important = repo_map.get("important_files", []) or []
    if important:
        n = len(important)
        sample = ", ".join(important[:3])
        suffix = f" + {n - 3} more" if n > 3 else ""
        click.echo(f"  Important: {n} files  ({sample}{suffix})")

    risky = repo_map.get("risky_areas", []) or []
    if risky:
        n = len(risky)
        sample = ", ".join(risky[:3])
        suffix = f" + {n - 3} more" if n > 3 else ""
        click.echo(f"  Risky: {n} areas  ({sample}{suffix})")

    test_commands = summary.get("test_commands", []) or []
    if test_commands:
        click.echo(f"  Tests: {', '.join(test_commands)}")

    state = "cache hit" if cache_hit else "rebuilt"
    click.echo(f"  Cache: {cache_path_display}  ({state})")

    warnings = repo_map.get("warnings", []) or []
    for warning in warnings:
        click.echo(f"  ! {warning}")


_MODEL_SHORT: dict[str, str] = {
    "deepseek/deepseek-v4.1-flash":    "DeepSeek V4.1 Flash",
    "deepseek/deepseek-v4-flash":      "DeepSeek V4 Flash",
    "deepseek/deepseek-v4-pro":        "DeepSeek V4 Pro",
    "z-ai/glm-5.1":                    "GLM-5.1",
    "anthropic/claude-sonnet-4.6":     "Sonnet 4.6",
    "anthropic/claude-opus-4.7":       "Opus 4.7",
    "moonshotai/kimi-k2.5":            "Kimi K2.5",
    "minimax/m2.7":                    "MiniMax M2.7",
}

_RATIONALE_SHORT: dict[str, str] = {
    "security-sensitive code requires careful reasoning": "security-sensitive",
    "UI or visual task routed to multimodal specialist":  "UI / visual",
    "multi-file or long-horizon task":                    "complex task",
    "low-risk boilerplate task":                          "boilerplate",
    "standard feature implementation":                    "standard coding",
    "read-only analysis":                                 "read-only analysis",
}

_PROFILE_LABEL: dict[str, str] = {
    "native_light": "Run",
    "native_deep": "Deep Run",
    "native_swarm": "Deep Run",
    "native": "OSN Run",
}

_PUBLIC_MODE_LABEL: dict[str, str] = {
    "ask":      "Ask",
    "run":      "Run",
    "deep-run": "Deep Run",
    "osn-run":  "OSN Run",
}


def _model_label(model: str) -> str:
    if model in _MODEL_SHORT:
        return _MODEL_SHORT[model]
    from openshard.history.shard_contract import display_model_name
    from openshard.models.display_names import display_name_for
    # display_model_name knows direct-provider ids (claude-opus-5-5) and only
    # then falls back to the slug formatter.
    return display_name_for(model, fallback=display_model_name(model))


def _profile_display_label(profile: str | None, is_readonly: bool = False) -> str:
    if is_readonly:
        return "Ask"
    if not profile:
        return "-"
    return _PROFILE_LABEL.get(profile, profile.replace("_", " ").title())


def _truncate_note(text: str, limit: int = 200) -> str:
    line = text.split("\n")[0]
    if len(line) <= limit:
        return line
    cut = line.rfind(" ", 0, limit)
    return line[:cut] + "..." if cut > 0 else line[:limit] + "..."


# ---------------------------------------------------------------------------
# Post-Run Stage Summary
# ---------------------------------------------------------------------------

def render_review_tldr_memo(findings: list, files: list) -> str:
    """Return a plain-English findings memo to display before the receipt. Pure, no I/O.

    Groups findings by severity (Critical → High → Medium → Low), caps each severity,
    groups repeated metadata findings into one line, then lists files created.
    """
    from openshard.history.shard_contract import (
        _FINDING_ICONS,
        _SEVERITY_ORDER,
        group_review_findings,
    )
    from openshard.history.shard_contract import (
        _UNICODE_OK as _UNIC,
    )

    if not findings:
        return ""

    visible, meta_group, hidden, raw_total = group_review_findings(findings)

    lines: list[str] = []

    visible_areas = len(visible) + (1 if meta_group else 0)
    if raw_total == visible_areas:
        lines.append(f"Found {visible_areas} {'issue' if visible_areas == 1 else 'issues'} worth addressing.")
    else:
        lines.append(
            f"Found {visible_areas} issue {'area' if visible_areas == 1 else 'areas'} worth addressing. "
            f"{raw_total} raw findings recorded."
        )

    by_severity: dict[str, list] = {}
    for f in visible:
        by_severity.setdefault(f.severity, []).append(f)

    rendered_sevs: set[str] = set()
    for sev in _SEVERITY_ORDER:
        group = by_severity.get(sev)
        if not group:
            continue
        lines.append("")
        lines.append(sev)
        rendered_sevs.add(sev)
        icon = _FINDING_ICONS.get(sev, "⚠" if _UNIC else "!")
        for f in group:
            lines.append(f"{icon}  {f.message}")

    if meta_group:
        if "Medium" not in rendered_sevs:
            lines.append("")
            lines.append("Medium")
        icon_m = _FINDING_ICONS.get("Medium", "~")
        lines.append(f"{icon_m}  {meta_group.message}")

    if hidden > 0:
        lines.append("")
        lines.append(f"+{hidden} more detailed findings available in /last --more")

    if files:
        lines.append("")
        lines.append("Files created")
        for f in files:
            path = getattr(f, "path", None) or (f if isinstance(f, str) else "")
            if path:
                lines.append(f"  {path}")

    return "\n".join(lines)


def render_review_fallback_memo(
    files: list,
    *,
    include_diagnostic: bool = False,
    is_evidence: bool = False,
) -> str:
    """Return a fallback review memo when no structured findings were captured. Pure, no I/O.

    When *is_evidence* is True the files are domain-discovered evidence
    (e.g. CI/CD, auth, docs) that were read, not generated report files.
    In that mode the memo uses "Files inspected" wording and never claims
    that review files were generated.

    When *is_evidence* is False (default) the files are assumed to be
    generated review report files produced during a write-allowed run.
    """
    if files:
        lines: list[str] = ["OpenShard completed the review."]
        lines.append("Structured findings were not captured for this run.")
        lines.append("")
        lines.append("Files inspected" if is_evidence else "Files created")
        for f in files:
            path = getattr(f, "path", None) or (f if isinstance(f, str) else "")
            if path:
                lines.append(f"  {path}")
        if not is_evidence:
            lines.append("")
            lines.append("Detailed findings are available in the generated review files.")
    else:
        lines = [
            "OpenShard completed the review, but no structured findings were captured for this run."
        ]
    return "\n".join(lines)


def _is_native_run(entry: dict) -> bool:
    """Whether *entry* was recorded by Openshard's own runner rather than an outside agent."""
    return entry.get("workflow") == "native" or entry.get("executor") == "native"
