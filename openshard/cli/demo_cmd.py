"""``openshard demo``: examples to look at without setting anything up."""

import json

import click

from openshard.cli.export_cmd import _export_run_entry
from openshard.cli.shared import _machine_envelope


def _demo_default() -> None:
    click.echo("OpenShard demo")
    click.echo("")
    click.echo("This walkthrough shows the main steps OpenShard can follow during a task.")
    click.echo("")
    click.echo("1. Understand the task")
    click.echo("   OpenShard reads your task prompt and decides whether it involves")
    click.echo("   reading (questions, explanations) or writing (code changes, new files).")
    click.echo("")
    click.echo("2. Choose a workflow")
    click.echo("   A workflow is selected — direct (single pass), staged (plan then code),")
    click.echo("   or native (agent loop). You can override this with --workflow.")
    click.echo("")
    click.echo("3. Choose models")
    click.echo("   One or more models are chosen based on task complexity and your config.")
    click.echo("   The planning step typically uses a strong reasoning model.")
    click.echo("")
    click.echo("4. Protect files")
    click.echo("   Read-only tasks (questions, explain, summarise) never write files.")
    click.echo("   Write-guarded paths block accidental changes outside the project root.")
    click.echo("")
    click.echo("5. Record the run")
    click.echo("   Each run is appended to .openshard/runs.jsonl with timing, model,")
    click.echo("   cost, and file counts so you can review history later.")
    click.echo("")
    click.echo("6. Capture feedback")
    click.echo("   After a run you can record feedback with 'openshard feedback accept'.")
    click.echo("   Feedback is stored alongside the run entry.")


def _demo_readonly() -> None:
    click.echo("Scenario: readonly")
    click.echo("")
    click.echo("Read-only tasks are prompts that ask a question or request an explanation")
    click.echo("without asking OpenShard to change anything — for example:")
    click.echo("")
    click.echo('  openshard run "what does openshard/cli/main.py do?"')
    click.echo('  openshard run "explain the pipeline execution flow"')
    click.echo("")
    click.echo("OpenShard detects these tasks automatically and enforces two protections:")
    click.echo("")
    click.echo("  - File writes are blocked. Even if a model returns file changes, they")
    click.echo("    are discarded and a notice is shown.")
    click.echo("  - The model receives an explicit instruction not to return file changes.")
    click.echo("")
    click.echo("File protection behaviour")
    click.echo("  The write guard is enforced regardless of the --write flag.")
    click.echo("  This means a read-only task cannot accidentally write files even if")
    click.echo("  you pass --write on the command line.")


def _demo_tier_dispatch() -> None:
    click.echo("Scenario: tier-dispatch")
    click.echo("")
    click.echo("Tier dispatch is a model selection strategy where the routing stage")
    click.echo("assigns each part of a task to a tier (fast, standard, capable),")
    click.echo("then resolves those tier names to actual model IDs before execution.")
    click.echo("")
    click.echo("Model plan / dispatch")
    click.echo("  Planning usually uses the strongest reasoning model because it decides")
    click.echo("  how the task should be handled.")
    click.echo("  A work model is then dispatched for the main task. For standard tasks")
    click.echo("  this can be a balanced model like GLM-5.1; for harder tasks it can be")
    click.echo("  a stronger model.")
    click.echo("")
    click.echo("  To enable tier dispatch on a run:")
    click.echo('    openshard run "your task" --experimental-tier-dispatch')
    click.echo("")
    click.echo("  The dispatch decision is recorded in the run log and visible at:")
    click.echo("    openshard last --more")


def _demo_feedback() -> None:
    click.echo("Scenario: feedback")
    click.echo("")
    click.echo("After each run you can attach developer feedback to the run entry.")
    click.echo("This lets you track which tasks and models produced good results.")
    click.echo("")
    click.echo("Developer feedback capture")
    click.echo("  Record an outcome for the most recent run:")
    click.echo("")
    click.echo("    openshard feedback accept")
    click.echo("    openshard feedback retry --reason \"...\"")
    click.echo("    openshard feedback reject --reason \"...\"")
    click.echo("")
    click.echo("  Add a reason to explain the outcome:")
    click.echo('    openshard feedback retry --reason "output was close but missed edge case"')
    click.echo("")
    click.echo("  Feedback is stored in .openshard/runs.jsonl alongside the run entry.")
    click.echo("  You can view it with 'openshard last --more'.")


@click.group("demo", invoke_without_command=True)
@click.option(
    "--scenario",
    type=click.Choice(["readonly", "tier-dispatch", "feedback"], case_sensitive=False),
    default=None,
    help="Show a focused walkthrough for a specific scenario.",
)
@click.pass_context
def demo(ctx: click.Context, scenario: str | None) -> None:
    """Show a walkthrough of OpenShard concepts and common scenarios."""
    if ctx.invoked_subcommand is not None:
        # A subcommand (e.g. `demo shard`) will run; the scenario walkthrough
        # only applies to the bare `openshard demo` invocation.
        return
    if scenario is None:
        _demo_default()
    elif scenario.lower() == "readonly":
        _demo_readonly()
    elif scenario.lower() == "tier-dispatch":
        _demo_tier_dispatch()
    else:
        _demo_feedback()


# A realistic, in-memory example Shard used only by `openshard demo shard`. It is
# never written to history and never triggers a model, provider, or API key. The
# fields are tuned so the run lands in the "good" trust band: a completed,
# verified, single-file fix whose receipt has a few recommended gaps and a dirty
# repo. The model id is a real registry entry; nothing here implies live access.
_DEMO_SHARD_ENTRY: dict = {
    "schema_version": "1.2",
    "timestamp": "2026-01-01T00:00:00Z",
    "task": "Fix a failing test",
    "execution_model": "anthropic/claude-sonnet-4.6",
    "execution_profile": "native_light",
    "routing_category": "standard",
    "routing_rationale": "standard bug fix",
    "routing_selected_model": "anthropic/claude-sonnet-4.6",
    "routing_selected_provider": "anthropic",
    "estimated_cost": 0.0123,
    "prompt_tokens": 1200,
    "completion_tokens": 300,
    "total_tokens": 1500,
    "files_created": 0,
    "files_updated": 1,
    "files_deleted": 0,
    "files_detail": [
        {"path": "src/calculator.py", "change_type": "update",
         "summary": "Corrected off-by-one in range check"},
    ],
    "verification_attempted": True,
    "verification_passed": True,
    "osn_verification_contract": {
        "enabled": True,
        "status": "passed",
        "manual_review_required": False,
        "summary": "All checks passed",
        "returncode": 0,
        "duration_seconds": 4.2,
        "raw_output_stored": False,
    },
    "git_branch": "demo/fix-failing-test",
    "git_dirty": True,
    "run_timeline": [
        {"event_type": "stage", "label": "Planning", "status": "completed"},
        {"event_type": "stage", "label": "Implementation", "status": "completed"},
        {"event_type": "stage", "label": "Verification", "status": "completed"},
    ],
    "duration_seconds": 12.4,
    "summary": "Fixed the failing test in one file; checks passed.",
}

_DEMO_NEXT_COMMANDS: list[str] = [
    'openshard repo plan "review this repo"',
    'openshard run "fix a small bug" --verify',
    "openshard last",
    "openshard proof last",
    "openshard trust last",
]


def _demo_shard_artifacts():
    """Build the in-memory demo Shard and its receipt/proof/quality/trust views.

    Pure and offline: no API key, no model call, no disk read or write. Returns a
    tuple of ``(entry, receipt, contract, quality, trust)`` so the human and JSON
    branches share a single source of truth.
    """
    from openshard.history.proof_contract import build_shard_proof_contract
    from openshard.history.shard_contract import build_shard_receipt
    from openshard.history.shard_quality import build_shard_quality_summary
    from openshard.history.shard_schema import coerce_shard_entry
    from openshard.history.trust_score import evaluate_trust_score

    entry = coerce_shard_entry(dict(_DEMO_SHARD_ENTRY))
    receipt = build_shard_receipt(entry, index=0)
    contract = build_shard_proof_contract(entry)
    quality = build_shard_quality_summary(entry, receipt)
    # interaction_event_types=[] keeps this fully in-memory: the disk-reading
    # interaction loader is never touched for the demo.
    trust = evaluate_trust_score(entry, receipt, interaction_event_types=[])
    return entry, receipt, contract, quality, trust


def _demo_shard_human_lines(receipt, contract, quality, trust) -> list[str]:
    """Render the plain-language demo walkthrough as a list of lines."""
    from openshard.history.shard_contract import verified_label

    unsafe_count = int(quality.get("unsafe_findings_count") or 0)
    unsafe_display = "none" if unsafe_count == 0 else str(unsafe_count)
    lines = [
        "OpenShard demo",
        "",
        "This is what OpenShard records after an AI coding run.",
        "",
        "Receipt:",
        f"  Task: {receipt.task_full}",
        "  Status: completed",
        f"  Files changed: {receipt.files_changed}",
        f"  Verification: {verified_label(receipt)}",
        "",
        "Proof:",
        f"  Status: {contract.get('overall_status', 'unknown')}",
        f"  Required proof: {quality.get('required_proof', 'unknown')}",
        f"  Unsafe findings: {unsafe_display}",
        "",
        "Trust:",
        f"  Band: {trust.band}",
        f"  Score: {trust.score}/100",
        "",
        "What this means:",
        '  OpenShard does not just say "the agent changed code."',
        "  It records what happened, what was checked, and whether the proof is",
        "  good enough to rely on.",
        "",
        "  Receipt is what happened, and who observed it.",
        "  Proof is whether the saved record is complete enough to use as evidence.",
        "  Trust is a heuristic over the recorded proof signals, not a safety guarantee.",
        "  A Shard is the saved proof record for one AI coding run.",
        "",
        "Try next:",
    ]
    lines.extend(f"  {cmd}" for cmd in _DEMO_NEXT_COMMANDS)
    return lines


@demo.command("shard")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Machine-readable output (valid JSON only).")
def demo_shard(as_json: bool) -> None:
    """Show a realistic example Shard and explain the OpenShard loop.

    Needs no API key, makes no model call, reads no real repo, and never writes
    run history. The Receipt, Proof, and Trust values are produced by the same
    builders used by real runs, so the example is genuine rather than faked.
    """
    entry, receipt, contract, quality, trust = _demo_shard_artifacts()

    if as_json:
        from openshard.history.verification_truth import interpret_receipt

        compact_receipt = {
            "task": receipt.task_full,
            "status": "completed",
            "files_changed": receipt.files_changed,
            "verification": receipt.verification_status,
            "verification_truth": interpret_receipt(receipt).to_dict(),
        }
        payload = _machine_envelope(
            "demo shard", "ok", shard_id=receipt.shard_id,
            demo=True,
            run=_export_run_entry(entry, include_timeline=True, receipt=receipt),
            receipt=compact_receipt,
            proof_contract=contract,
            shard_quality=quality,
            trust={
                "score": trust.score,
                "band": trust.band,
                "penalties": [
                    {"code": p.code, "points": p.points, "reason": p.reason}
                    for p in trust.penalties
                ],
            },
            next_commands=list(_DEMO_NEXT_COMMANDS),
        )
        click.echo(json.dumps(payload, indent=2))
        return

    for line in _demo_shard_human_lines(receipt, contract, quality, trust):
        click.echo(line)


def _demo_run() -> None:
    click.echo("Task: Add rate limiting to the API gateway")
    click.echo("")
    click.echo("Execution")
    click.echo("  Mode: Run")
    click.echo("")
    click.echo("Routing")
    click.echo("  Category: standard")
    click.echo("  Initial candidate: Sonnet 4.6")
    click.echo("  Candidates: 8")
    click.echo("  Workflow: staged")
    click.echo("  Reason: standard coding task")
    click.echo("")
    click.echo("Model plan")
    click.echo("  Planning: Sonnet 4.6")
    click.echo("  Work: GLM-5.1")
    click.echo("  Validator: Sonnet 4.6 (reserved)")
    click.echo("")
    click.echo("Dispatch")
    click.echo("  Applied: yes")
    click.echo("  Source: demo")
    click.echo("  Work model: GLM-5.1")
    click.echo("  Initial candidate: Sonnet 4.6")
    click.echo("")
    click.echo("Verification")
    click.echo("  Name: tests")
    click.echo("  Safety: safe")
    click.echo("  Source: demo")
    click.echo("  Command: python -m pytest")
    click.echo("")
    click.echo("Time: 9.5s   Cost: $0.0133")
    click.echo("Feedback: openshard feedback accept")


@click.command("demo-run")
def demo_run() -> None:
    """Show a realistic sample run without making provider calls or writing files."""
    _demo_run()
