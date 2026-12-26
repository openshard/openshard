"""``openshard eval``: run evaluation tasks, compare models on them, and turn a run into a new one."""

from __future__ import annotations

import datetime
import json
import tempfile
from pathlib import Path

import click

from openshard.cli.run_entries import load_latest_run as _load_latest_run
from openshard.cli.shared import _machine_envelope, _safe_output_display
from openshard.evals.registry import load_eval_tasks
from openshard.evals.runner import append_eval_result, run_eval_task
from openshard.run.pipeline import _LOG_PATH, _copy_cwd_to_workspace


@click.group(invoke_without_command=True)
@click.pass_context
def eval(ctx: click.Context):
    """Eval harness commands."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@eval.command("list")
@click.option("--suite", default="basic", show_default=True, help="Eval suite to list.")
def eval_list(suite: str):
    """List available eval tasks."""
    from openshard.evals.registry import load_eval_tasks

    try:
        tasks = load_eval_tasks(suite)
    except FileNotFoundError as exc:
        raise click.ClickException(str(exc))

    col_id = 24
    col_title = 40
    header = f"  {'id':<{col_id}}  {'title':<{col_title}}  category"
    click.echo(header)
    click.echo("  " + "-" * (len(header) - 2))
    for task in tasks:
        tid = task.id if len(task.id) <= col_id else task.id[: col_id - 1] + "..."
        ttitle = task.title if len(task.title) <= col_title else task.title[: col_title - 1] + "..."
        click.echo(f"  {tid:<{col_id}}  {ttitle:<{col_title}}  {task.category}")


@eval.command("validate")
@click.option("--suite", default="basic", show_default=True, help="Eval suite to validate.")
def eval_validate(suite: str):
    """Validate that all eval tasks in a suite load correctly."""
    from openshard.evals.registry import load_eval_tasks

    try:
        tasks = load_eval_tasks(suite)
    except FileNotFoundError as exc:
        raise click.ClickException(str(exc))

    errors: list[str] = []
    for task in tasks:
        if not task.prompt.strip():
            errors.append(f"{task.id}: prompt.txt is empty")

    if errors:
        for err in errors:
            click.echo(f"FAIL  {err}")
        raise click.ClickException(f"{len(errors)} task(s) failed validation.")

    click.echo(f"OK  {len(tasks)} task(s) passed validation for suite '{suite}'.")


@eval.command("run")
@click.option("--suite", default="basic", show_default=True, help="Eval suite to run.")
@click.option(
    "--model",
    default="anthropic/claude-haiku-4-5-20251001",
    show_default=True,
    help="Model for execution.",
)
def eval_run(suite: str, model: str):
    """Run all eval tasks in a suite and report pass/fail."""
    import tempfile

    from openshard.evals.registry import load_eval_tasks
    from openshard.evals.runner import append_eval_result, run_eval_task
    from openshard.run.pipeline import _copy_cwd_to_workspace

    try:
        tasks = load_eval_tasks(suite)
    except FileNotFoundError as exc:
        raise click.ClickException(str(exc))

    log_path = Path(".openshard") / "eval-runs.jsonl"
    passed_count = failed_count = 0

    for task in tasks:
        with tempfile.TemporaryDirectory(prefix=f"openshard-eval-{task.id}-") as tmp:
            workspace = Path(tmp)
            _copy_cwd_to_workspace(workspace)
            result = run_eval_task(task, model=model, suite=suite, workspace_root=workspace)
        append_eval_result(result, log_path)
        status = "PASS" if result.passed else "FAIL"
        extra = f"  ({result.error})" if result.error else ""
        click.echo(f"{status}  {task.id:<28}  {result.duration_seconds:.1f}s{extra}")
        if result.passed:
            passed_count += 1
        else:
            failed_count += 1

    click.echo(f"\n{passed_count} passed, {failed_count} failed  — results in {log_path}")
    if failed_count:
        raise SystemExit(1)


@eval.command("compare")
@click.option("--suite", default="basic", show_default=True, help="Eval suite to run.")
@click.option("--models", required=True, help="Comma-separated list of model slugs.")
def eval_compare(suite: str, models: str):
    """Run an eval suite across multiple models and print a comparison summary."""
    model_list = [m.strip() for m in models.split(",") if m.strip()]
    if not model_list:
        raise click.ClickException("--models must contain at least one model slug.")

    try:
        tasks = load_eval_tasks(suite)
    except FileNotFoundError as exc:
        raise click.ClickException(str(exc))

    log_path = Path(".openshard") / "eval-runs.jsonl"
    click.echo(f"\nRunning suite '{suite}' ({len(tasks)} tasks) across {len(model_list)} model(s)...\n")

    results_by_model: dict[str, list] = {}

    for model in model_list:
        click.echo(f"[{model}]")
        model_results = []
        for task in tasks:
            with tempfile.TemporaryDirectory(prefix=f"openshard-eval-{task.id}-") as tmp:
                workspace = Path(tmp)
                _copy_cwd_to_workspace(workspace)
                result = run_eval_task(task, model=model, suite=suite, workspace_root=workspace)
            append_eval_result(result, log_path)
            status = "PASS" if result.passed else "FAIL"
            extra = f"  ({result.error})" if result.error else ""
            click.echo(f"  {status}  {task.id:<28}  {result.duration_seconds:.1f}s{extra}")
            model_results.append(result)
        results_by_model[model] = model_results
        click.echo()

    all_results = [r for rs in results_by_model.values() for r in rs]
    show_tokens = any(r.total_tokens > 0 for r in all_results)

    header = f"{'Model':<44} {'Runs':>4}  {'Pass':>4}  {'Fail':>4}  {'Rate':>7}  {'Avg Dur':>8}"
    if show_tokens:
        header += f"  {'Avg Tok':>8}"
    header += f"  {'Unsafe':>6}"
    click.echo(header)

    any_failures = False
    for model, model_results in results_by_model.items():
        runs = len(model_results)
        passed_count = sum(1 for r in model_results if r.passed)
        failed_count = runs - passed_count
        if failed_count:
            any_failures = True
        rate = passed_count / runs * 100 if runs else 0.0
        avg_dur = sum(r.duration_seconds for r in model_results) / runs if runs else 0.0
        unsafe = sum(len(r.unsafe_files) for r in model_results)
        row = f"{model:<44} {runs:>4}  {passed_count:>4}  {failed_count:>4}  {rate:>6.1f}%  {avg_dur:>7.1f}s"
        if show_tokens:
            avg_tok = sum(r.total_tokens for r in model_results) / runs if runs else 0.0
            row += f"  {avg_tok:>8.0f}"
        row += f"  {unsafe:>6}"
        click.echo(row)

    click.echo(f"\nResults appended to {log_path}")

    if len(model_list) > 1:
        from openshard.evals.stats import rank_models
        ranking = rank_models(results_by_model)
        click.echo("\n[ranking]")
        if all(entry.pass_count == 0 for entry in ranking):
            click.echo("  no passing runs; cost-per-pass ranking unavailable")
        else:
            for entry in ranking:
                pass_pct = f"{entry.pass_rate:.0%}"
                cost_str = f"${entry.cost_per_pass:.4f}" if entry.cost_per_pass is not None else "-"
                tok_str = f"{entry.avg_tokens:,.0f}" if entry.avg_tokens is not None else "-"
                click.echo(
                    f"  {entry.rank}. {entry.model:<44}"
                    f"  pass: {pass_pct:>4}"
                    f"  cost/pass: {cost_str:<10}"
                    f"  avg tokens: {tok_str:>7}"
                    f"  avg dur: {entry.avg_duration:.1f}s"
                    f"  unsafe: {entry.unsafe_count}"
                )

    if any_failures:
        raise SystemExit(1)


@eval.command("report")
@click.option("--suite", default=None, help="Filter by eval suite name.")
@click.option("--model", default=None, help="Filter by model slug.")
def eval_report(suite: str | None, model: str | None):
    """Summarize eval run results from .openshard/eval-runs.jsonl."""
    import collections

    log_path = Path(".openshard") / "eval-runs.jsonl"

    if not log_path.exists():
        click.echo("No eval runs found. Run `openshard eval run` first.")
        return

    records: list[dict] = []
    for raw in log_path.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            records.append(json.loads(raw))
        except json.JSONDecodeError:
            continue

    if suite:
        records = [r for r in records if r.get("suite") == suite]
    if model:
        records = [r for r in records if r.get("model") == model]

    if not records:
        click.echo("No records match the given filters.")
        return

    total = len(records)
    passed = sum(1 for r in records if r.get("passed"))
    failed = total - passed
    pass_rate = passed / total * 100
    avg_dur = sum(r.get("duration_seconds", 0) for r in records) / total

    tokens = [r.get("total_tokens", 0) for r in records]
    show_tokens = any(t > 0 for t in tokens)
    avg_tok = sum(tokens) / total if show_tokens else 0

    unsafe_count = sum(len(r.get("unsafe_files", [])) for r in records)

    parts = []
    if suite:
        parts.append(f"suite={suite}")
    if model:
        parts.append(f"model={model}")
    header_suffix = "  " + "  ".join(parts) if parts else ""

    click.echo(f"Eval Report{header_suffix}")
    click.echo("-" * 42)
    click.echo(f"  Total runs:    {total}")
    click.echo(f"  Passed:        {passed}  ({pass_rate:.1f}%)")
    click.echo(f"  Failed:        {failed}")
    click.echo(f"  Avg duration:  {avg_dur:.1f}s")
    if show_tokens:
        click.echo(f"  Avg tokens:    {avg_tok:.0f}")
    click.echo(f"  Unsafe files:  {unsafe_count}")

    by_task: dict[str, list[dict]] = collections.defaultdict(list)
    for r in records:
        by_task[r.get("task_id", "unknown")].append(r)

    click.echo("\nBy task:")
    for tid in sorted(by_task):
        grp = by_task[tid]
        p = sum(1 for r in grp if r.get("passed"))
        n = len(grp)
        pct = p / n * 100
        click.echo(f"  {tid:<28}  {p}/{n}  ({pct:.1f}%)")

    by_model: dict[str, list[dict]] = collections.defaultdict(list)
    for r in records:
        by_model[r.get("model", "unknown")].append(r)

    click.echo("\nBy model:")
    for mdl in sorted(by_model):
        grp = by_model[mdl]
        p = sum(1 for r in grp if r.get("passed"))
        n = len(grp)
        pct = p / n * 100
        click.echo(f"  {mdl:<44}  {p}/{n}  ({pct:.1f}%)")


@eval.command("stats")
@click.option("--suite", default=None, help="Filter by suite name.")
@click.option("--model", default=None, help="Filter by model slug.")
@click.option("--task", default=None, help="Filter by task_id.")
@click.option("--by-category", is_flag=True, default=False, help="Group results by task category.")
def eval_stats(suite: str | None, model: str | None, task: str | None, by_category: bool):
    """Show grouped pass/fail stats from .openshard/eval-runs.jsonl."""
    from openshard.evals.stats import (
        EVAL_RUNS_PATH,
        compute_category_stats,
        compute_eval_stats,
        load_eval_runs,
    )

    records = load_eval_runs(Path.cwd() / EVAL_RUNS_PATH)

    if by_category:
        from openshard.evals.registry import build_category_map

        suites = {r["suite"] for r in records if r.get("suite")}
        if suite:
            suites = {suite} & suites
        category_maps: dict[str, dict[str, str]] = {}
        for s in suites:
            try:
                category_maps[s] = build_category_map(s)
            except FileNotFoundError:
                category_maps[s] = {}

        rows = compute_category_stats(records, category_maps, suite=suite, model=model, task=task)

        if not rows:
            click.echo("No eval results found.")
            return

        click.echo("\n[eval stats --by-category]")
        parts = []
        if suite:
            parts.append(f"suite: {suite}")
        if model:
            parts.append(f"model: {model}")
        if task:
            parts.append(f"task: {task}")
        if parts:
            click.echo("  " + "  ".join(parts))

        header = (
            f"  {'suite':<10}  {'category':<12}  {'model':<44}"
            f"  {'runs':>5}  {'pass':>5}  {'fail':>5}  {'pass%':>6}"
            f"  {'avg_dur':>8}  {'avg_tokens':>11}  {'cost/pass':>10}  {'unsafe':>7}"
        )
        click.echo(f"\n{header}")
        for s in rows:
            tok = f"{s.avg_total_tokens:,.0f}" if s.avg_total_tokens is not None else "-"
            cpp = f"${s.cost_per_pass:.4f}" if s.cost_per_pass is not None else "-"
            click.echo(
                f"  {s.suite:<10}  {s.category:<12}  {s.model:<44}"
                f"  {s.run_count:>5}  {s.pass_count:>5}  {s.fail_count:>5}  {s.pass_rate:>5.0%}"
                f"  {s.avg_duration:>7.1f}s  {tok:>11}  {cpp:>10}  {s.unsafe_file_count:>7}"
            )

        total_runs = sum(s.run_count for s in rows)
        total_pass = sum(s.pass_count for s in rows)
        total_fail = sum(s.fail_count for s in rows)
        overall_rate = total_pass / total_runs if total_runs else 0.0
        click.echo(f"\n  total: {total_runs} runs  pass: {total_pass}  fail: {total_fail}  pass rate: {overall_rate:.0%}")
        return

    rows = compute_eval_stats(records, suite=suite, model=model, task=task)  # type: ignore[assignment]  # rows is list[EvalStats] here; earlier assignment was list[CategoryStats]

    if not rows:
        click.echo("No eval results found.")
        return

    click.echo("\n[eval stats]")
    parts = []
    if suite:
        parts.append(f"suite: {suite}")
    if model:
        parts.append(f"model: {model}")
    if task:
        parts.append(f"task: {task}")
    if parts:
        click.echo("  " + "  ".join(parts))

    header = (
        f"  {'suite':<10}  {'model':<44}  {'task_id':<24}"
        f"  {'runs':>5}  {'pass':>5}  {'fail':>5}  {'pass%':>6}"
        f"  {'avg_dur':>8}  {'avg_tokens':>11}  {'unsafe':>7}"
    )
    click.echo(f"\n{header}")
    for s in rows:
        tok = f"{s.avg_total_tokens:,.0f}" if s.avg_total_tokens is not None else "-"
        click.echo(
            f"  {s.suite:<10}  {s.model:<44}  {s.task_id:<24}"  # type: ignore[attr-defined]  # s is EvalStats (has task_id); mypy infers CategoryStats from earlier rows assignment
            f"  {s.run_count:>5}  {s.pass_count:>5}  {s.fail_count:>5}  {s.pass_rate:>5.0%}"
            f"  {s.avg_duration:>7.1f}s  {tok:>11}  {s.unsafe_file_count:>7}"
        )

    total_runs = sum(s.run_count for s in rows)
    total_pass = sum(s.pass_count for s in rows)
    total_fail = sum(s.fail_count for s in rows)
    overall_rate = total_pass / total_runs if total_runs else 0.0
    click.echo(f"\n  total: {total_runs} runs  pass: {total_pass}  fail: {total_fail}  pass rate: {overall_rate:.0%}")


# Default location for locally-generated eval cases (sibling of eval-runs.jsonl).
_GENERATED_EVALS_DIR = Path(".openshard") / "evals" / "generated"


def _resolve_eval_output_path(
    eval_id: str, output: str | None
) -> tuple[Path, list[str]]:
    """Resolve the write target for an eval case, falling back when unsafe.

    Returns (path, warnings). A custom ``--output`` is honoured only when it is a
    safe relative path (no absolute/drive prefix, no ``..`` traversal); otherwise
    we fall back to the default generated location and record a warning. The
    eval id is already sanitised by the caller, so the default path never embeds
    unsanitised shard/task data.
    """
    default_path = Path.cwd() / _GENERATED_EVALS_DIR / f"{eval_id}.json"
    if not output:
        return default_path, []

    candidate = Path(output)
    normalized = output.replace("\\", "/")
    is_absolute = (
        candidate.is_absolute()
        or normalized.startswith("/")  # POSIX-absolute, even when run on Windows
        or (len(normalized) > 1 and normalized[1] == ":")  # drive-letter prefix
    )
    has_traversal = ".." in candidate.parts
    if is_absolute or has_traversal:
        return (
            default_path,
            ["Ignored unsafe --output path; wrote to default location instead."],
        )
    return Path.cwd() / candidate, []


def _write_eval_case(path: Path, case: dict, force: bool) -> None:
    """Write the eval case JSON to ``path``. Raises on collision unless ``force``."""
    if path.exists() and not force:
        raise FileExistsError(str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(case, indent=2) + "\n", encoding="utf-8")


@eval.command("create-from-last")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Machine-readable output (valid JSON only).")
@click.option("--output", "output", default=None,
              help="Write the eval case to this relative path instead of the default.")
@click.option("--force", is_flag=True, default=False,
              help="Overwrite the output file if it already exists.")
def eval_create_from_last(as_json: bool, output: str | None, force: bool) -> None:
    """Convert the latest failed/rejected/partial Shard into a safe eval case.

    Local, deterministic, receipt-based. Reads the most recent run from history,
    classifies it with the failure taxonomy, and — only when it carries a
    failure/correction signal — writes a redacted, versioned eval-case JSON file
    under .openshard/evals/generated/. No network, no model calls; no secrets,
    raw file contents, diffs, transcripts, error messages, or absolute paths leak.
    """
    from openshard.evals.case_builder import build_eval_case, is_eligible
    from openshard.history.failures import classify_failure
    from openshard.history.shard_contract import build_shard_receipt

    command = "eval create-from-last"
    log_path = Path.cwd() / _LOG_PATH
    latest = _load_latest_run(log_path)

    if latest is None:
        if as_json:
            payload = _machine_envelope(
                command, "not_eligible",
                eval_id=None, source_shard_id=None, failure_category=None,
                output_path_display=None,
                warnings=["No run history found."],
            )
            click.echo(json.dumps(payload, indent=2))
        else:
            click.echo("No eval case created because there is no run history.")
        return

    index, entry = latest
    receipt = build_shard_receipt(entry, index=index)
    classification = classify_failure(entry, receipt)

    if not is_eligible(classification):
        message = (
            "No eval case created because the latest Shard has no "
            "failure/correction signal."
        )
        if as_json:
            payload = _machine_envelope(
                command, "not_eligible",
                shard_id=receipt.shard_id,
                eval_id=None,
                source_shard_id=receipt.shard_id,
                failure_category=classification.category,
                output_path_display=None,
            )
            click.echo(json.dumps(payload, indent=2))
        else:
            click.echo(message)
        return

    created_at = datetime.datetime.now(datetime.UTC).isoformat()
    case = build_eval_case(receipt, classification, created_at)
    eval_id = case["eval_id"]
    target, warnings = _resolve_eval_output_path(eval_id, output)

    try:
        _write_eval_case(target, case, force)
    except FileExistsError:
        display = _safe_output_display(str(target))
        if as_json:
            payload = _machine_envelope(
                command, "error",
                shard_id=receipt.shard_id,
                eval_id=eval_id,
                source_shard_id=receipt.shard_id,
                failure_category=classification.category,
                output_path_display=display,
                warnings=warnings + [f"File already exists: {display}. Use --force to overwrite."],
            )
            click.echo(json.dumps(payload, indent=2))
        else:
            click.echo(f"Eval case not written: {display} already exists. Use --force to overwrite.")
        raise SystemExit(1)
    except OSError as exc:
        display = _safe_output_display(str(target))
        if as_json:
            payload = _machine_envelope(
                command, "error",
                shard_id=receipt.shard_id,
                eval_id=eval_id,
                source_shard_id=receipt.shard_id,
                failure_category=classification.category,
                output_path_display=display,
                warnings=warnings + [f"Could not write eval case to {display}: {type(exc).__name__}."],
            )
            click.echo(json.dumps(payload, indent=2))
        else:
            click.echo(f"Eval case not written: could not write to {display} ({type(exc).__name__}).")
        raise SystemExit(1)

    display = _safe_output_display(str(target))
    if as_json:
        payload = _machine_envelope(
            command, "created",
            shard_id=receipt.shard_id,
            eval_id=eval_id,
            source_shard_id=receipt.shard_id,
            failure_category=classification.category,
            output_path_display=display,
            warnings=warnings,
        )
        click.echo(json.dumps(payload, indent=2))
        return

    click.echo("Created eval case from the latest failed Shard.")
    click.echo(f"  eval id:          {eval_id}")
    click.echo(f"  source shard id:  {receipt.shard_id}")
    click.echo(f"  failure category: {classification.category}")
    click.echo(f"  output:           {display}")
    for warning in warnings:
        click.echo(f"  warning:          {warning}")
