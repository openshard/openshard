"""Privacy-bounded dict projections of canonical history objects.

One place defines what a ``Shard`` / ``ShardReceipt`` / ``RelevantMatch``
looks like when it crosses a machine boundary -- the local MCP server
(``openshard.mcp.server``) and the CLI ``--json`` surfaces of
``openshard history`` / ``openshard context`` all use these same
functions, so the privacy boundary cannot drift between them.

Deliberately omitted everywhere: raw prompts/transcripts, assistant
responses, stdout/stderr (including adapter summaries), diffs, agent
notes, run timelines (free-text/internal traces), environment values, and
any field carrying an absolute filesystem path. Only counts, short
structured findings, and repo-relative file paths already safe to display
in the CLI receipt are included.
"""

from __future__ import annotations

from typing import Any

from openshard.history.query import RecoveryObservation, RelevantAttempt, RelevantMatch, SearchHit
from openshard.history.receipt_evidence import policy_decisions_block
from openshard.history.shard import Shard
from openshard.history.shard_contract import ShardFinding, ShardReceipt
from openshard.history.verification import parse_verification_block

MAX_FILES = 50
MAX_FINDINGS = 20
MAX_TEXT = 300


def truncate_text(text: str | None, limit: int = MAX_TEXT) -> str | None:
    """Bound a short free-text field; ``None``/empty stays ``None``."""
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _completeness_to_dict(block: dict | None) -> dict[str, Any] | None:
    """``{"depth", "status", "reasons": [{kind, count, detail}], "derived"}`` -- static vocabulary only.

    ``depth`` (full/partial/unknown) is how much could be observed;
    ``status`` (complete/incomplete/unknown) whether evidence is known lost.
    """
    if not isinstance(block, dict):
        return None
    reasons = [
        {"kind": str(r.get("kind")), "count": int(r.get("count") or 1), "detail": truncate_text(str(r.get("detail") or ""))}
        for r in (block.get("reasons") or []) if isinstance(r, dict)
    ][:8]
    return {
        "depth": str(block.get("depth") or "unknown"),
        "status": str(block.get("status") or "unknown"),
        "reasons": reasons,
        "derived": bool(block.get("derived")),
    }


def shard_to_dict(shard: Shard) -> dict[str, Any]:
    """Canonical Shard -> bounded dict. Identity/origin only -- no evidence fields."""
    return {
        "shard_id": shard.shard_id,
        "created_at": shard.created_at,
        "task_short": shard.task_short,
        "task_full": shard.task_full,
        "agent": shard.agent,
        "origin": shard.origin,
        "capture_depth": shard.capture_depth,
        "task_id": shard.task_id,
    }


def search_hit_to_dict(hit: SearchHit) -> dict[str, Any]:
    d = shard_to_dict(hit.shard)
    d.update({
        "score": hit.score,
        "matched_fields": list(hit.matched_fields),
        "status": hit.status,
        "repo": hit.repo,
    })
    return d


def finding_to_dict(finding: ShardFinding) -> dict[str, Any]:
    return {
        "severity": finding.severity,
        "message": truncate_text(finding.message),
        "path": finding.path,
        "line": finding.line,
    }


def _line_count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def file_to_dict(raw: dict, *, extended: bool = False) -> dict[str, Any]:
    summary = raw.get("summary")
    attribution = raw.get("attribution")
    out: dict[str, Any] = {
        "path": raw.get("path"),
        "change_type": raw.get("change_type"),
        "summary": truncate_text(summary) if isinstance(summary, str) else None,
        # v0.4.4: agent_reported | git_observed | pre_existing | other_session | other_commit; None for old records.
        "attribution": attribution if isinstance(attribution, str) else None,
    }
    if extended:
        # Per-file git numstat counts (#589); None means not recorded, never 0.
        out["diff_added"] = _line_count(raw.get("lines_added"))
        out["diff_removed"] = _line_count(raw.get("lines_removed"))
        out["binary"] = True if raw.get("binary") is True else None
    return out


def _turn_to_dict(receipt: ShardReceipt) -> dict[str, Any] | None:
    """Which turn of which session a per-turn Receipt covers, with its display label. None otherwise."""
    from openshard.history.receipt_render import turn_label

    label = turn_label(receipt)
    if label is None:
        return None
    session = (receipt.recorded_evidence or {}).get("session") or {}
    return {"label": label, "turn_index": session.get("turn_index"), "session_key": session.get("session_key"),
            "previous_receipt_id": session.get("previous_receipt_id")}


def receipt_to_dict(receipt: ShardReceipt, *, extended: bool = False) -> dict[str, Any]:
    """Canonical ShardReceipt -> bounded, privacy-safe dict.

    The default key set is the MCP ``get_receipt`` contract and is kept
    stable. ``extended=True`` (used by ``openshard history --json``) adds the
    provenance-labelled cost/token fields and the turn-completion status:
    ``model`` stays the display string (``"Not recorded"`` / ``"Unknown"``
    when that is the truth), ``cost_is_estimate`` is always ``True`` whenever
    a cost exists, and token fields are ``None`` unless a provider/agent
    reported them (``tokens_provenance`` says who). The extended form also
    drops Note-severity findings -- that is where free-form ``agent_notes``
    land (see ``history.query``), and a recent-work listing has no need for
    agent prose.
    """
    shard = receipt.shard
    files_raw = receipt.files_detail or [{"path": p} for p in receipt.files_touched]
    findings = receipt.findings if not extended else [f for f in receipt.findings if f.severity != "Note"]

    d: dict[str, Any] = {
        "shard_id": receipt.shard_id,
        "receipt_id": receipt.receipt_id,
        "task_id": receipt.task_id,
        "capture_completeness": _completeness_to_dict(receipt.capture_completeness),
        "integrity": receipt.integrity,
        "run_id": receipt.run_id,
        "attempt_number": receipt.attempt_number,
        "created_at": receipt.created_at,
        "task_short": receipt.task_short,
        "task_full": receipt.task_full,
        "task_title": receipt.task_title,
        "agent": receipt.agent,
        "origin": shard.origin if shard else None,
        "capture_depth": shard.capture_depth if shard else None,
        "model": receipt.model_display,
        "model_stages": _model_stages_to_list(receipt, extended=extended),
        "strategy": receipt.strategy,
        "risk": receipt.risk,
        "sandbox": receipt.sandbox,
        "files_changed": receipt.files_changed,
        "files": [file_to_dict(f, extended=extended) for f in files_raw[:MAX_FILES] if isinstance(f, dict)],
        "changes": receipt.changes,
        "files_excluded": [file_to_dict(f, extended=extended) for f in receipt.files_excluded[:MAX_FILES] if isinstance(f, dict)],
        "diff_added": receipt.diff_added,
        "diff_removed": receipt.diff_removed,
        "checks": receipt.checks_display,
        "status": receipt.status,
        "verification_status": receipt.verification_status or None,
        "verification_reason": truncate_text(receipt.verification_reason) or None,
        "verification_returncode": receipt.verification_returncode,
        "verification_duration_seconds": receipt.verification_duration_seconds,
        "approval": receipt.approval,
        "cost": receipt.cost_display,
        "result": truncate_text(receipt.result),
        "repo": receipt.repo,
        "branch": receipt.branch,
        "git_state": receipt.git_state,
        "duration_seconds": receipt.duration_seconds,
        "context_quality": receipt.context_quality,
        "findings": [finding_to_dict(f) for f in findings[:MAX_FINDINGS]],
    }
    if receipt.files_changed == 0 and (receipt.recorded_evidence or {}).get(
            "git_files_unknown_reason") == "git_diff_unavailable":
        # Git could not list the files and the agent named none: unknown, never 0. Only this reason,
        # which no Receipt had before: the projection is signed, so older Receipts must not change.
        d["files_changed"] = None
        if isinstance(receipt.changes, dict):
            d["changes"] = {**receipt.changes, "git_observed": None}
    # Additive, MCP get_receipt shape only (the extended form carries the same facts in
    # ``session``): per-turn Receipts (docs/per-turn-receipts.md); every other key set is unchanged.
    turn = None if extended else _turn_to_dict(receipt)
    if turn:
        d["turn"] = turn
    if extended:
        d.update({
            "task_completion": receipt.task_completion,
            "cost_usd": receipt.cost_raw,
            "cost_provenance": receipt.cost_provenance,
            "cost_is_estimate": receipt.cost_raw is not None,
            "tokens_input": receipt.tokens_input,
            "tokens_output": receipt.tokens_output,
            "tokens_cache_read": receipt.tokens_cache_read,
            "tokens_cache_creation": receipt.tokens_cache_creation,
            "tokens_provenance": receipt.tokens_provenance,
            # Why diff_added/diff_removed are null (hook capture); None when
            # counted or not stated (the sync envelope omits it then).
            "lines_not_recorded_reason": receipt.lines_not_recorded_reason,
            # Explicit run owner recorded by Core. Never inferred from organisation metadata.
            "owner": receipt.owner,
            # Canonical host/owner/repo (from the record's repo_identity field);
            # ``repo`` above stays the folder name. None when never captured.
            "repo_identity": receipt.repo_identity,
            # Structured verification evidence (history/verification.py).
            "verification": verification_to_dict(receipt.verification),
        })
        d.update(_recorded_evidence_to_dict(receipt))
        # Omit for legacy records: no historical backfill or invented context.
        from openshard.history.correlation import correlation_block

        correlation = correlation_block((receipt.recorded_evidence or {}).get("correlation"))
        if correlation is not None:
            d["correlation"] = correlation
        runtime = (receipt.recorded_evidence or {}).get("runtime_configuration")
        if runtime is not None:
            d["runtime_configuration"] = runtime
        learning = (receipt.recorded_evidence or {}).get("learning")
        if learning is not None:
            d["learning"] = learning
        merge_check = (receipt.recorded_evidence or {}).get("merge_check")
        if merge_check is not None:
            d["merge_check"] = merge_check
        # Absent on Receipts captured before steering capture: never back-filled.
        from openshard.history import agent_control
        from openshard.history import steering as steering_block

        control = agent_control.sync_block((receipt.recorded_evidence or {}).get("agent_control"))
        if control is not None:
            d["agent_control"] = control
        steering = steering_block.sync_block((receipt.recorded_evidence or {}).get("steering"))
        if steering is not None:
            d["steering"] = steering
    return d


def _model_stages_to_list(receipt: ShardReceipt, *, extended: bool) -> list[dict[str, Any]]:
    """``[{stage, model}]``, plus recorded per-stage duration, cost and token usage.

    The extra keys are extended-projection only (the default MCP shape is
    frozen), appear only for stages built from ``stage_runs`` and only when
    that stage recorded a usable number, so records without them keep the
    previous shape exactly.
    """
    evidence = receipt.recorded_evidence or {}
    metrics = evidence.get("model_stage_metrics") or []
    aligned = extended and len(metrics) == len(receipt.model_stages)
    out: list[dict[str, Any]] = []
    for i, (stage, model) in enumerate(receipt.model_stages):
        item: dict[str, Any] = {"stage": stage, "model": model}
        if aligned:
            for key in ("duration_seconds", "cost_usd", "tokens_input", "tokens_output"):
                value = metrics[i].get(key)
                if value is not None:
                    item[key] = value
        out.append(item)
    return out


def _recorded_evidence_to_dict(receipt: ShardReceipt) -> dict[str, Any]:
    """Control / proof / cost evidence Core already stored (history/receipt_evidence.py).

    Extended projection only. Every key is present and ``None`` when the
    record carries nothing for it; nothing is derived beyond re-validating
    what was recorded.
    """
    evidence = receipt.recorded_evidence or {}
    out: dict[str, Any] = {
        "policy_decisions": policy_decisions_block(receipt.policy_decisions),
        "permissions": evidence.get("permissions"),
        "approval_detail": evidence.get("approval_detail"),
        "sandbox_detail": evidence.get("sandbox_detail"),
        "execution_loop": evidence.get("execution_loop"),
        "base_commit": evidence.get("base_commit"),
        # Where the agent ran: provider recorded by capture (never guessed from
        # the model) and the raw launch surface. None when not recorded.
        "provider": evidence.get("provider"),
        "surface": evidence.get("surface"),
        # Why tokens / cost are absent, as Core's reason code: e.g. another
        # Receipt of the same session holds them. None when not recorded.
        "tokens_not_recorded_reason": evidence.get("tokens_not_recorded_reason"),
        "cost_not_recorded_reason": evidence.get("cost_not_recorded_reason"),
        # The commit the session created and ended on, and its PR -- only when
        # git (and the hosting provider, for the PR) observed them. Never the
        # base commit, never a HEAD that merely moved.
        "commit": evidence.get("commit"),
        "pr_url": evidence.get("pr_url"),
        "content_hash": evidence.get("content_hash"),
        "session": evidence.get("session"),
        "routing": evidence.get("routing"),
        "retry": evidence.get("retry"),
        "agent_budgets": evidence.get("agent_budgets"),
        "adaptive_routing": evidence.get("adaptive_routing"),
        "supervisor_routing": evidence.get("supervisor_routing"),
        "capability_snapshot": evidence.get("capability_snapshot"),
        "organisation_policy": evidence.get("organisation_policy"),
        # Multi-agent OSN evidence; the sync envelope keeps it only when the
        # organisation's ``advanced_osn`` capability is on.
        "multi_agent": evidence.get("multi_agent"),
    }
    # Additive: present only when the cost is a list-rate estimate, so every
    # other record keeps its exact shape and unknown rates stay absent.
    rates = _rates(receipt)
    if rates:
        out["rates"] = rates
    # Additive, same rule: how usage is paid for, only when capture recorded it
    # (Platform ``billing_basis``; absent is unknown), so older records keep their shape.
    billing = evidence.get("billing_basis")
    if billing:
        out["billing_basis"] = billing
    # Additive, same rule: the models this cost leaves out, so it is "at least" (Platform ``unpriced_models``).
    if unpriced := evidence.get("unpriced_models"):
        out["unpriced_models"] = unpriced
    # Additive, same rule: how full the agent's context window was, or why that is unknown (Platform ``context_window``).
    if context := evidence.get("context_window"):
        out["context_window"] = context
    return out


MAX_RATES = 8


def _rates(receipt: ShardReceipt) -> list[dict[str, Any]] | None:
    """The dated list rates behind an ``official_rate_estimate`` cost, one per priced model.

    None unless the cost was priced from ``models/pricing.py``, every priced
    model has a single rate there (a model with a long-context tier was priced
    at two, which one row cannot state), and the models are known. Never a
    partial list.
    """
    from openshard.models.pricing import COST_PROVENANCE_OFFICIAL_RATE, official_rate

    if receipt.cost_provenance != COST_PROVENANCE_OFFICIAL_RATE or receipt.cost_raw is None:
        return None
    models = (receipt.recorded_evidence or {}).get("rated_models")
    if not isinstance(models, list) or not models:
        return None
    rows: dict[str, dict[str, Any]] = {}
    for model in models:
        rate = official_rate(model)
        if rate is None or rate.long_context_threshold is not None:
            return None
        row = {
            "model": rate.model_id,
            "input_per_mtok": rate.input_per_mtok,
            "output_per_mtok": rate.output_per_mtok,
            "cache_read_per_mtok": rate.cached_input_per_mtok,
            "cache_write_5m_per_mtok": rate.cache_write_per_mtok,
            "cache_write_1h_per_mtok": rate.cache_write_1h_per_mtok,
            "currency": "USD",
            "source": rate.source or None,
            "as_of": rate.as_of,
        }
        rows.setdefault(rate.model_id, {k: v for k, v in row.items() if v is not None})
    if len(rows) > MAX_RATES:
        return None
    return list(rows.values())


def verification_to_dict(block: dict | None) -> dict[str, Any] | None:
    """Re-validated, bounded copy of a receipt's ``verification`` block.

    The block is parsed again here (not trusted because it came from a
    ``ShardReceipt``) so the privacy/shape boundary cannot drift: check
    names and the reason are scrubbed and capped, counts are non-negative
    ints, and anything malformed comes out ``unknown`` / incomplete.
    """
    if block is None:
        return None
    ev = parse_verification_block(block)
    ev.derived = bool(block.get("derived")) if isinstance(block, dict) else False
    return ev.to_dict()


def relevant_attempt_to_dict(attempt: RelevantAttempt) -> dict[str, Any]:
    return {
        "run_id": attempt.run_id,
        "attempt_number": attempt.attempt_number,
        "status": attempt.status,
        "verification_status": attempt.verification_status or None,
        "verification_reason": truncate_text(attempt.verification_reason) or None,
    }


def recovery_observation_to_dict(ro: RecoveryObservation) -> dict[str, Any]:
    """Canonical RecoveryObservation -> bounded, privacy-safe dict.

    Same privacy boundary as the rest of this module. Every string field on
    ``RecoveryObservation`` has already passed through
    ``openshard.safety.sanitize`` (detail text) or the same touched-path
    evidence the rest of ``relevant_context`` reads (file paths) before this
    point -- ``truncate_text`` here is a second bound, not the only one, per
    the "do not assume a field is safe merely because it is length-bounded"
    rule this PR follows.
    """
    return {
        "shard_id": ro.shard_id,
        "failed_attempt_number": ro.failed_attempt_number,
        "recovery_attempt_number": ro.recovery_attempt_number,
        "failed_run_id": ro.failed_run_id,
        "recovery_run_id": ro.recovery_run_id,
        "failed_timestamp": ro.failed_timestamp,
        "recovery_timestamp": ro.recovery_timestamp,
        "failure_status": ro.failure_status,
        "failure_detail": truncate_text(ro.failure_detail),
        "recovery_status": ro.recovery_status,
        "recovery_detail": truncate_text(ro.recovery_detail),
        "intervening_files": list(ro.intervening_files[:MAX_FILES]),
        "intervening_tools": list(ro.intervening_tools),
        "later_same_file_activity": ro.later_same_file_activity,
    }


def relevant_match_to_dict(match: RelevantMatch) -> dict[str, Any]:
    """Canonical RelevantMatch -> bounded, privacy-safe dict.

    Same privacy boundary as ``receipt_to_dict``. Additionally excludes every
    Note-severity finding (see the ``history.query`` module docstring) --
    only Critical/High/Medium/Low findings, which come from actual review/
    verification results rather than free-form agent notes, are included.
    ``recovery`` is ``None`` unless this Shard recorded an observed failure
    later followed by a pass (see ``RecoveryObservation``); it is additive
    and never affects any other key here.
    """
    d = shard_to_dict(match.shard)
    d.update({
        "score": match.score,
        "why_relevant": list(match.signals),
        "status": match.status,
        "verification_status": match.verification_status or None,
        "verification_reason": truncate_text(match.verification_reason) or None,
        "result": truncate_text(match.result),
        "repo": match.repo,
        "files": list(match.files[:MAX_FILES]),
        "findings": [finding_to_dict(f) for f in match.findings[:MAX_FINDINGS]],
        "attempts": [relevant_attempt_to_dict(a) for a in match.attempts],
        "recovery": recovery_observation_to_dict(match.recovery) if match.recovery else None,
    })
    return d
