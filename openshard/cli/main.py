import json
import os
import sys
import time
from pathlib import Path

import click

from openshard import __version__
from openshard.cli.capture_cmd import (
    capture_group,
)
from openshard.cli.demo_cmd import (
    demo,
    demo_run,
)
from openshard.cli.doctor_cmd import doctor
from openshard.cli.export_cmd import (
    _export_run_entry,
    export_failure_memory,
    export_interactions,
    export_runs,
    failure_memory_cmd,
    interactions_cmd,
)
from openshard.cli.feedback_cmd import (
    feedback_group,
    feedback_stats,
    memory_group,
    note_cmd,
)
from openshard.cli.grok_bot_cmd import grok_bot_group
from openshard.cli.hooks_cmd import hooks_group
from openshard.cli.run_entries import (
    load_latest_run as _load_latest_run,
)
from openshard.cli.run_entries import (
    load_run_entries as _load_run_entries,
)
from openshard.cli.run_output import (
    _PUBLIC_MODE_LABEL,
    _RATIONALE_SHORT,
    _model_label,
    _native_meta_from_entry,
    _profile_display_label,
    _render_native_inspection,
    _truncate_note,
)
from openshard.cli.run_output import (
    _build_model_line as _build_model_line,
)
from openshard.cli.run_output import (
    _render_repo_map as _render_repo_map,
)
from openshard.cli.run_output import (
    _render_repo_plan as _render_repo_plan,
)
from openshard.cli.run_output import (
    _render_repo_summary as _render_repo_summary,
)
from openshard.cli.sandbox_cmd import (
    apply_last,
    apply_receipts_cmd,
    candidates_last,
    checkpoints_cmd,
    diff_last,
    resume_last,
)
from openshard.cli.setup_cmd import connect_cmd, init, setup_cmd
from openshard.cli.shared import (
    _locate_history,
    _machine_envelope,
    _safe_output_display,
    _telemetry_command,
)
from openshard.cli.signing_cmd import signature_mode as _signature_mode
from openshard.cli.sync_cmd import sync_group
from openshard.cli.telemetry_cmd import _telemetry_emit, telemetry_group
from openshard.cli.wrap_cmd import wrap_group
from openshard.config.settings import (
    is_agent_environment,
    load_config,
    load_config_safe,
)
from openshard.history.run_cost import run_cost_usd
from openshard.planning.generator import PlanGenerator
from openshard.providers.base import ProviderAuthError, ProviderError, ProviderRateLimitError
from openshard.run.pipeline import (
    _LOG_PATH,
    RunPipeline,
)
from openshard.run.pipeline import (
    _log_run as _log_run,
)
from openshard.run.pipeline import (
    _run_verification as _run_verification,
)
from openshard.run.pipeline import (
    _run_verification_plan as _run_verification_plan,
)
from openshard.run.pipeline import (
    _write_files as _write_files,
)

_HELP_SECTIONS: list[tuple[str, tuple[str, ...]]] = [
    ("Getting Started", ("login", "connect", "setup", "doctor")),
    ("Receipts", ("last", "history", "usage", "report", "context", "learn", "insights", "guard", "control")),
    ("Diagnostics", ("env", "stats", "trust", "proof")),
    ("Integrations", ("mcp", "capture", "sync", "remote", "import", "ingest", "wrap", "adapters", "telemetry")),
    # Everything else (run, plan, models, roster, eval, packs, ...) falls
    # into "Advanced" below rather than needing to be named here.
]


class OpenShardRootGroup(click.Group):
    """Root Click group whose ``--help`` buckets commands into named sections.

    Purely presentational: command names, options, and behaviour are
    unchanged; this only changes how the flat command list is displayed.
    Any hidden command is skipped exactly as Click's default formatter would.
    """

    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        visible: dict[str, click.Command] = {}
        for name in self.list_commands(ctx):
            cmd = self.get_command(ctx, name)
            if cmd is None or cmd.hidden:
                continue
            visible[name] = cmd

        sectioned = {name for _, names in _HELP_SECTIONS for name in names}
        remaining = sorted(set(visible) - sectioned)
        sections = [*_HELP_SECTIONS, ("Advanced", tuple(remaining))]

        limit = formatter.width - 6 - max((len(n) for n in visible), default=0)
        for title, names in sections:
            rows = [
                (name, visible[name].get_short_help_str(limit))
                for name in names
                if name in visible
            ]
            if rows:
                with formatter.section(title):
                    formatter.write_dl(rows)


@click.group(cls=OpenShardRootGroup, invoke_without_command=True)
@click.version_option(version=__version__, prog_name="openshard")
@click.pass_context
def cli(ctx: click.Context):
    """Openshard records what AI coding agents changed and which checks passed."""
    if ctx.invoked_subcommand is None:
        from openshard.cli.ui.onboarding import _should_run_onboarding, run_onboarding_flow

        if _should_run_onboarding():
            run_onboarding_flow()

        from openshard.cli.ui.home import render_home

        render_home()


@cli.command()
@click.argument("task")
def plan(task: str):
    """Analyse TASK and produce a structured execution plan."""
    try:
        generator = PlanGenerator()
    except ValueError as exc:
        raise click.ClickException(str(exc))

    try:
        result = generator.generate(task)
    except ProviderAuthError:
        raise click.ClickException(
            "Authentication failed. Check that your provider API key is valid."
        )
    except ProviderRateLimitError:
        raise click.ClickException("Rate limit exceeded. Wait a moment then try again.")
    except ProviderError as exc:
        raise click.ClickException(f"API error: {exc}")

    click.echo(f"\nTask: {task}\n")
    click.echo(f"Summary: {result.summary}\n")
    for i, stage in enumerate(result.stages, 1):
        click.echo(f"Stage {i}: {stage.name} [{stage.tier}]")
        click.echo(f"  {stage.reasoning}")


@cli.command()
@click.argument("task")
@click.option("--write", is_flag=True, default=False, help="Write generated files to disk.")
@click.option("--verify", is_flag=True, default=False, help="Run verification after writing (requires --write).")
@click.option("--dry-run", is_flag=True, default=False, help="Preview files without writing.")
@click.option("--more", is_flag=True, default=False, help="Show file list, retry info, model names, and token breakdown.")
@click.option("--full", is_flag=True, default=False, help="Show all details: workspace, verification command, retry prompt, raw output.")
@click.option("--no-shrink", is_flag=True, default=False, hidden=True, help="Disable output shrinking for long results.")
@click.option(
    "--workflow",
    type=click.Choice(
        ["auto", "direct", "staged", "native", "opencode", "claude-code", "codex"],
        case_sensitive=False,
    ),
    default=None,
    help=(
        "Execution workflow: auto (default, policy-driven), direct (single-pass API call), "
        "staged (planning then implementation), native (native agent), "
        "opencode (OpenCode CLI)."
    ),
)
@click.option(
    "--profile",
    type=click.Choice(["native_light", "native_deep", "native_swarm"], case_sensitive=False),
    default=None,
    hidden=True,
    help="Execution profile: native_light (fast/simple), native_deep (thorough/complex), native_swarm (experimental, never auto-selected).",
)
@click.option(
    "--executor",
    type=click.Choice(["direct", "opencode"], case_sensitive=False),
    default=None,
    hidden=True,
    help="[DEPRECATED] Use --workflow instead. Execution backend: direct or opencode.",
)
@click.option(
    "--native-backend",
    "native_backend",
    type=click.Choice(["builtin", "deepagents"], case_sensitive=False),
    default=None,
    hidden=True,
    help="Native workflow backend (default: builtin). deepagents is experimental/stub only. Ignored for non-native workflows.",
)
@click.option(
    "--experimental-deepagents-run",
    "experimental_deepagents_run",
    is_flag=True,
    default=False,
    hidden=True,
    help="Invoke a minimal read-only DeepAgents agent as a proof step. Requires --native-backend deepagents. No write or shell tools are provided.",
)
@click.option(
    "--experimental-tier-dispatch",
    "experimental_tier_dispatch",
    is_flag=True,
    default=False,
    hidden=True,
    help="[Experimental] Resolve routing tier names to model IDs and use them during execution. Recorded in run log; shown at --more/--full.",
)
@click.option(
    "--native-loop",
    "native_loop",
    type=click.Choice(["experimental"], case_sensitive=False),
    default=None,
    hidden=True,
    help="Enable experimental bounded native loop. Requires --workflow native. Runs additional deterministic read-only tool steps before generation.",
)
@click.option("--plan", "plan_flag", is_flag=True, default=False, help="Show execution plan and prompt for approval before running.")
@click.option(
    "--approval",
    type=click.Choice(["auto", "smart", "ask"], case_sensitive=False),
    default=None,
    help="Override config approval_mode for this run: auto (silent), smart (prompt on risk), ask (always prompt).",
)
@click.option(
    "--provider",
    type=click.Choice(["openrouter", "anthropic", "openai"], case_sensitive=False),
    default=None,
    help="API provider: openrouter (default), anthropic (requires ANTHROPIC_API_KEY), or openai (requires OPENAI_API_KEY).",
)
@click.option("--history-scoring", "history_scoring", is_flag=True, default=False, hidden=True, help="Apply run-history bonuses/penalties to model scoring (opt-in).")
@click.option("--eval-scoring", "eval_scoring", is_flag=True, default=False, hidden=True, help="Apply eval-run bonuses/penalties to model scoring (opt-in).")
@click.option("--feedback-scoring", "feedback_scoring", is_flag=True, default=False, hidden=True, help="Apply developer-feedback bonuses/penalties to model scoring (opt-in).")
@click.option(
    "--model-policy",
    "model_policy",
    type=click.Choice(["auto", "cheapest-safe", "frontier-heavy", "open-source-only", "local-only", "custom"], case_sensitive=False),
    default=None,
    hidden=True,
    help="Model selection policy mode (metadata-only v1): auto, cheapest-safe, frontier-heavy, open-source-only, local-only, custom.",
)
@click.option(
    "--candidates",
    default=1,
    type=click.IntRange(1, 3),
    hidden=True,
    help="Run multiple native candidate agents and select the best verified result (1–3, native --write only).",
)
@click.option(
    "--shard",
    "shard_id",
    default=None,
    help=(
        "Attach this run as another attempt on an existing Shard, rather than "
        "starting a new one. Must reference a Shard ID from a previous run "
        "(see 'openshard shard attempts' or a prior receipt's Shard ID)."
    ),
)
@click.option(
    "--task-id",
    "task_id",
    default=None,
    help=(
        "Attach this run's receipt to an explicitly declared engineering "
        "task. Must be a task id from 'openshard task new' -- never guessed "
        "or inferred from the task prompt."
    ),
)
def run(task: str, write: bool, verify: bool, dry_run: bool, more: bool, full: bool, no_shrink: bool, workflow: str | None, profile: str | None, executor: str | None, native_backend: str | None, experimental_deepagents_run: bool, experimental_tier_dispatch: bool, native_loop: str | None, plan_flag: bool, approval: str | None, provider: str | None, history_scoring: bool, eval_scoring: bool, feedback_scoring: bool, model_policy: str | None, candidates: int, shard_id: str | None, task_id: str | None):
    """Execute TASK and return a structured result."""
    if native_loop is not None and workflow != "native":
        raise click.UsageError("--native-loop experimental requires --workflow native")
    from openshard.history.task_identity import is_task_id
    if task_id is not None and not is_task_id(task_id):
        raise click.UsageError(
            f"--task-id {task_id!r} is not a well-formed task id "
            "(expected 'task_' + UUIDv7 from 'openshard task new')."
        )
    try:
        config = load_config()
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        raise click.ClickException(str(exc))
    if config.get("output_mode") == "agent_json":
        click.echo("[openshard] agent mode: JSON output enabled", err=True)
    detail = "full" if full else ("more" if more else "default")
    pipeline = RunPipeline(
        config,
        write=write,
        verify=verify,
        dry_run=dry_run,
        no_shrink=no_shrink,
        workflow=workflow,
        profile=profile,
        executor=executor,
        plan_flag=plan_flag,
        approval=approval,
        provider=provider,
        history_scoring=history_scoring,
        eval_scoring=eval_scoring,
        feedback_scoring=feedback_scoring,
        detail=detail,
        native_backend=native_backend,
        experimental_deepagents_run=experimental_deepagents_run,
        experimental_tier_dispatch=experimental_tier_dispatch,
        native_loop=native_loop,
        model_policy=model_policy,
        candidates=candidates,
        shard_id=shard_id,
        task_id=task_id,
    )
    from openshard.history.run_attempt import UnknownShardError
    try:
        result = pipeline.run(task)
    except UnknownShardError as exc:
        raise click.UsageError(str(exc))
    if result.exit_code != 0:
        sys.exit(result.exit_code)


@cli.command("env")
def env_cmd() -> None:
    """Show a short environment summary: agent mode, output mode, and API key status."""
    _AGENT_VARS = (
        "OPENSHARD_AGENT",
        "CI",
        "GITHUB_ACTIONS",
        "GITLAB_CI",
    )

    # Determine which env var triggered agent mode (first match wins).
    triggered_by: str | None = None
    for _v in _AGENT_VARS:
        if os.environ.get(_v, ""):
            triggered_by = _v
            break

    agent_active = is_agent_environment()
    agent_label = "yes" if agent_active else "no"
    if agent_active and triggered_by:
        agent_display = f"{agent_label}   ({triggered_by}={os.environ.get(triggered_by, '')})"
    else:
        agent_display = agent_label

    try:
        config = load_config()
    except Exception:  # noqa: BLE001
        config = {}

    output_mode = config.get("output_mode", "human")

    # Determine API key source without revealing the value.
    _KEY_VARS = (
        ("OPENROUTER_API_KEY", "openrouter"),
        ("ANTHROPIC_API_KEY", "anthropic"),
        ("OPENAI_API_KEY", "openai"),
    )
    key_label = "not set"
    for _env_var, _provider_name in _KEY_VARS:
        _env_val = os.environ.get(_env_var, "")
        if _env_val:
            key_label = f"{_provider_name} (from env)"
            break
    else:
        # Check whether the config dict carries a key (injected from env by load_config).
        for _cfg_key, _provider_name in (
            ("openrouter_api_key", "openrouter"),
            ("anthropic_api_key", "anthropic"),
            ("openai_api_key", "openai"),
        ):
            if config.get(_cfg_key):
                key_label = f"{_provider_name} (from config)"
                break

    click.echo("Environment")
    click.echo(f"  Agent mode:    {agent_display}")
    click.echo(f"  Output mode:   {output_mode}")
    click.echo(f"  API key:       {key_label}")


@cli.command()
@click.argument("task")
def explain(task: str):
    """Explain how OpenShard would approach TASK and which model strengths apply."""
    try:
        generator = PlanGenerator()
    except ValueError as exc:
        raise click.ClickException(str(exc))

    try:
        result = generator.generate(task)
    except ProviderAuthError:
        raise click.ClickException(
            "Authentication failed. Check that your provider API key is valid."
        )
    except ProviderRateLimitError:
        raise click.ClickException("Rate limit exceeded. Wait a moment then try again.")
    except ProviderError as exc:
        raise click.ClickException(f"API error: {exc}")

    strong = [s for s in result.stages if s.tier == "strong"]
    medium = [s for s in result.stages if s.tier == "medium"]
    cheap  = [s for s in result.stages if s.tier == "cheap"]

    click.echo(f"\nTask: {task}\n")
    click.echo(f"Summary: {result.summary}\n")

    if strong:
        click.echo("Hard parts (strong model):")
        for s in strong:
            click.echo(f"  - {s.name}: {s.reasoning}")
        click.echo("")

    if medium:
        click.echo("Standard parts:")
        for s in medium:
            click.echo(f"  - {s.name}: {s.reasoning}")
        click.echo("")

    if cheap:
        click.echo("Low-risk parts (cheap model):")
        for s in cheap:
            click.echo(f"  - {s.name}: {s.reasoning}")
        click.echo("")

    click.echo("Retry / fix:")
    if strong:
        click.echo("  Complex task - fixer would benefit from a stronger model.")
    else:
        click.echo("  Straightforward task - default fixer model should be sufficient.")


@cli.group(invoke_without_command=True)
@click.pass_context
def profiles(ctx: click.Context):
    """Profile management commands."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@profiles.command("stats")
def profiles_stats():
    """Show per-profile performance stats from run history."""
    from openshard.history.metrics import compute_profile_stats, load_runs

    runs = load_runs()
    if not runs:
        log_path = Path.cwd() / _LOG_PATH
        if not log_path.exists():
            click.echo("No run history found. Run 'openshard run' to get started.")
        else:
            click.echo("No runs recorded yet.")
        return

    stats = compute_profile_stats(runs)
    profiled_runs = sum(s["runs_count"] for s in stats.values())

    click.echo(f"[profile stats]  {profiled_runs} run{'s' if profiled_runs != 1 else ''} with profile data\n")

    col = 16
    header = f"  {'profile':<{col}}  {'runs':>5}  {'avg cost':>9}  {'avg dur':>8}  {'pass rate':>9}  {'retry':>6}"
    click.echo(header)
    click.echo("  " + "-" * (len(header) - 2))

    for profile, s in stats.items():
        n = s["runs_count"]
        avg_cost = f"${s['avg_cost']:.4f}" if s["avg_cost"] is not None else "-"
        avg_dur = f"{s['avg_duration']:.1f}s" if s["avg_duration"] is not None else "-"
        pass_rate = f"{s['verification_pass_rate']:.0%}" if s["verification_pass_rate"] is not None else "-"
        retry = f"{s['retry_rate']:.0%}" if s["retry_rate"] is not None else "-"
        click.echo(f"  {profile:<{col}}  {n:>5}  {avg_cost:>9}  {avg_dur:>8}  {pass_rate:>9}  {retry:>6}")


@cli.group(invoke_without_command=True)
@click.pass_context
def skills(ctx: click.Context):
    """Skills management commands."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@skills.command("list")
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable Skill identity and integrity metadata.")
def skills_list(as_json: bool):
    """List all skills discovered in the current repository."""
    from openshard.skills.discovery import discover_skills

    skills_ = discover_skills(Path.cwd())
    if as_json:
        import json as _json

        click.echo(_json.dumps([
            {
                "slug": s.slug,
                "name": s.name,
                "description": s.description,
                "category": s.category,
                "source": s.source,
                "scope": s.scope,
                "version": s.version,
                "digest": s.digest,
            }
            for s in skills_
        ], sort_keys=True))
        return

    if not skills_:
        click.echo("No skills found. Add skill definitions to .openshard/skills/*/SKILL.md")
        return

    col_slug = 28
    col_name = 36
    for s in skills_:
        slug = s.slug if len(s.slug) <= col_slug else s.slug[: col_slug - 1] + "..."
        name = s.name if len(s.name) <= col_name else s.name[: col_name - 1] + "..."
        click.echo(f"  {slug:<{col_slug}}  {name:<{col_name}}  {s.category}")


@skills.command("stats")
def skills_stats():
    """Show per-skill performance stats from run history."""
    from openshard.history.metrics import compute_skill_stats, load_runs

    runs = load_runs()
    if not runs:
        log_path = Path.cwd() / _LOG_PATH
        if not log_path.exists():
            click.echo("No run history found. Run 'openshard run' to get started.")
        else:
            click.echo("No runs recorded yet.")
        return

    stats = compute_skill_stats(runs)
    if not stats:
        click.echo("No skill data in run history.")
        return

    skill_runs = sum(s["runs_count"] for s in stats.values())
    click.echo(f"[skill stats]  {len(stats)} skill{'s' if len(stats) != 1 else ''}  (from {skill_runs} skill-matched run{'s' if skill_runs != 1 else ''})\n")

    col = 28
    header = f"  {'skill':<{col}}  {'runs':>5}  {'avg cost':>9}  {'avg dur':>8}  {'pass rate':>9}  {'retry':>6}"
    click.echo(header)
    click.echo("  " + "-" * (len(header) - 2))

    for slug, s in stats.items():
        n = s["runs_count"]
        avg_cost = f"${s['avg_cost']:.4f}" if s["avg_cost"] is not None else "-"
        avg_dur = f"{s['avg_duration']:.1f}s" if s["avg_duration"] is not None else "-"
        pass_rate = f"{s['verification_pass_rate']:.0%}" if s["verification_pass_rate"] is not None else "-"
        retry = f"{s['retry_rate']:.0%}" if s["retry_rate"] is not None else "-"
        label = slug if len(slug) <= col else slug[: col - 1] + "..."
        click.echo(f"  {label:<{col}}  {n:>5}  {avg_cost:>9}  {avg_dur:>8}  {pass_rate:>9}  {retry:>6}")


@cli.group(invoke_without_command=True)
@click.pass_context
def advisory(ctx: click.Context):
    """Executor advisory ranking commands (does not change routing defaults)."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@advisory.command("rank")
@click.option("--task", required=True, help="Task description to rank executors for.")
@click.option(
    "--risk",
    type=click.Choice(["low", "medium", "high"], case_sensitive=False),
    default="low",
    show_default=True,
    help="Risk level hint.",
)
@click.option(
    "--category",
    default="standard",
    show_default=True,
    help="Task category (security, complex, boilerplate, visual, standard).",
)
@click.option(
    "--opencode-preference",
    "opencode_preference",
    is_flag=True,
    default=False,
    help="Signal that OpenCode is preferred when available.",
)
def advisory_rank(
    task: str,
    risk: str,
    category: str,
    opencode_preference: bool,
) -> None:
    """Rank executor paths for a task. Advisory only — does not change execution defaults."""
    from openshard.execution.opencode_adapter import detect_opencode
    from openshard.routing.engine import is_readonly_task
    from openshard.routing.executor_advisory import rank_executors, render_executor_advisory

    availability = detect_opencode()
    read_only = is_readonly_task(task)

    result = rank_executors(
        task,
        category=category,
        risk_level=risk,
        read_only=read_only,
        opencode_available=availability.available,
        opencode_preference=opencode_preference,
        risky_paths=[],
    )

    for line in render_executor_advisory(result):
        click.echo(line)


@cli.command()
def report():
    """Display a summary report of recent executions."""
    log_path = Path.cwd() / _LOG_PATH

    if not log_path.exists():
        click.echo("No run history found. Run 'openshard run' to get started.")
        return

    from openshard.history.metrics import load_summary_runs

    entries = load_summary_runs(log_path)
    if not entries:
        click.echo("No runs recorded yet.")
        return

    total         = len(entries)
    verify_passed = sum(1 for e in entries if e.get("verification_passed") is True)
    verify_failed = sum(1 for e in entries if e.get("verification_passed") is False)
    retry_count   = sum(1 for e in entries if e.get("retry_triggered") is True)
    durations     = [e["duration_seconds"] for e in entries if "duration_seconds" in e]
    avg_duration  = sum(durations) / len(durations) if durations else 0.0
    total_tokens  = sum(e.get("total_tokens", 0) for e in entries)
    costs = [c for c in (run_cost_usd(e) for e in entries) if c is not None]
    total_cost    = sum(costs) if costs else None
    avg_cost      = sum(costs) / len(costs) if costs else None

    click.echo("\n[report]")
    click.echo(f"  total runs:             {total}")
    click.echo(f"  successful verifications: {verify_passed}")
    click.echo(f"  failed verifications:   {verify_failed}")
    click.echo(f"  retries triggered:      {retry_count}")
    click.echo(f"  average duration:       {avg_duration:.1f}s")
    click.echo(f"  total tokens:           {total_tokens}")
    click.echo(f"  total cost:             {'$' + f'{total_cost:.4f}' if total_cost is not None else '-'}")
    click.echo(f"  average cost per run:   {'$' + f'{avg_cost:.4f}' if avg_cost is not None else '-'}")

    from openshard.history.metrics import compute_profile_stats, compute_skill_stats
    _profile_stats = compute_profile_stats(entries)
    _profiled = sum(s["runs_count"] for s in _profile_stats.values())
    if _profiled > 0:
        click.echo("\n  profiles:")
        for _pname, _ps in _profile_stats.items():
            _n = _ps["runs_count"]
            _pc = f"${_ps['avg_cost']:.4f}" if _ps["avg_cost"] is not None else "-"
            _pd = f"{_ps['avg_duration']:.1f}s" if _ps["avg_duration"] is not None else "-"
            _pp = f"{_ps['verification_pass_rate']:.0%}" if _ps["verification_pass_rate"] is not None else "-"
            _pr = f"{_ps['retry_rate']:.0%}" if _ps["retry_rate"] is not None else "-"
            _run_label = "run" if _n == 1 else "runs"
            click.echo(f"    {_pname:<14}  {_n} {_run_label}  pass: {_pp}  retry: {_pr}  {_pc}  {_pd}")

    _skill_stats = compute_skill_stats(entries)
    if _skill_stats:
        click.echo("\n  skills (top 5):")
        for _slug, _ss in list(_skill_stats.items())[:5]:
            _sn = _ss["runs_count"]
            _sc = f"${_ss['avg_cost']:.4f}" if _ss["avg_cost"] is not None else "-"
            _sd = f"{_ss['avg_duration']:.1f}s" if _ss["avg_duration"] is not None else "-"
            _sp = f"{_ss['verification_pass_rate']:.0%}" if _ss["verification_pass_rate"] is not None else "-"
            _sr = f"{_ss['retry_rate']:.0%}" if _ss["retry_rate"] is not None else "-"
            _run_label = "run" if _sn == 1 else "runs"
            click.echo(f"    {_slug:<24}  {_sn} {_run_label}  pass: {_sp}  retry: {_sr}  {_sc}  {_sd}")

    click.echo("\n  recent runs:")
    for entry in entries[-5:][::-1]:
        ts = entry.get("timestamp", "")
        ts = ts.rstrip("Z").replace("T", " ").split(".")[0]
        task  = entry.get("task", "")[:50]
        model = entry.get("execution_model", "")
        retry = "yes" if entry.get("retry_triggered") else "no"
        vp    = entry.get("verification_passed")
        vstr  = "passed" if vp is True else ("failed" if vp is False else "-")
        click.echo(f"  {ts}  {task}")
        click.echo(f"    model: {model}  retry: {retry}  verify: {vstr}")

def _compute_metrics(entries: list[dict]) -> dict:
    from collections import Counter

    costs = [c for c in (run_cost_usd(e) for e in entries) if c is not None]
    total_cost = sum(costs) if costs else None
    avg_cost = total_cost / len(costs) if costs else None  # type: ignore[operator]  # total_cost is float when costs is non-empty; guarded by same condition

    durations = [e["duration_seconds"] for e in entries if "duration_seconds" in e]
    avg_duration = sum(durations) / len(durations) if durations else 0.0

    models = Counter(e["execution_model"] for e in entries if e.get("execution_model"))
    categories = Counter(e["routing_category"] for e in entries if e.get("routing_category"))

    v_passed = sum(1 for e in entries if e.get("verification_passed") is True)
    v_failed = sum(1 for e in entries if e.get("verification_passed") is False)
    v_unknown = len(entries) - v_passed - v_failed

    timestamps = [e["timestamp"] for e in entries if e.get("timestamp")]
    most_recent = max(timestamps) if timestamps else None
    if most_recent:
        most_recent = most_recent.rstrip("Z").replace("T", " ").split(".")[0] + " UTC"

    return {
        "total_runs": len(entries),
        "total_cost": total_cost,
        "avg_cost": avg_cost,
        "avg_duration": avg_duration,
        "most_recent": most_recent,
        "models": dict(models.most_common()),
        "categories": dict(categories.most_common()),
        "verification": {"passed": v_passed, "failed": v_failed, "unknown": v_unknown},
    }


@cli.command()
def metrics():
    """Show aggregated metrics from run history."""
    log_path = Path.cwd() / _LOG_PATH

    if not log_path.exists():
        click.echo("No run history found. Run 'openshard run' to get started.")
        return

    from openshard.history.metrics import load_summary_runs

    entries = load_summary_runs(log_path)
    if not entries:
        click.echo("No runs recorded yet.")
        return

    m = _compute_metrics(entries)

    def _cost(v: float | None) -> str:
        return f"${v:.4f}" if v is not None else "-"

    click.echo("\n[metrics]")
    click.echo(f"  runs:             {m['total_runs']}")
    click.echo(f"  total cost:       {_cost(m['total_cost'])}")
    click.echo(f"  avg cost/run:     {_cost(m['avg_cost'])}")
    click.echo(f"  avg duration:     {m['avg_duration']:.1f}s")
    click.echo(f"  most recent:      {m['most_recent'] or '-'}")

    if m["models"]:
        click.echo("\n  models")
        for model_id, count in m["models"].items():
            label = _model_label(model_id)
            click.echo(f"    {label:<26} {count}")

    if m["categories"]:
        click.echo("\n  categories")
        for cat, count in m["categories"].items():
            click.echo(f"    {cat:<26} {count}")

    v = m["verification"]
    click.echo("\n  verification")
    click.echo(f"    passed           {v['passed']}")
    click.echo(f"    failed           {v['failed']}")
    click.echo(f"    not attempted    {v['unknown']}")


def _render_log_entry(
    entry: dict, detail: str, index: int | None = None, *, post_session_verification: dict | None = None,
    usage_attestations: list[dict] | None = None, signature: str | None = None,
) -> None:
    """Render a stored run log entry at the requested detail level.

    *post_session_verification* is the latest ``openshard verify`` attestation
    for the entry; the receipt rows and the proof line read it so the human
    view never says less than ``last --json``.
    """
    ts = entry.get("timestamp", "").rstrip("Z").replace("T", " ").split(".")[0]
    task = entry.get("task", "")
    summary = entry.get("summary", "")
    stage_runs_data: list[dict] = entry.get("stage_runs", [])
    routing_model: str = entry.get("routing_model", "")
    routing_rationale: str = entry.get("routing_rationale", "")
    files_detail: list[dict] = entry.get("files_detail", [])
    # `openshard note` stores dicts in the same list; those have their own section below.
    notes = [n for n in entry.get("notes") or [] if isinstance(n, str)]

    click.echo(f"\nTask: {task}")
    if ts:
        click.echo(f"At: {ts} UTC")
    _stored_findings = entry.get("findings") or []
    if _stored_findings:
        from openshard.cli.run_output import render_review_tldr_memo
        from openshard.history.shard_contract import ShardFinding
        _sf_list = [
            ShardFinding(severity=f.get("severity", "Note"), message=f.get("message", ""))
            for f in _stored_findings
            if isinstance(f, dict)
        ]
        _review_files = [fd.get("path", "") for fd in files_detail if fd.get("path")]
        click.echo("\nReview complete")
        click.echo(render_review_tldr_memo(_sf_list, _review_files))
    elif entry.get("is_review_task") or (
        entry.get("review_domain") and entry.get("review_domain") not in ("generic_review", "terraform_iac")
    ):
        from openshard.cli.run_output import render_review_fallback_memo
        from openshard.review.domain_files import no_files_message
        _review_files = [fd.get("path", "") for fd in files_detail if fd.get("path")]
        _domain_files_log = entry.get("domain_files") or []
        # Prefer domain-discovered evidence files over the changed-files list.
        # Changed files are always empty for read-only reviews; domain_files
        # contains the files that were actually inspected for the review domain.
        _evidence_files = _domain_files_log or _review_files
        click.echo("\nReview complete")
        if not _evidence_files:
            _no_msg = no_files_message(entry.get("review_domain", ""))
            if _no_msg:
                click.echo(_no_msg)
            else:
                click.echo(render_review_fallback_memo(
                    [],
                    include_diagnostic=(detail in ("more", "full")),
                ))
        else:
            click.echo(render_review_fallback_memo(
                _evidence_files,
                include_diagnostic=(detail in ("more", "full")),
                is_evidence=True,
            ))
    else:
        from openshard.cli.visibility import echo_outcome
        echo_outcome(entry, summary)

    # Model line — only in default mode; receipt shows model in --more / --full.
    # Prefer routing_selected_model (scored routing) over routing_model (keyword
    # routing) so the displayed model matches what the receipt shows.
    _is_ro = routing_rationale == "read-only analysis"
    _routing_selected: str = entry.get("routing_selected_model", "")
    if detail == "default":
        if stage_runs_data:
            seen: dict[str, list[str]] = {}
            for sr in stage_runs_data:
                lbl = _model_label(sr["model"])
                stype = "analysis" if (_is_ro and sr["stage_type"] == "implementation") else sr["stage_type"]
                seen.setdefault(lbl, []).append(stype)
            parts = [f"{lbl} ({' + '.join(types)})" for lbl, types in seen.items()]
            prefix = "Model" if len(seen) == 1 else "Models"
            click.echo(f"\n{prefix}: {', '.join(parts)}")
        elif _routing_selected or routing_model:
            _display_model = _routing_selected or routing_model
            from openshard.history.shard_contract import (
                display_model_name as _sc_display_model_name,
            )
            lbl = _sc_display_model_name(_display_model)
            if _routing_selected and _routing_selected != routing_model:
                # Scored routing overrode the keyword pick — mirror receipt format.
                click.echo(f"\nModel: Auto → {lbl}")
            else:
                reason = _RATIONALE_SHORT.get(routing_rationale, "")
                suffix = f" ({reason})" if reason else ""
                click.echo(f"\nModel: {lbl}{suffix}")
        # Always-visible routing truth: state plainly that per-role planner/
        # executor/validator selection was advisory, so the default view can
        # never imply three models ran when one did.
        from openshard.history.routing_truth import (
            build_routing_truth as _brt,
        )
        from openshard.history.routing_truth import (
            render_routing_truth_lines as _rrtl,
        )
        for _rt_line in _rrtl(_brt(entry), "default"):
            click.echo(_rt_line)
        _df_compact = entry.get("developer_feedback")
        if _df_compact:
            click.echo(f"Feedback: {_df_compact.get('outcome', '')}")

    # Shard receipt (--more / --full) — shown near top before diagnostic blocks
    if detail != "default":
        from openshard.history.receipt_render import (
            render_compact_shard_receipt,
            render_full_shard_receipt,
            with_signature_row,
        )
        from openshard.history.shard_contract import build_shard_receipt
        _shard = build_shard_receipt(
            entry, index, post_session_verification=post_session_verification,
            usage_attestations=usage_attestations,
        )
        click.echo("")
        click.echo(with_signature_row(render_compact_shard_receipt(_shard), signature))
        click.echo("")
        click.echo(render_full_shard_receipt(_shard, detail=detail))
        from openshard.history.routing_truth import (
            build_routing_truth as _brt,
        )
        from openshard.history.routing_truth import (
            render_routing_truth_lines as _rrtl,
        )
        _rt_lines = _rrtl(_brt(entry), detail)
        if _rt_lines:
            click.echo("")
            for _rt_line in _rt_lines:
                click.echo(_rt_line)

    # Proof summary (--more only) - compact OSN proof presence check
    if detail == "more":
        from openshard.cli.run_output import _print_proof_summary
        _proof_nm = _native_meta_from_entry(entry)
        if _proof_nm is not None:
            _print_proof_summary(_proof_nm)

    if detail == "full" and stage_runs_data:
        click.echo("\nStages")
        for sr in stage_runs_data:
            cost_s = f"${sr['cost']:.4f}" if sr.get("cost") is not None else "-"
            _stage_label = "Analysis" if (_is_ro and sr['stage_type'] == "implementation") else sr['stage_type'].capitalize()
            click.echo(f"  {_stage_label} ({_model_label(sr['model'])}): {sr['duration']:.1f}s, {cost_s}")

    if detail == "full" and _is_ro:
        click.echo("\nTask type")
        click.echo("  Read-only analysis")
        click.echo("  Reason: The prompt asks a question, so file changes are blocked.")

    if detail == "full" and "routing_category" in entry:
        click.echo("\n  Routing")
        click.echo(f"    Category: {entry['routing_category']}")
        if entry.get("routing_used_fallback"):
            click.echo("    Initial candidate: fallback (keyword routing)")
        elif entry.get("routing_selected_model"):
            _prov = entry.get("routing_selected_provider")
            _prov_suffix = f" ({_prov})" if _prov else ""
            click.echo(f"    Initial candidate: {_model_label(entry['routing_selected_model'])}{_prov_suffix}")
        _tdr_check = entry.get("tier_dispatch_receipt")
        if _tdr_check and _tdr_check.get("enabled") and _tdr_check.get("applied"):
            click.echo("    Note: tier dispatch changed the work model shown below.")
        if entry.get("routing_feedback_scoring_used"):
            _fb_adjs = entry.get("routing_feedback_adjustments") or {}
            _fb_rsns = entry.get("routing_feedback_reasons") or {}
            if _fb_adjs:
                click.echo("    Feedback scoring:")
                for _fm, _fa in _fb_adjs.items():
                    _rsn = _fb_rsns.get(_fm, "")
                    _rsn_str = f" ({_rsn})" if _rsn else ""
                    click.echo(f"      {_model_label(_fm)}: {_fa:+.2f}{_rsn_str}")
            else:
                click.echo("    Feedback scoring: enabled (no adjustment)")

    if detail == "full" and entry.get("execution_profile"):
        _profile = entry["execution_profile"]
        _reason = entry.get("execution_profile_reason", "")
        click.echo("  Execution")
        _is_ro = entry.get("routing_rationale") == "read-only analysis"
        click.echo(f"    Mode: {_profile_display_label(_profile, is_readonly=_is_ro)}")
        if _reason:
            click.echo(f"    Reason: {_reason}")

    if detail == "full" and "form_factor" in entry:
        _ff = entry["form_factor"]
        _ff_pub = _PUBLIC_MODE_LABEL.get(_ff["public_mode"], _ff["public_mode"].title())
        click.echo("\n  Form factor")
        click.echo(f"    Public mode:  {_ff_pub}")
        click.echo(f"    Internal:     {_ff['internal_form_factor']}")
        click.echo(f"    Reason:       {_ff['reason']}")
        click.echo(f"    Confidence:   {_ff['confidence']}")
        click.echo(f"    Risk:         {_ff['risk_level']}")
        if _ff.get("context_quality"):
            click.echo(f"    Context:      {_ff['context_quality']}")
        for _w in _ff.get("warnings", []):
            click.echo(f"    Warning:      {_w}")

    if detail == "full" and "verification_plan" in entry:
        _vp_raw = entry["verification_plan"]
        # Native runs store verification_plan as {"commands": [...]} (asdict of VerificationPlan).
        # Non-native runs store it as a plain list of command dicts.
        if isinstance(_vp_raw, dict):
            _vp_cmds = _vp_raw.get("commands") or []
        elif isinstance(_vp_raw, list):
            _vp_cmds = _vp_raw
        else:
            _vp_cmds = []
        for _vc in _vp_cmds:
            if not isinstance(_vc, dict):
                continue
            _argv_str = " ".join(_vc.get("argv") or [])
            click.echo("  Verification")
            click.echo(f"    Name:    {_vc.get('name', '')}")
            click.echo(f"    Safety:  {_vc.get('safety', '')}")
            click.echo(f"    Source:  {_vc.get('source', '')}")
            click.echo(f"    Command: {_argv_str}")

    fc = entry.get("files_created", 0)
    fu = entry.get("files_updated", 0)
    fd = entry.get("files_deleted", 0)
    if fc or fu or fd:
        counts = ", ".join(p for p in [
            f"{fc} created" if fc else "",
            f"{fu} updated" if fu else "",
            f"{fd} deleted" if fd else "",
        ] if p)
        click.echo(f"\nFiles: {counts}")
        if detail == "full":
            for f in files_detail:
                desc = f" - {f['summary']}" if f.get("summary") else ""
                click.echo(f"  {f['path']}{desc}")

    if detail == "full" and notes:
        _notes = [_truncate_note(n) for n in notes if n][:3]
        if _notes:
            click.echo("\nNotes")
            for note in _notes:
                click.echo(f"  {note}")

    _feedback = entry.get("feedback")
    if detail in ("more", "full") and _feedback:
        click.echo("\nDeveloper feedback")
        _action = _feedback.get("action")
        _reason = _feedback.get("correction_reason")
        _rating = _feedback.get("rating") or ""
        _fb_note = _feedback.get("note", "")
        if _action:
            click.echo(f"  Action: {_action}")
        if _reason:
            click.echo(f"  Reason: {_reason}")
        if _rating:
            click.echo(f"  Rating: {_rating}")
        if _fb_note:
            click.echo(f"  Note: {_fb_note}")

    # Feedback Signals v0 (--more / --full)
    if detail in ("more", "full") and index is not None:
        from openshard.history.feedback import load_feedback_for_shard
        from openshard.history.shard_contract import _make_shard_id
        _shard_id = _make_shard_id(entry.get("timestamp", ""), index)
        _fb_signals = load_feedback_for_shard(_shard_id)
        if _fb_signals:
            _fb = _fb_signals[-1]
            click.echo("\nFEEDBACK")
            click.echo(f"{'Outcome':<12}{_fb.outcome}")
            if _fb.note:
                click.echo(f"{'Note':<12}{_fb.note}")

    # Developer feedback v1 (in-entry, --more / --full)
    _dev_feedback = entry.get("developer_feedback")
    if detail in ("more", "full") and _dev_feedback:
        click.echo("\n  FEEDBACK")
        click.echo(f"  {'Outcome':<12}{_dev_feedback.get('outcome', '')}")
        if _dev_feedback.get("edited"):
            click.echo(f"  {'Edited':<12}yes")
        if _dev_feedback.get("manual_fix_required"):
            click.echo(f"  {'Manual fix':<12}yes")
        if _dev_feedback.get("ci_passed"):
            click.echo(f"  {'CI':<12}passed")
        elif _dev_feedback.get("ci_failed"):
            click.echo(f"  {'CI':<12}failed")
        if _dev_feedback.get("pr_created"):
            click.echo(f"  {'PR':<12}created")
        if _dev_feedback.get("pr_merged"):
            click.echo(f"  {'PR':<12}merged")
        if _dev_feedback.get("reason"):
            click.echo(f"  {'Reason':<12}{_dev_feedback['reason']}")
        if _dev_feedback.get("note"):
            click.echo(f"  {'Note':<12}{_dev_feedback['note']}")

    # User notes (--more / --full)
    _user_notes = [n for n in entry.get("notes", []) if isinstance(n, dict)]
    if detail in ("more", "full") and _user_notes:
        click.echo("\n  NOTES")
        for _un in _user_notes:
            _un_text = _un.get("text", "")
            _un_at = _un.get("recorded_at", "")
            click.echo(f"  {_un_text}")
            if _un_at:
                click.echo(f"  {'recorded':<12}{_un_at}")

    if detail == "full":
        full_model = entry.get("execution_model", "")
        if full_model and not stage_runs_data and not routing_model:
            click.echo(f"\nModel: {full_model}")
        pt = entry.get("prompt_tokens", 0)
        ct = entry.get("completion_tokens", 0)
        tt = entry.get("total_tokens", 0)
        if tt:
            click.echo(f"Tokens: {pt} prompt / {ct} completion / {tt} total")
        if entry.get("retry_triggered"):
            click.echo("Retried: yes")
        vp = entry.get("verification_passed")
        if vp is not None:
            click.echo(f"Verification: {'passed' if vp else 'failed'}")
        ws = entry.get("workspace_path")
        if ws:
            click.echo(f"Workspace: {ws}")

    if detail == "full":
        _render_native_inspection(entry, detail)

    # Tier dispatch for non-native runs (native gets it inside _render_native_inspection)
    if detail == "full" and entry.get("workflow") != "native":
        _tdr = entry.get("tier_dispatch_receipt")
        _vpol = entry.get("validator_policy")
        if _tdr and _tdr.get("enabled"):
            from openshard.cli.run_output import _render_tier_dispatch_block
            _init_model = entry.get("routing_selected_model")
            _vr = entry.get("validator_result")
            _is_direct_ask = _is_ro and not any(
                sr.get("stage_type") == "planning"
                for sr in (entry.get("stage_runs") or [])
            )
            for line in _render_tier_dispatch_block(_tdr, detail, initial_model=_init_model, validator_result=_vr, validator_policy=_vpol, is_ask=_is_direct_ask):
                click.echo(line)
        elif _vpol and not _vpol.get("run"):
            click.echo(f"\nValidator: skipped — {_vpol.get('reason', '')}")

    duration = entry.get("duration_seconds", 0)
    cost = run_cost_usd(entry)
    cost_str = f"${cost:.4f}" if cost is not None else "-"

    # Compact RECEIPT — default view only, appears before Time/Cost footer
    if detail == "default":
        from openshard.history import receipt_render as _rr
        from openshard.history.shard_contract import build_shard_receipt
        _shard = build_shard_receipt(
            entry, index, post_session_verification=post_session_verification,
            usage_attestations=usage_attestations,
        )
        click.echo("")
        click.echo(_rr.with_signature_row(_rr.render_compact_shard_receipt(_shard), signature))
    from openshard.cli.receipt_card import echo_proof_line

    echo_proof_line(entry, _shard, post_session_verification)

    click.echo(f"\nTime: {duration:.1f}s   Cost: {cost_str}")

    # Baseline comparison and cost section (after Time/Cost footer)
    if detail == "default":
        _nm = _native_meta_from_entry(entry)
        if _nm is not None:
            from openshard.cost.baseline import format_baseline_line
            _pt = entry.get("prompt_tokens") or 0
            _ct = entry.get("completion_tokens") or 0
            _bl = format_baseline_line(_pt, _ct, actual_cost=cost)
            if _bl is not None:
                click.echo(_bl)
    elif detail == "more":
        from openshard.cost.baseline import (
            compute_baseline_comparison,
            format_concise_comparison_lines,
        )
        _pt = entry.get("prompt_tokens") or 0
        _ct = entry.get("completion_tokens") or 0
        _cmp = compute_baseline_comparison(_pt, _ct, actual_cost=cost)
        if _cmp is not None:
            click.echo("\nCOST COMPARISON")
            click.echo(f"  OpenShard selected: {_shard.model_display}")
            click.echo(f"  Run cost: ${_cmp['actual_cost_usd']:.4f}")
            _rows = format_concise_comparison_lines(_pt, _ct, _cmp["actual_cost_usd"])
            if _rows:
                click.echo("")
                click.echo("  Estimated same-token baseline:")
                for _row in _rows:
                    click.echo(_row)
            click.echo("")
            click.echo("  Method: same-token API price estimate. Real single-model cost may differ.")
    elif detail == "full":
        from openshard.cost.baseline import (
            compute_baseline_comparison,
            format_full_comparison_lines,
        )
        _pt = entry.get("prompt_tokens") or 0
        _ct = entry.get("completion_tokens") or 0
        _cmp = compute_baseline_comparison(_pt, _ct, actual_cost=cost)
        if _cmp is not None:
            click.echo("\nCost comparison")
            click.echo(f"  OpenShard: ${_cmp['actual_cost_usd']:.4f}")
            _rows = format_full_comparison_lines(_pt, _ct, _cmp["actual_cost_usd"])
            if _rows:
                click.echo("")
                click.echo("  Compared with")
                for _row in _rows:
                    click.echo(_row)
            click.echo("")
            click.echo("  Method: same-token API price estimate. Real single-model cost may differ.")


@cli.command()
@click.option("--more", is_flag=True, default=False, help="Show file list, model names, and token breakdown.")
@click.option("--full", is_flag=True, default=False, help="Show all stored details including verification and workspace.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
@_telemetry_command("last")
def last(more: bool, full: bool, as_json: bool):
    """Show the latest receipt for this repository.

    Works from the repository root or any subdirectory. Only a check that
    capture already scheduled for this Receipt is started, and nothing is guessed: unknown model/cost/tokens render as unknown or not
    recorded, and costs are always labelled as estimates. The default is the
    same short card as the dashboard; --more and --full show the rest.
    """
    from openshard.cli.visibility import no_history_lines, repo_note_lines
    from openshard.remote.witness import witness_for_entry, witness_line  # never stored

    loc = _locate_history()
    log_path = loc.runs_path

    if as_json:
        from openshard.history.shard_contract import build_shard_receipt

        latest = _load_latest_run(log_path)
        if latest is None:
            click.echo(json.dumps(
                _machine_envelope("last", "not_found", run=None, repo=loc.to_dict()), indent=2,
            ))
            return
        index, entry = latest
        # Verification v2: the latest ``openshard verify`` attestation
        # (sidecar, OpenShard-executed); None when never re-verified. It is
        # carried on the receipt so trust, proof and quality all read it.
        _post = _post_session_verification_for(entry, log_path)
        _usage_atts = _usage_attestations_for(entry, log_path)
        receipt = build_shard_receipt(
            entry, index=index, post_session_verification=_post, usage_attestations=_usage_atts,
        )
        from openshard.history import receipt_verify as _rv
        from openshard.history.proof_contract import build_shard_proof_contract
        from openshard.history.shard_quality import build_shard_quality_summary
        from openshard.history.trust_score import evaluate_trust_score
        from openshard.history.verification_truth import interpret_receipt
        from openshard.history.verification_view import build_verification_view

        _ts = evaluate_trust_score(
            entry, receipt,
            interaction_event_types=_interaction_event_types(entry.get("timestamp", "")),
        )
        payload = _machine_envelope(
            "last", "ok", shard_id=receipt.shard_id, receipt_id=receipt.receipt_id,
            task_id=receipt.task_id, task_edges=(receipt.recorded_evidence or {}).get("task_edges"),
            repo=loc.to_dict(),
            run=_export_run_entry(entry, include_timeline=True, receipt=receipt),
            trust={
                "score": _ts.score,
                "band": _ts.band,
                "penalties": [
                    {"code": p.code, "points": p.points, "reason": p.reason}
                    for p in _ts.penalties
                ],
            },
            proof_contract=build_shard_proof_contract(entry, post_session_verification=_post),
            shard_quality=build_shard_quality_summary(entry, receipt, post_session_verification=_post),
            verification_truth=interpret_receipt(receipt).to_dict(),
            verification_view=build_verification_view(receipt),
            post_session_verification=_post,
            usage=receipt.usage,
            signature_status=_rv.signature_status(log_path, entry, index),
            capture_witness=witness_for_entry(entry),
            **_content_hash_fields(entry),
        )
        click.echo(json.dumps(payload, indent=2))
        return

    detail = "full" if full else ("more" if more else "default")
    if not log_path.exists():
        for line in no_history_lines(loc):
            click.echo(line)
        return
    from openshard.history.feedback import _FEEDBACK_PATH

    # feedback.jsonl names a run by its position, which --more and --full look up.
    latest = _load_latest_run(log_path, numbered=detail != "default" and Path(_FEEDBACK_PATH).exists())
    if latest is None:
        click.echo("No runs recorded yet.")
        return
    index, entry = latest
    for line in repo_note_lines(loc):
        click.echo(line)
    _post_verification = _post_session_verification_for(entry, log_path)
    from openshard.adapters.temporary_machine import echo_warning
    from openshard.cli.receipt_card import echo_card, echo_verification_view
    from openshard.history.receipt_signing import signature_label, signature_status

    _usage_atts = _usage_attestations_for(entry, log_path)
    _signature = signature_label(signature_status(log_path, entry, index))
    if detail == "default":
        from openshard.history.shard_contract import build_shard_receipt
        from openshard.verification.live import check_in_progress, start_waiting_check

        _repo_root = log_path.parent.parent
        _checking = start_waiting_check(_repo_root, entry) or check_in_progress(_repo_root, entry)
        echo_card(entry, build_shard_receipt(
            entry, index=index, post_session_verification=_post_verification,
            usage_attestations=_usage_atts,
        ), signature=_signature, post=_post_verification, checking=_checking)
        echo_warning(click.echo)
        return
    _render_log_entry(
        entry, detail, index=index, post_session_verification=_post_verification,
        usage_attestations=_usage_atts, signature=_signature,
    )
    echo_verification_view(entry, index, _post_verification)
    if full:
        click.echo(f"\nCapture witness: {witness_line(witness_for_entry(entry))}")
    if _post_verification is not None and _post_verification.get("verification") is not None:
        from openshard.verification.post_session import display_heading, display_line

        click.echo(f"\n{display_heading(_post_verification)}: {display_line(_post_verification)}")
    echo_warning(click.echo)


def _post_session_verification_for(entry: dict, log_path: Path) -> dict | None:
    """The latest ``openshard verify`` attestation for *entry* (sidecar next to runs.jsonl), or None."""
    try:
        from openshard.verification.post_session import latest_for_entry, load_attestations

        return latest_for_entry(entry, load_attestations(log_path.parent, entry))
    except Exception:
        return None


def _usage_attestations_for(entry: dict, log_path: Path) -> list[dict]:
    """The usage attestations naming *entry* (``usage.jsonl`` next to runs.jsonl), oldest first."""
    try:
        from openshard.history.usage_evidence import (
            load_usage_attestations,
            usage_attestations_for_entry,
        )

        return usage_attestations_for_entry(entry, load_usage_attestations(log_path.parent))
    except Exception:
        return []


def _select_entry(runs_path: Path, ref: str | None) -> dict | None:
    """The latest entry, or the newest one whose receipt_id / shard_id / run_id equals *ref*."""
    if not ref:
        latest = _load_latest_run(runs_path)
        return latest[1] if latest is not None else None
    from openshard.history.store import last_record_with_id

    found = last_record_with_id(runs_path, ref)
    return found[1] if found is not None else None


@cli.command("verify")
@_signature_mode
@click.option("--compare-base", default=None, metavar="COMMIT",
              help="Also execute approved pytest checks on detached base/head worktrees; never overrides failures.")
@click.option("--receipt", "receipt_ref", default=None, metavar="ID",
              help="Receipt to verify (receipt_id, shard_id or run_id). Defaults to the latest.")
@click.option("--from-observed", is_flag=True, default=False,
              help="Also re-run the check commands the agent was observed running (safe ones only).")
@click.option("--approve", is_flag=True, default=False,
              help="Also run checks classified as needing approval. Blocked commands never run.")
@click.option("--dry-run", is_flag=True, default=False, help="Show what would run; run nothing.")
@click.option("--timeout", default=600.0, show_default=True, type=click.FloatRange(min=1.0),
              help="Seconds before a check is stopped (its outcome is then unknown).")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Machine-readable output (check output is not shown).")
@click.option("--strict", is_flag=True, default=False,
              help="Exit 1 when an executed check fails and 2 when a planned check could not run "
                   "(blocked, needing approval, not found, timed out) or nothing was planned. "
                   "The attestation is recorded either way.")
@click.option("--ci", "from_ci", is_flag=True, default=False,
              help="Run nothing locally: attach the GitHub check-run verdict for this Shard's exact commit "
                   "(needs the gh CLI). Never attaches CI from another commit or to a dirty tree.")
@click.option("--commit", "commit_ref", default=None, metavar="SHA",
              help="Verify exactly this commit: checks are chosen from what it changed and run on that commit "
                   "(in an isolated copy when the checkout is not clean at it), so the result is bound to it.")
@click.option("--snapshot", "snapshot", is_flag=True, default=False,
              help="Verify the checkout's uncommitted changes on a private copy (never the checkout itself). "
                   "Only safe checks run; the result is not bound to a commit.")
@click.option("--auto", "unattended", is_flag=True, default=False, hidden=True,
              help="Unattended run started by capture: never approves, skips a commit already verified.")
def verify(receipt_ref: str | None, from_observed: bool, approve: bool, dry_run: bool, timeout: float,
           as_json: bool, strict: bool, from_ci: bool, compare_base: str | None = None,
           commit_ref: str | None = None, unattended: bool = False, snapshot: bool = False) -> None:
    """Re-run approved checks and record the outcome OpenShard itself observed.

    Picks the repository's verification contract (``verification_commands``
    in .openshard/config.yml), else its detected test command, plus -- with
    --from-observed -- the check commands the agent ran. OpenShard runs them
    (never through a shell), reads each exit code, and appends an attestation
    to .openshard/verifications.jsonl linked to the receipt: evidence
    ``directly_observed``, bound to the commit only when the working tree is
    clean. The receipt itself is never modified. This records evidence; by
    default it never blocks anything and exits 0 whatever the checks'
    outcome. With --strict the exit code carries the result (1: a check
    failed; 2: a planned check could not run), for scripts and CI.

    With --ci nothing runs locally. OpenShard asks GitHub for the check runs
    of the one commit it can tie to this Shard (the commit a clean re-run was
    bound to, else a clean HEAD that descends from the session's start
    commit) and appends the verdict as ``independently_verified`` evidence.
    Pending or unavailable CI records nothing. Earlier evidence is kept.

    With --signature nothing runs: the Receipt's seals are checked offline
    (or a bundle's, with --file) and the verdict says what they prove.
    """
    from openshard.config.settings import load_config_safe
    from openshard.verification.post_session import (
        build_attestation,
        display_line,
        plan_checks,
        record_attestation,
        result_detail,
        run_checks,
        summarize_attestation,
        tree_state,
    )

    mode = _verify_mode(from_ci=from_ci, commit_ref=commit_ref, unattended=unattended,
                        compare_base=compare_base, from_observed=from_observed, snapshot=snapshot)
    loc = _locate_history()
    repo_root = loc.root
    # A session whose end event never arrived (closed terminal, crash) is
    # closed by the stale sweep first, marked ``session_end_not_observed``,
    # so its Receipt says so before it is verified.
    try:
        from openshard.adapters.claude_hooks import sweep_stale_buffers

        sweep_stale_buffers(repo_root)
    except Exception:
        pass
    entry = _select_entry(loc.runs_path, receipt_ref)
    if entry is None:
        message = (f"No receipt matches {receipt_ref!r}." if receipt_ref
                   else "No receipt to verify yet: run or capture an agent task first.")
        if as_json:
            click.echo(json.dumps(_machine_envelope("verify", "not_found", message=message), indent=2))
        else:
            click.echo(message)
        sys.exit(1)

    receipt_label = entry.get("receipt_id") or entry.get("shard_id") or entry.get("run_id")
    if mode is not None:
        _run_verify_mode(mode, entry, loc, receipt_label, commit_ref=commit_ref, approve=approve,
                         unattended=unattended, dry_run=dry_run, timeout=timeout, as_json=as_json, strict=strict)
        return

    config, _valid, _path = load_config_safe(cwd=repo_root)
    planned = plan_checks(repo_root, config, entry, include_observed=from_observed)

    if not as_json:
        click.echo(f"Verifying receipt {receipt_label}")
        if not planned:
            click.echo("  No check to run: set verification_commands in .openshard/config.yml.")
        for check in planned:
            click.echo(f"  {check.name}  [{check.origin}, {check.safety}]")
    if dry_run:
        if as_json:
            click.echo(json.dumps(_machine_envelope(
                "verify", "dry_run", receipt=receipt_label,
                planned=[{"name": c.name, "kind": c.kind, "origin": c.origin, "safety": c.safety,
                          "reason": c.reason} for c in planned],
            ), indent=2))
        return

    started_at = _utc_stamp()
    before = tree_state(repo_root)
    results = run_checks(
        planned, repo_root, approve=approve, timeout=timeout, stream=not as_json,
        on_start=None if as_json else (lambda c: click.echo(f"\n[verify] running {c.name}")),
    )
    after = tree_state(repo_root)
    attestation = build_attestation(
        entry, results, before=before, after=after, started_at=started_at, completed_at=_utc_stamp(),
    )
    if compare_base:
        from openshard.verification.baseline import run_baseline_comparison

        attestation["baseline_comparison"] = run_baseline_comparison(
            repo_root, compare_base, planned, approve=approve, timeout=timeout)
    record_attestation(repo_root, attestation)
    _remote_request_delivery(repo_root)
    summary = summarize_attestation(attestation)
    strict_exit = _strict_verify_exit_code(results) if strict else 0

    if as_json:
        click.echo(json.dumps(_machine_envelope(
            "verify", "ok", receipt=receipt_label, attestation_id=attestation["attestation_id"],
            checks=attestation["checks"], verification=summary["verification"],
            strict=strict, exit_code=strict_exit,
            **({"baseline_comparison": attestation["baseline_comparison"]} if compare_base else {}),
        ), indent=2))
        if strict_exit:
            sys.exit(strict_exit)
        return
    click.echo("")
    for result in results:
        detail = result_detail(result)
        click.echo(f"  {result.check.name}: {result.status}" + (f" ({detail})" if detail else ""))
    click.echo(f"\nRe-verified: {display_line(summary)}")
    _echo_timeout_hint(results, timeout)
    if compare_base:
        click.echo("Baseline diagnostic (does not change the verdict):")
        click.echo(json.dumps(attestation["baseline_comparison"], indent=2))
    click.echo("Recorded in .openshard/verifications.jsonl (evidence: directly_observed).")
    if strict_exit == 1:
        click.echo("Strict: an executed check failed (exit 1).")
    elif strict_exit == 2:
        click.echo("Strict: a planned check could not run, or nothing was planned (exit 2).")
    if strict_exit:
        sys.exit(strict_exit)


def _run_verify_mode(mode: str, entry: dict, loc, receipt_label, *, commit_ref: str | None, approve: bool,
                     unattended: bool, dry_run: bool, timeout: float, as_json: bool, strict: bool) -> None:
    """``openshard verify --ci``, ``--commit`` or ``--snapshot``: each mode lives in its own module."""
    if mode == "ci":
        from openshard.cli.verify_ci import run_verify_from_ci

        run_verify_from_ci(entry, loc, receipt_label, as_json=as_json, strict=strict, dry_run=dry_run)
    elif mode == "commit":
        from openshard.cli.verify_commit import run_verify_commit

        run_verify_commit(entry, loc, str(receipt_label or ""), commit_ref or "", approve=approve and not unattended,
                          unattended=unattended, dry_run=dry_run, timeout=timeout, as_json=as_json, strict=strict)
    elif mode == "snapshot":
        from openshard.cli.verify_snapshot import run_verify_snapshot

        if approve and not as_json:
            click.echo("--approve is ignored with --snapshot: only safe checks run on the copy.")
        run_verify_snapshot(entry, loc, str(receipt_label or ""), unattended=unattended, dry_run=dry_run,
                            timeout=timeout, as_json=as_json, strict=strict)


def _verify_mode(*, from_ci: bool, commit_ref: str | None, unattended: bool, compare_base: str | None,
                 from_observed: bool, snapshot: bool = False) -> str | None:
    """Which ``openshard verify`` mode the options select ("ci", "commit", "snapshot" or None), or a usage error."""
    if from_ci and (compare_base or commit_ref):
        raise click.UsageError("--ci cannot be combined with --compare-base or --commit")
    if snapshot and (from_ci or commit_ref or compare_base or from_observed):
        raise click.UsageError("--snapshot cannot be combined with --ci, --commit, --compare-base or --from-observed")
    if unattended and not (commit_ref or snapshot):
        raise click.UsageError("--auto needs --commit or --snapshot")
    if commit_ref and (compare_base or from_observed):
        raise click.UsageError("--commit cannot be combined with --compare-base or --from-observed")
    return "ci" if from_ci else "commit" if commit_ref else "snapshot" if snapshot else None

def _remote_request_delivery(repo_root: Path) -> None:
    """When this environment is attached to a remote capture, have the new attestation leave it promptly."""
    try:
        from openshard.remote.collector import request_delivery

        request_delivery(repo_root=repo_root)
    except Exception:
        pass


def _echo_timeout_hint(results: list, timeout: float) -> None:
    """Say plainly when a check hit the ``--timeout`` limit (its outcome stays unknown)."""
    from openshard.verification.post_session import timeout_hint

    hint = timeout_hint(results, timeout)
    if hint:
        click.echo(hint)


def _strict_verify_exit_code(results: list) -> int:
    """``--strict`` exit code: 1 when any executed check failed, 2 when any planned
    check has no outcome (skipped / not run to completion) or nothing was planned, else 0."""
    if not results:
        return 2
    if any(r.status == "failed" for r in results):
        return 1
    if any(r.status in ("skipped", "unknown") for r in results):
        return 2
    return 0


def _utc_stamp() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@cli.command("history")
@click.option("--limit", default=10, type=click.IntRange(min=1), show_default=True,
              help="Show the most recent N Shards.")
@click.option("--repo", "repo_filter", default=None,
              help="Only Shards recorded for this repository identity, remote URL, or folder name.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
@_telemetry_command("history")
def history_cmd(limit: int, repo_filter: str | None, as_json: bool) -> None:
    """List recent work: a compact, newest-first view of this repository's Shards.

    Each row shows when, which agent, the status OpenShard can truthfully
    claim (a completed Claude Code turn is not a verified result), the check
    summary, the estimated cost, and how many attempts the Shard has had.
    Local history only; works from any subdirectory of the repository.
    """
    from openshard.cli.visibility import history_json_body, no_history_lines, render_history
    from openshard.history.query import recent_shards

    loc = _locate_history()
    _t0 = time.perf_counter()
    stored = _load_run_entries(loc.runs_path)  # the one read this listing is built from
    page = recent_shards(limit=limit, repo=repo_filter, repo_path=loc.root, stored=stored)
    _telemetry_emit("history.queried", command="history", results=len(page.items),
                    duration_ms=int((time.perf_counter() - _t0) * 1000))

    if as_json:
        from openshard.history.receipt_verify import attach_signature_status
        from openshard.remote.witness import attach_capture_witness

        body = history_json_body(page, loc)
        attach_signature_status(body["shards"], loc.runs_path, stored)
        attach_capture_witness(body["shards"], stored)
        click.echo(json.dumps(_machine_envelope("history", "ok" if page.items else "not_found", **body), indent=2))
        return
    if not page.items:
        if repo_filter and page.total_shards == 0 and loc.runs_path.exists():
            click.echo(f"No Shards recorded for repository filter '{repo_filter}' in {loc.display_name}.")
            return
        for line in no_history_lines(loc):
            click.echo(line)
        return
    for line in render_history(page, loc):
        click.echo(line)
    from openshard.adapters.temporary_machine import echo_warning

    echo_warning(click.echo)


@cli.command("context")
@click.argument("task", nargs=-1)
@click.option("--limit", default=None, type=click.IntRange(min=1),
              help="Maximum matches to show (default: the same 5 the MCP tool returns).")
@click.option("--repo", "repo_filter", default=None,
              help="Only Shards recorded for this repository identity, remote URL, or folder name.")
@click.option("--text", "as_text", is_flag=True, default=False,
              help="Print only the context block an agent would receive, verbatim.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
@_telemetry_command("context")
def context_cmd(task: tuple[str, ...], limit: int | None, repo_filter: str | None, as_text: bool, as_json: bool) -> None:
    """Show what OpenShard would surface to an agent for TASK, and why.

    This is the same relevant_context the local MCP server exposes: prior
    Shards ranked by deterministic keyword overlap, each with the signals
    that matched it, its status and verification, retry history, changed
    files, and structured findings. No transcripts, notes, or model calls.
    """
    from openshard.cli.visibility import context_json_body, render_context
    from openshard.history.query import (
        DEFAULT_CONTEXT_LIMIT,
        HistoryCache,
        ranking_explanation,
        recent_shards,
        relevant_context,
    )

    task_text = " ".join(task).strip()
    loc = _locate_history()
    _t0 = time.perf_counter()
    ctx = relevant_context(task_text, limit=limit if limit is not None else DEFAULT_CONTEXT_LIMIT, repo=repo_filter,
                           repo_path=loc.root, cache=HistoryCache())  # opens only the records shown
    _telemetry_emit("history.queried", command="context", results=len(ctx.matches),
                    duration_ms=int((time.perf_counter() - _t0) * 1000))
    # Only a blank task, which relevant_context loads nothing for, needs a separate count.
    total = ctx.total_shards if task_text else recent_shards(limit=0, repo=repo_filter, repo_path=loc.root).total_shards
    ranking = ranking_explanation()

    if as_json:
        if not task_text:
            status = "no_task"
        elif ctx.matches:
            status = "ok"
        else:
            status = "not_found" if total == 0 else "no_match"
        click.echo(json.dumps(
            _machine_envelope("context", status, **context_json_body(ctx, loc, total, ranking)), indent=2,
        ))
        return
    if as_text:
        click.echo(ctx.context_text.rstrip("\n"))
        return
    for line in render_context(ctx, loc, total, ranking):
        click.echo(line)


@cli.group("trust")
def trust_group() -> None:
    """Run Trust Score — a heuristic over recorded proof signals."""


@trust_group.command("last")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
def trust_last(as_json: bool) -> None:
    """Show the trust score for the most recent run.

    This is a deterministic trust heuristic over recorded proof signals, not a
    safety guarantee or certification.
    """
    from openshard.history.shard_contract import build_shard_receipt
    from openshard.history.trust_score import evaluate_trust_score, format_human, to_payload

    log_path = _locate_history().runs_path
    latest = _load_latest_run(log_path)
    if latest is None:
        if as_json:
            click.echo(json.dumps(
                _machine_envelope("trust last", "not_found", score=None, signals={}, penalties=[]),
                indent=2,
            ))
        else:
            click.echo("No run history found. Run a task first with 'openshard run'.")
        return

    index, entry = latest
    receipt = build_shard_receipt(
        entry, index=index,
        post_session_verification=_post_session_verification_for(entry, log_path),
    )
    ts = evaluate_trust_score(
        entry, receipt,
        interaction_event_types=_interaction_event_types(entry.get("timestamp", "")),
    )
    if as_json:
        payload = _machine_envelope(
            "trust last", ts.status, shard_id=ts.shard_id, warnings=list(ts.warnings),
            **to_payload(ts),
        )
        click.echo(json.dumps(payload, indent=2))
        return
    for line in format_human(ts):
        click.echo(line)


# Recommendation phrases keyed by the contract overall_status. Kept as a small
# local map rather than re-deriving advice from section counts, so completeness
# logic is never duplicated here.
_PROOF_RECOMMENDATIONS: dict[str, str] = {
    "strong": "This Shard is strong evidence; required and recommended proof are present.",
    "usable": (
        "Use this Shard as evidence, but improve recommended gaps before relying "
        "on it for stricter review."
    ),
    "partial": (
        "Some required proof is missing. Fill the missing required proof before "
        "relying on this Shard."
    ),
    "weak": (
        "Most required proof is missing. This Shard is not yet usable as evidence."
    ),
    "unsafe": (
        "This Shard has unsafe findings. Do not use it as evidence until they are "
        "resolved."
    ),
    "unknown": (
        "The proof record could not be evaluated. Re-run the task to produce a "
        "usable Shard."
    ),
}


def _proof_recommendation(overall_status: str, contract: dict | None = None) -> str:
    """Map a contract overall_status to a one-line, human recommendation."""
    if contract and "content_hash_mismatch" in (contract.get("unsafe_findings") or []):
        from openshard.history.verification_truth import INTEGRITY_MISMATCH_NOTICE

        return INTEGRITY_MISMATCH_NOTICE + " Do not use it as evidence."
    return _PROOF_RECOMMENDATIONS.get(
        overall_status, _PROOF_RECOMMENDATIONS["unknown"]
    )


# Plain-English labels for proof sections in human output. Raw technical section
# names (e.g. "timeline", "provenance") stay in JSON only; the human view reads
# in plain language. Unmapped names fall back to a title-cased form.
_PROOF_SECTION_LABELS: dict[str, str] = {
    "task": "Task",
    "executor": "Executor",
    "model": "Model",
    "actions": "Actions",
    "verification": "Verification",
    "result": "Result",
    "repo_state": "Repo state",
    "strategy": "Execution strategy",
    "files": "Files changed",
    "checks": "Checks",
    "timeline": "Step-by-step run events",
    "provenance": "Proof sources for claims",
    "cost": "Cost and duration",
}


def _proof_section_label(name: object) -> str:
    """Return a plain-English label for a proof section name."""
    if not isinstance(name, str):
        return str(name)
    return _PROOF_SECTION_LABELS.get(name, name.replace("_", " ").capitalize())


def _proof_human_lines(
    contract: dict, errors: list[str], shard_id: str | None, receipt=None,
) -> list[str]:
    """Render the compact human view of a proof contract.

    Shows the heading, status, summary, the required sections, the recommended
    gaps, and unsafe findings. It does not print all 17 sections; full detail
    belongs in --json.
    """
    overall = contract.get("overall_status", "unknown")
    lines = ["Proof for last run"]
    if shard_id:
        lines.append(f"Shard: {shard_id}")
    lines.append(f"Status: {overall}")
    lines.append(f"Summary: {contract.get('summary', '')}")
    if receipt is not None:
        from openshard.history.shard_contract import verified_label

        lines.append(f"Verified: {verified_label(receipt)}")
        lines.append(f"Integrity: {receipt.integrity}")
    lines.append(
        f"Contract: Shard Proof Contract v{contract.get('contract_version', '')}"
    )

    required = [
        s for s in contract.get("sections", [])
        if isinstance(s, dict) and s.get("level") == "required"
    ]
    lines.append("")
    lines.append("Required proof:")
    if required:
        for s in required:
            lines.append(f"- {_proof_section_label(s.get('name'))}: {s.get('status')}")
    else:
        lines.append("- none recorded")

    lines.append("")
    lines.append("Missing recommended proof:")
    gaps = contract.get("weak_recommended_sections", [])
    if gaps:
        for name in gaps:
            lines.append(f"- {_proof_section_label(name)}")
    else:
        lines.append("- none")

    lines.append("")
    lines.append("Unsafe findings:")
    findings = contract.get("unsafe_findings", [])
    if findings:
        for finding in findings:
            lines.append(f"- {finding}")
    else:
        lines.append("- none")

    if errors:
        lines.append("")
        lines.append("Validation errors:")
        for err in errors:
            lines.append(f"- {err}")

    lines.append("")
    lines.append("Next action:")
    lines.append(f"- {_proof_recommendation(overall, contract)}")
    return lines


def _proof_verify_last(as_json: bool) -> None:
    """Shared implementation for `proof last` and `shard verify last`.

    Inspects the latest run's Shard Proof Contract and reports whether the proof
    record is complete, safe, and usable as evidence. This is an inspection
    surface, not a CI gate.
    """
    from openshard.history.proof_contract import (
        build_shard_proof_contract,
        validate_shard_proof_contract,
    )
    from openshard.history.shard_contract import build_shard_receipt

    log_path = _locate_history().runs_path
    latest = _load_latest_run(log_path)
    if latest is None:
        if as_json:
            payload = _machine_envelope(
                "proof last", "error",
                proof_contract=None,
                validation_errors=[],
                recommendation="No run history found. Run a task first with 'openshard run'.",
            )
            click.echo(json.dumps(payload, indent=2))
        else:
            click.echo("No run history found. Run a task first with 'openshard run'.")
        sys.exit(1)

    index, entry = latest
    _post = _post_session_verification_for(entry, log_path)
    receipt = build_shard_receipt(entry, index=index, post_session_verification=_post)
    contract = build_shard_proof_contract(entry, post_session_verification=_post)
    errors = validate_shard_proof_contract(contract)
    overall = contract.get("overall_status", "unknown")

    if errors:
        envelope_status = "invalid"
    elif overall == "unsafe":
        envelope_status = "unsafe"
    else:
        envelope_status = "ok"

    exit_code = 1 if (errors or overall == "unsafe") else 0

    if as_json:
        from openshard.history.verification_truth import interpret_receipt

        payload = _machine_envelope(
            "proof last", envelope_status, shard_id=receipt.shard_id,
            proof_contract=contract,
            validation_errors=errors,
            recommendation=_proof_recommendation(overall, contract),
            verification_truth=interpret_receipt(receipt).to_dict(),
            **_content_hash_fields(entry),
        )
        click.echo(json.dumps(payload, indent=2))
    else:
        for line in _proof_human_lines(contract, errors, receipt.shard_id, receipt=receipt):
            click.echo(line)

    if exit_code:
        sys.exit(exit_code)


@cli.group("proof")
def proof_group() -> None:
    """Show the proof for an AI coding run."""


@proof_group.command("last")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Machine-readable output (valid JSON only).")
def proof_last(as_json: bool) -> None:
    """Show the proof for the most recent run: is it complete, safe, and usable?"""
    _proof_verify_last(as_json)


@cli.group("shard")
def shard_group() -> None:
    """Inspect Shard proof records."""


@shard_group.group("verify", hidden=True)
def shard_verify_group() -> None:
    """Verify a Shard proof record against the Shard Proof Contract."""


@shard_verify_group.command("last")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Machine-readable output (valid JSON only).")
def shard_verify_last(as_json: bool) -> None:
    """Check whether the latest Shard proof record is complete, safe, and usable.

    Lower-level alias for 'openshard proof last'; identical output and exit code.
    """
    _proof_verify_last(as_json)


@shard_group.command("attempts")
@click.argument("shard_id")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Machine-readable output (valid JSON only).")
def shard_attempts(shard_id: str, as_json: bool) -> None:
    """List all Run/Attempts recorded under a Shard, in attempt order."""
    from openshard.history.run_attempt import build_run_attempt
    from openshard.history.shard_contract import build_shard
    from openshard.history.store import history_holding

    runs_path = Path.cwd() / ".openshard" / "runs.jsonl"
    entries = [e for e in history_holding(runs_path, shard_id) if e.get("shard_id") == shard_id]
    if not entries:
        if as_json:
            click.echo(json.dumps(_machine_envelope(
                "shard attempts", "not_found", shard_id=shard_id, attempts=[],
            ), indent=2))
        else:
            click.echo(f"No attempts found for Shard '{shard_id}'.")
        return

    attempts = []
    for entry in entries:
        shard = build_shard(
            entry,
            shard_id=shard_id,
            created_at=entry.get("timestamp") or "",
            task_short=(entry.get("task") or "")[:70],
            task_full=entry.get("task") or "",
        )
        attempts.append(build_run_attempt(entry, shard))
    attempts.sort(key=lambda a: a.attempt_number)

    if as_json:
        from dataclasses import asdict
        payload = _machine_envelope(
            "shard attempts", "ok", shard_id=shard_id,
            attempts=[asdict(a) for a in attempts],
        )
        click.echo(json.dumps(payload, indent=2))
        return

    click.echo(f"Shard: {shard_id}")
    for a in attempts:
        click.echo(
            f"  Attempt {a.attempt_number} - {a.agent} - {a.created_at} "
            f"- {a.origin}/{a.capture_depth}"
            f"{' (retry)' if a.retry_triggered else ''}"
        )


@cli.group("task")
def task_group() -> None:
    """Explicit engineering-task identity (task_id), separate from Shard/Receipt."""


@task_group.command("attempts")
@click.argument("task_id")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Machine-readable output (valid JSON only).")
def task_attempts(task_id: str, as_json: bool) -> None:
    """List every persisted Receipt explicitly attached to TASK_ID, newest first.

    Purely a read over stored task_id values -- never inferred from prompt
    text, timing or shard_id.
    """
    from openshard.history.query import HistoryCache, list_receipts_by_task
    from openshard.history.task_identity import is_task_id

    if not is_task_id(task_id):
        raise click.UsageError(
            f"'{task_id}' is not a well-formed task id "
            "(expected 'task_' + UUIDv7 from 'openshard task new')."
        )

    receipts = list_receipts_by_task(task_id, cache=HistoryCache())  # opens only the task's records
    if as_json:
        click.echo(json.dumps(_machine_envelope(
            "task attempts", "ok", task_id=task_id,
            receipts=[
                {"shard_id": r.shard_id, "receipt_id": r.receipt_id, "agent": r.agent,
                 "created_at": r.created_at, "status": r.status}
                for r in receipts
            ],
        ), indent=2))
        return

    if not receipts:
        click.echo(f"No receipts found for Task '{task_id}'.")
        return

    click.echo(f"Task: {task_id}")
    for r in receipts:
        click.echo(f"  {r.shard_id} - {r.agent} - {r.created_at} - {r.status}")


@task_group.command("new")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Machine-readable output (valid JSON only).")
def task_new(as_json: bool) -> None:
    """Mint a new, explicit task_id.

    This is the only path that mints a task_id. It is never inferred from a
    prompt, a Shard, or a Receipt. Pass the printed id to '--task-id' on
    'openshard run', 'openshard import claude' or 'openshard wrap claude' to
    attach that run's receipt to this task.
    """
    from openshard.history.task_identity import new_task_id

    task_id = new_task_id()
    if as_json:
        click.echo(json.dumps(_machine_envelope("task new", "ok", task_id=task_id), indent=2))
    else:
        click.echo(f"Task ID: {task_id}")
        click.echo("Pass this to --task-id on 'run', 'import claude' or 'wrap claude' to attach a receipt to it.")


@cli.group("reflect")
def reflect_group() -> None:
    """Post-run reflection and advisory review."""


@reflect_group.command("last")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
def reflect_last(as_json: bool) -> None:
    """Show a reflection on the most recent run."""
    from openshard.history.shard_contract import build_shard_receipt
    from openshard.reflection.reflector import build_run_reflection, render_run_reflection

    log_path = Path.cwd() / _LOG_PATH
    latest = _load_latest_run(log_path)
    if latest is None:
        if as_json:
            click.echo(json.dumps(_machine_envelope("reflect last", "not_found", reflection=None), indent=2))
        else:
            click.echo("No run history found. Run a task first with 'openshard run'.")
        return
    index, entry = latest
    _post = _post_session_verification_for(entry, log_path)
    receipt = build_shard_receipt(entry, index=index, post_session_verification=_post)
    reflection = build_run_reflection(receipt)
    if as_json:
        from dataclasses import asdict

        payload = _machine_envelope(
            "reflect last", "ok", shard_id=receipt.shard_id,
            warnings=list(reflection.warnings), reflection=asdict(reflection),
        )
        click.echo(json.dumps(payload, indent=2))
        return
    for line in render_run_reflection(reflection):
        click.echo(line)


@cli.group("pr", invoke_without_command=True)
@click.pass_context
def pr_group(ctx: click.Context) -> None:
    """PR comment and local export utilities."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@pr_group.command("comment")
@click.option("--output", default=None, help="Write output to this path instead of stdout.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
@click.option("--github-step-summary", "github_step_summary", is_flag=True, default=False,
              help="Append the markdown receipt to $GITHUB_STEP_SUMMARY (GitHub Actions).")
@click.option("--github-output", "github_output", is_flag=True, default=False,
              help="Write safe key=value outputs to $GITHUB_OUTPUT (GitHub Actions).")
def pr_comment(output: str | None, as_json: bool, github_step_summary: bool, github_output: bool) -> None:
    """Generate a GitHub-ready PR comment from the latest OpenShard run.

    The --github-step-summary and --github-output flags write to the files
    referenced by $GITHUB_STEP_SUMMARY and $GITHUB_OUTPUT. This is a local,
    file-based Actions layer only: no GitHub API, no gh, no network, no auth.
    """
    from openshard.github.pr_comment import build_pr_comment_summary, render_pr_comment
    from openshard.history.shard_contract import build_shard_receipt

    log_path = Path.cwd() / _LOG_PATH
    latest = _load_latest_run(log_path)

    if latest is None:
        ss_available = ss_written = go_available = go_written = False
        if github_output:
            go_available, go_written = _write_github_output(
                {"openshard_available": "false", "openshard_status": "not_found"}
            )
        if github_step_summary:
            ss_available, ss_written = _write_github_step_summary(
                "## OpenShard\n\nNo OpenShard run found. Run an OpenShard task first."
            )
        if as_json:
            body: dict = {"summary": None}
            if github_step_summary:
                body["github_step_summary_available"] = ss_available
                body["github_step_summary_written"] = ss_written
            if github_output:
                body["github_output_available"] = go_available
                body["github_output_written"] = go_written
            click.echo(json.dumps(_machine_envelope("pr comment", "not_found", **body), indent=2))
        else:
            click.echo("No run history found. Run an OpenShard task first.")
            _warn_missing_github_env(github_step_summary, ss_available, github_output, go_available)
        return

    index, entry = latest
    _post = _post_session_verification_for(entry, log_path)
    receipt = build_shard_receipt(entry, index=index, post_session_verification=_post)
    summary = build_pr_comment_summary(entry, receipt)
    markdown = render_pr_comment(summary)

    if as_json:
        from dataclasses import asdict

        body = {"summary": asdict(summary)}
        if output:
            output_path = Path(output)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(json.dumps(
                _machine_envelope("pr comment", "ok", shard_id=receipt.shard_id,
                                  warnings=list(summary.warnings), summary=asdict(summary)),
                indent=2) + "\n", encoding="utf-8")
            body["written"] = True
            body["output_path_display"] = _safe_output_display(output)
        if github_output:
            go_pairs = _github_output_pairs(
                "ok", receipt.shard_id, summary.manual_review_required,
                output_path_key="openshard_output_path" if output else None,
                output_display=_safe_output_display(output) if output else None,
            )
            go_available, go_written = _write_github_output(go_pairs)
            body["github_output_available"] = go_available
            body["github_output_written"] = go_written
        if github_step_summary:
            ss_available, ss_written = _write_github_step_summary(markdown)
            body["github_step_summary_available"] = ss_available
            body["github_step_summary_written"] = ss_written
        payload = _machine_envelope(
            "pr comment", "ok", shard_id=receipt.shard_id,
            warnings=list(summary.warnings), **body,
        )
        click.echo(json.dumps(payload, indent=2))
        return

    comment_path_display: str | None = None
    if output:
        output_path = Path(output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(markdown, encoding="utf-8")
        if output_path.exists():
            comment_path_display = _safe_output_display(output)
        click.echo(f"PR comment written to {output}")
    else:
        click.echo(markdown)

    ss_available = go_available = True
    if github_output:
        go_pairs = _github_output_pairs(
            "ok", receipt.shard_id, summary.manual_review_required,
            output_path_key="openshard_comment_path" if comment_path_display else None,
            output_display=comment_path_display,
        )
        go_available, _ = _write_github_output(go_pairs)
    if github_step_summary:
        ss_available, _ = _write_github_step_summary(markdown)
    _warn_missing_github_env(github_step_summary, ss_available, github_output, go_available)


@cli.group("ci", invoke_without_command=True)
@click.pass_context
def ci_group(ctx: click.Context) -> None:
    """CI policy checks over the latest OpenShard run receipt."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@ci_group.command("check")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Machine-readable output (valid JSON only).")
@click.option("--strict", is_flag=True, default=False,
              help="Treat warnings as failures (exit 1).")
@click.option("--github-output", "github_output", is_flag=True, default=False,
              help="Write safe key=value outputs to $GITHUB_OUTPUT (GitHub Actions).")
def ci_check(as_json: bool, strict: bool, github_output: bool) -> None:
    """Evaluate the latest Shard receipt and return a CI verdict.

    Local, deterministic, receipt-based: reduces the most recent OpenShard run
    to pass / warn / fail / skip. No GitHub API, no gh, no network, no auth.
    Exit code is 1 only for fail (and for warnings under --strict); otherwise 0.
    """
    from openshard.ci.policy_check import evaluate_ci_check
    from openshard.history.shard_contract import build_shard_receipt

    log_path = Path.cwd() / _LOG_PATH
    latest = _load_latest_run(log_path)

    if latest is None:
        reasons = ["No OpenShard run found to evaluate."]
        if as_json:
            body: dict = {
                "exit_code": 0,
                "reasons": reasons,
                "checks": {
                    "verification": "unknown",
                    "manual_review_required": False,
                    "secret_scan_findings": 0,
                },
            }
            if github_output:
                go_available, go_written = _ci_write_github_output("skip", 0, len(reasons))
                body["github_output_available"] = go_available
                body["github_output_written"] = go_written
            click.echo(json.dumps(_machine_envelope("ci check", "skip", **body), indent=2))
        else:
            click.echo("OpenShard CI Check: skip")
            for reason in reasons:
                click.echo(f"  - {reason}")
            if github_output:
                go_available, _ = _ci_write_github_output("skip", 0, len(reasons))
                if not go_available:
                    click.echo(
                        "warning: GITHUB_OUTPUT is not set; outputs not written.", err=True
                    )
        sys.exit(0)

    index, entry = latest
    # Later evidence (an ``openshard verify`` re-run, CI) is the current
    # state, as on ``last`` and ``proof``; without it this gate would keep
    # judging the session's first account.
    receipt = build_shard_receipt(
        entry, index=index,
        post_session_verification=_post_session_verification_for(entry, log_path),
    )
    result = evaluate_ci_check(entry, receipt, strict=strict)

    if as_json:
        body = {
            "exit_code": result.exit_code,
            "reasons": result.reasons,
            "checks": result.checks,
        }
        if github_output:
            go_available, go_written = _ci_write_github_output(
                result.status, result.exit_code, len(result.reasons)
            )
            body["github_output_available"] = go_available
            body["github_output_written"] = go_written
        payload = _machine_envelope(
            "ci check", result.status, shard_id=result.shard_id,
            warnings=result.warnings, **body,
        )
        click.echo(json.dumps(payload, indent=2))
        sys.exit(result.exit_code)

    click.echo(f"OpenShard CI Check: {result.status}")
    for reason in result.reasons:
        click.echo(f"  - {reason}")
    for warning in result.warnings:
        click.echo(f"  - {warning}")
    if github_output:
        go_available, _ = _ci_write_github_output(
            result.status, result.exit_code, len(result.reasons)
        )
        if not go_available:
            click.echo("warning: GITHUB_OUTPUT is not set; outputs not written.", err=True)
    sys.exit(result.exit_code)


@cli.group("repo", invoke_without_command=True)
@click.pass_context
def repo_group(ctx: click.Context) -> None:
    """Local repo-map cache: build, reuse, and inspect repo metadata."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@repo_group.command("map")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Machine-readable output (valid JSON only).")
@click.option("--refresh", is_flag=True, default=False,
              help="Rebuild the repo map instead of reusing the cache.")
@click.option("--output", default=None,
              help="Also write the repo-map JSON to this path.")
def repo_map_cmd(as_json: bool, refresh: bool, output: str | None) -> None:
    """Build or load the local repo-map cache for the current directory.

    Local, deterministic, metadata-only: no model calls, no network. Caches under
    .openshard/cache/repo-<fingerprint>.json. A clean git tree reuses the cache; a
    dirty tree always rebuilds; --refresh forces a rebuild. Output and cache contain
    no file contents, raw secrets, or absolute paths.
    """
    from openshard.analysis.repo_map_loader import load_or_build_repo_map

    root = Path.cwd()
    loaded = load_or_build_repo_map(root, refresh=refresh)
    repo_map_dict = loaded.repo_map
    cache_hit = loaded.cache_hit
    cache_display = loaded.cache_path_display
    warnings = loaded.warnings

    output_display: str | None = None
    if output:
        output_path = Path(output)
        if output_path.parent != Path("."):
            output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(repo_map_dict, indent=2) + "\n", encoding="utf-8")
        output_display = _safe_output_display(output)

    if as_json:
        body: dict = {
            "cache_hit": cache_hit,
            "cache_path_display": cache_display,
            "repo_map": repo_map_dict,
        }
        if output_display is not None:
            body["output_path_display"] = output_display
        payload = _machine_envelope("repo map", "ok", warnings=warnings, **body)
        click.echo(json.dumps(payload, indent=2))
        return

    _render_repo_map(repo_map_dict, cache_hit=cache_hit, cache_path_display=cache_display)
    if output_display is not None:
        click.echo(f"  Wrote: {output_display}")


@repo_group.command("plan")
@click.argument("task")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Machine-readable output (valid JSON only).")
@click.option("--refresh", is_flag=True, default=False,
              help="Rebuild the repo map instead of reusing the cache.")
def repo_plan_cmd(task: str, as_json: bool, refresh: bool) -> None:
    """Produce a read-only, repo-aware plan for TASK from repo-map metadata.

    Local, deterministic, metadata-only: no model calls, no network, no file
    contents read, no source files written, and the task is never executed. Uses
    the repo-map cache (a clean git tree reuses it; a dirty tree or --refresh
    rebuilds). Output contains no file contents, raw secrets, or absolute paths;
    the task argument is sanitised before display.
    """
    from openshard.analysis.repo_map_loader import load_or_build_repo_map
    from openshard.planning.repo_plan import build_repo_aware_plan

    root = Path.cwd()
    loaded = load_or_build_repo_map(root, refresh=refresh)
    plan = build_repo_aware_plan(task, loaded.repo_map, cache_hit=loaded.cache_hit)

    if as_json:
        payload = _machine_envelope(
            "repo plan", "ok", warnings=loaded.warnings, **plan.to_dict()
        )
        click.echo(json.dumps(payload, indent=2))
        return

    render_dict = plan.to_dict()
    render_dict["warnings"] = loaded.warnings
    _render_repo_plan(
        render_dict,
        cache_hit=loaded.cache_hit,
        cache_path_display=loaded.cache_path_display,
    )


def _content_hash_fields(entry: dict) -> dict:
    """Compact content-hash verification block for --json envelopes.

    Returns ``content_hash`` (stored value or None) and ``content_hash_status``
    ("valid" | "mismatch" | "missing"). ``computed_content_hash`` is included
    only when the stored hash is absent or doesn't match, so the common valid
    case stays compact and free of redundant duplicate hashes.
    """
    from openshard.history.shard_hash import verify_shard_hash

    result = verify_shard_hash(entry)
    fields: dict = {
        "content_hash": result["stored_hash"],
        "content_hash_status": result["status"],
    }
    if result["status"] != "valid":
        fields["computed_content_hash"] = result["computed_hash"]
    return fields


def _interaction_event_types(run_id: str) -> list[str]:
    """Load sanitised developer-interaction event *types* for a run. Never raises.

    Returns types only (e.g. ``"unsafe_command"``) — never raw summaries — so the
    trust evaluator stays leak-free. Missing/corrupt interaction files yield ``[]``.
    """
    if not run_id:
        return []
    try:
        from openshard.history.interactions import interaction_events_for_run

        return [e.event_type for e in interaction_events_for_run(run_id)]
    except Exception:
        return []


def _write_github_step_summary(markdown: str) -> tuple[bool, bool]:
    """Append markdown to $GITHUB_STEP_SUMMARY. Returns (available, written).

    available is True when the env var is set; written is True when the append
    succeeded. No network, no secrets - markdown is already sanitized upstream.
    """
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return (False, False)
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(markdown.rstrip("\n") + "\n")
        return (True, True)
    except OSError:
        return (True, False)


def _write_github_output(pairs: dict[str, str]) -> tuple[bool, bool]:
    """Append safe key=value lines to $GITHUB_OUTPUT. Returns (available, written).

    Values are coerced to str and stripped of CR/LF so each output stays on a
    single line (no heredoc / invalid-character cases). Keys are fixed literals.
    """
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return (False, False)
    try:
        with open(path, "a", encoding="utf-8") as fh:
            for key, value in pairs.items():
                safe_value = str(value).replace("\r", " ").replace("\n", " ")
                fh.write(f"{key}={safe_value}\n")
        return (True, True)
    except OSError:
        return (True, False)


def _github_output_pairs(
    status: str,
    shard_id: str | None,
    manual_review_required: bool | None,
    output_path_key: str | None = None,
    output_display: str | None = None,
) -> dict[str, str]:
    """Build the safe scalar key=value map for $GITHUB_OUTPUT."""
    pairs: dict[str, str] = {
        "openshard_available": "true" if status == "ok" else "false",
        "openshard_status": status,
    }
    if status == "ok":
        if shard_id:
            pairs["openshard_shard_id"] = shard_id
        if manual_review_required is not None:
            pairs["openshard_manual_review_required"] = "true" if manual_review_required else "false"
        if output_path_key and output_display:
            pairs[output_path_key] = output_display
    return pairs


def _ci_write_github_output(
    status: str, exit_code: int, reasons_count: int
) -> tuple[bool, bool]:
    """Write the CI-check scalar outputs to $GITHUB_OUTPUT. Returns (available, written)."""
    return _write_github_output(
        {
            "openshard_ci_status": status,
            "openshard_ci_exit_code": str(exit_code),
            "openshard_ci_reasons_count": str(reasons_count),
        }
    )


def _warn_missing_github_env(
    github_step_summary: bool,
    ss_available: bool,
    github_output: bool,
    go_available: bool,
) -> None:
    """Warn on stderr (human mode only) when a requested GitHub env var is unset."""
    if github_step_summary and not ss_available:
        click.echo("warning: GITHUB_STEP_SUMMARY is not set; step summary not written.", err=True)
    if github_output and not go_available:
        click.echo("warning: GITHUB_OUTPUT is not set; outputs not written.", err=True)


@cli.command()
def tui() -> None:
    """Launch the interactive OpenShard home screen."""
    try:
        from openshard.tui.app import OpenShardTui
    except ImportError:
        raise click.ClickException(
            "The TUI requires the 'textual' package. "
            "Please reinstall OpenShard or install textual."
        )
    OpenShardTui().run()


@cli.group("packs", invoke_without_command=True)
@click.pass_context
def packs(ctx: click.Context):
    """Workflow pack commands."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@packs.command("list")
def packs_list():
    """List all available workflow packs."""
    from openshard.workflow_packs.packs import load_packs

    packs_ = load_packs()
    col_id = 32
    col_title = 40
    for p in packs_:
        pid = p.id if len(p.id) <= col_id else p.id[: col_id - 1] + "..."
        ptitle = p.title if len(p.title) <= col_title else p.title[: col_title - 1] + "..."
        click.echo(f"  {pid:<{col_id}}  {ptitle:<{col_title}}  {p.category}")


@packs.command("show")
@click.argument("pack_id")
def packs_show(pack_id: str):
    """Show full metadata for a workflow pack."""
    from openshard.workflow_packs.packs import get_pack, load_packs

    try:
        p = get_pack(pack_id)
    except KeyError:
        available = ", ".join(p.id for p in load_packs())
        raise click.ClickException(f"Unknown pack {pack_id!r}. Available: {available}")

    click.echo(f"ID:                    {p.id}")
    click.echo(f"Title:                 {p.title}")
    click.echo(f"Category:              {p.category}")
    click.echo(f"Summary:               {p.summary}")
    click.echo(f"Recommended context:   {p.recommended_context}")
    click.echo(f"Expected receipt value: {p.expected_receipt_value}")
    click.echo(f"Safety notes:          {p.safety_notes}")
    click.echo(f"Tags:                  {', '.join(p.tags)}")


@packs.command("prompt")
@click.argument("pack_id")
def packs_prompt(pack_id: str):
    """Print only the prompt text for a workflow pack (ready to copy or run)."""
    from openshard.workflow_packs.packs import get_pack, load_packs

    try:
        p = get_pack(pack_id)
    except KeyError:
        available = ", ".join(p.id for p in load_packs())
        raise click.ClickException(f"Unknown pack {pack_id!r}. Available: {available}")

    click.echo(p.prompt)
    click.echo("")
    click.echo(
        "This command only prints the prompt. "
        "To run it, cd into the target repo and use `openshard tui` or `openshard run`."
    )


@packs.command("run")
@click.argument("pack_id")
@click.option("--context", "extra_context", default=None, metavar="TEXT", help="Additional context appended to the pack prompt.")
@click.option("--write", is_flag=True, default=False, help="Write generated files to disk.")
@click.option("--verify", is_flag=True, default=False, help="Run verification after writing (requires --write).")
@click.option("--dry-run", "dry_run", is_flag=True, default=False, help="Preview without executing.")
@click.option(
    "--workflow",
    type=click.Choice(["auto", "direct", "staged", "native", "opencode", "claude-code", "codex"], case_sensitive=False),
    default=None,
    help="Override the pack's recommended workflow.",
)
@click.pass_context
def packs_run(ctx: click.Context, pack_id: str, extra_context: str | None, write: bool, verify: bool, dry_run: bool, workflow: str | None) -> None:
    """Run workflow pack PACK_ID."""
    from openshard.workflow_packs.packs import get_pack, load_packs

    try:
        p = get_pack(pack_id)
    except KeyError:
        available = ", ".join(pk.id for pk in load_packs())
        raise click.ClickException(f"Unknown pack {pack_id!r}. Available: {available}")

    task = p.prompt
    if p.execution_prompt_suffix:
        task = task + p.execution_prompt_suffix
    if extra_context:
        task = f"{task}\n\nContext: {extra_context}"

    resolved_workflow: str | None = workflow or (p.workflow if p.workflow else None)

    click.echo(f"\nPack:     {p.title}")
    click.echo(f"Category: {p.category}")
    if p.safety_notes:
        click.echo(f"Safety:   {p.safety_notes}")
    if resolved_workflow:
        click.echo(f"Workflow: {resolved_workflow}")
    click.echo("")

    ctx.invoke(run, task=task, write=write, verify=verify, dry_run=dry_run, workflow=resolved_workflow)


@cli.group()
def adapters() -> None:
    """External adapter utilities."""


@adapters.command("doctor")
def adapters_doctor() -> None:
    """Check external adapter availability and show setup guidance."""
    from openshard.execution.opencode_adapter import detect_opencode

    click.echo("\nOpenShard Adapter Doctor\n")
    click.echo("OpenCode")
    avail = detect_opencode()
    if avail.available:
        click.echo("  Status:  detected")
        click.echo(f"  Path:    {avail.path}")
    else:
        click.echo("  Status:  not installed")
        click.echo(f"  Reason:  {avail.reason}")
        click.echo("  Install options:")
        for opt in avail.install_guidance:
            click.echo(f"    {opt}")
        click.echo("  After installing, verify with:")
        click.echo("    opencode --version")
        click.echo("    openshard adapters doctor")
    click.echo("")


@cli.group()
def session() -> None:
    """Local session utilities."""


@session.command("infer")
@click.option(
    "--path",
    default=None,
    help="Override base directory (default: current working directory).",
)
def session_infer(path: str | None) -> None:
    """Infer behavioural signals from session events and write to session_signals.jsonl."""
    from openshard.history.session_signals import run_inference

    base_path = Path(path) if path else None
    signals = run_inference(base_path)
    click.echo(f"Inferred {len(signals)} signal(s).")


@cli.group("config")
def config_cmd() -> None:
    """Configuration utilities."""


@config_cmd.command("show")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
def config_show(as_json: bool) -> None:
    """Show the active configuration with secrets redacted."""
    import yaml

    from openshard.config import onboarding as ob

    config, valid, _ = load_config_safe()
    safe = ob.redact(config)

    if as_json:
        click.echo(json.dumps(safe, indent=2))
        return

    if not valid:
        click.echo("Warning: config could not be parsed; showing safe defaults.\n")
    click.echo(yaml.safe_dump(safe, sort_keys=False, default_flow_style=False).rstrip())


@config_cmd.command("set-owner")
@click.argument("owner", required=False)
@click.option("--clear", is_flag=True, default=False, help="Remove the configured owner.")
@click.option("--repo", "repo_scope", is_flag=True, default=False,
              help="Write this repository's config instead of the user-global ~/.openshard/config.yml.")
def config_set_owner(owner: str | None, clear: bool, repo_scope: bool) -> None:
    """Set the explicit owner stamped on new Receipts (identity.owner).

    Written to the user-global config by default, or to this repository's
    config with --repo (a repository value wins). Never inferred from git or
    organisation metadata; Receipts already recorded keep their owner.
    """
    from openshard.adapters.claude_mcp_install import find_repo_root
    from openshard.config.settings import (
        clean_owner,
        config_search_path,
        user_config_path,
        write_identity_owner,
    )

    if clear == bool(owner):
        raise click.UsageError("Give an owner name, or --clear (not both).")
    value: str | None = None
    if not clear:
        value = clean_owner(owner)
        if value is None or value != " ".join(str(owner).split()):
            raise click.UsageError("Owner must be plain text up to 120 characters (no paths or secret-like values).")
    if repo_scope:
        root = find_repo_root(Path.cwd())
        home = Path.home().resolve()
        if root is None or home == root.resolve() or home.is_relative_to(root.resolve()):
            # Never the home directory (or above it), even when that is itself a git repository.
            raise click.UsageError("--repo needs to run inside a project repository.")
        path = config_search_path(root)
        if not path.exists() and (root / "config.yml").exists():
            raise click.UsageError(
                f"{root / 'config.yml'} is this repository's config; a new {path} would replace it. "
                "Add identity.owner to config.yml by hand, or set the owner user-globally (no --repo).")
    else:
        path = user_config_path()
    if path.exists():
        click.echo(f"Note: {path} is rewritten; YAML comments in it are not preserved.", err=True)
    try:
        written = write_identity_owner(path, value)
    except (OSError, ValueError) as exc:
        raise click.ClickException(f"Could not update {path}: {exc}") from exc
    scope = "repository" if repo_scope else "user"
    if value is None:
        click.echo(f"Owner cleared from the {scope} config ({written}).")
    else:
        click.echo(f"Owner set to {value!r} in the {scope} config ({written}). New Receipts are stamped with it.")


# Historical Ingestion v1 (``openshard ingest``); defined in its own module.
from openshard.cli.eval_cmd import eval as eval_group  # noqa: E402
from openshard.cli.import_cmd import import_group  # noqa: E402
from openshard.cli.ingest import ingest_group  # noqa: E402
from openshard.cli.insights_cmd import insights_group  # noqa: E402
from openshard.cli.learn_cmd import learn_group  # noqa: E402
from openshard.cli.login_cmd import login_cmd  # noqa: E402
from openshard.cli.mcp_cmd import mcp_group  # noqa: E402
from openshard.cli.models_cmd import models as models_group  # noqa: E402
from openshard.cli.models_cmd import roster_cmd  # noqa: E402
from openshard.cli.osn_cmd import osn_group  # noqa: E402
from openshard.cli.remote_cmd import remote_group  # noqa: E402
from openshard.cli.stats_cmd import stats_group  # noqa: E402
from openshard.cli.usage_cmd import usage_group  # noqa: E402

cli.add_command(capture_group)
cli.add_command(apply_last)
cli.add_command(apply_receipts_cmd)
cli.add_command(candidates_last)
cli.add_command(checkpoints_cmd)
cli.add_command(diff_last)
cli.add_command(resume_last)
cli.add_command(feedback_group)
cli.add_command(feedback_stats)
cli.add_command(memory_group)
cli.add_command(note_cmd)
cli.add_command(export_failure_memory)
cli.add_command(export_interactions)
cli.add_command(export_runs)
cli.add_command(failure_memory_cmd)
cli.add_command(interactions_cmd)
cli.add_command(demo)
cli.add_command(demo_run)
cli.add_command(connect_cmd)
cli.add_command(doctor)
cli.add_command(grok_bot_group)
cli.add_command(hooks_group)
cli.add_command(init)
cli.add_command(setup_cmd)
cli.add_command(sync_group)
cli.add_command(telemetry_group)
cli.add_command(wrap_group)
cli.add_command(eval_group)
cli.add_command(ingest_group)
cli.add_command(import_group)
cli.add_command(insights_group)
cli.add_command(mcp_group)
cli.add_command(models_group)
cli.add_command(osn_group)
cli.add_command(remote_group)
cli.add_command(roster_cmd)
cli.add_command(stats_group)
cli.add_command(learn_group)
cli.add_command(usage_group)
cli.add_command(login_cmd)

from openshard.cli.ci_commands import register_ci_commands  # noqa: E402
from openshard.cli.plugin_cmd import hooks_claude_spool, plugin_group  # noqa: E402
from openshard.cli.signing_cmd import keys_group  # noqa: E402
from openshard.cli.verdict_cmd import verdict_cmd  # noqa: E402
from openshard.cli.workflow_cmd import workflow_group  # noqa: E402

cli.add_command(plugin_group)
hooks_group.add_command(hooks_claude_spool)
cli.add_command(workflow_group)
cli.add_command(keys_group)
cli.add_command(verdict_cmd)

from openshard.cli.control_cmd import control_group  # noqa: E402
from openshard.cli.guard_cmd import guard_group  # noqa: E402

cli.add_command(guard_group)
cli.add_command(control_group)
register_ci_commands(ci_group)

if __name__ == "__main__":
    from openshard.cli.entrypoint import _harden_stdio_encoding

    _harden_stdio_encoding()
    cli()
