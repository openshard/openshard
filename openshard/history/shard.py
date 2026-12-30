"""Canonical Shard identity: the durable task, distinct from its Receipt.

A Shard answers "what task, by what agent, observed how completely" —
identity and origin only. Proof, evidence, and verification detail live on
the derived ``ShardReceipt`` (see ``shard_contract.py``), which embeds a
``Shard`` via ``build_shard()``.

v0 limitation: a Shard here still corresponds to one persisted run record —
``shard_id`` is derived per-run (see ``_make_shard_id`` in
``shard_contract.py``). This module does not yet give a task a stable
identity that persists across retries/attempts; a retried run is still a
sibling JSONL entry with its own fresh ``shard_id``. Persistent Shard
identity spanning multiple Run/Attempts is future work.

``task_id`` (``history/task_identity.py``) is a separate, additive,
explicitly-attached identity for "the same engineering task across
attempts, agents and potentially repositories" -- it does not change
``shard_id`` semantics or force a stronger Task -> Shard -> RunAttempt
hierarchy than exists today.
"""

from __future__ import annotations

from dataclasses import dataclass

from openshard.history.task_identity import stored_task_id

ORIGIN_OPENSHARD_ROUTED = "openshard_routed"
ORIGIN_EXTERNAL_OBSERVED = "external_observed"
ORIGIN_UNKNOWN = "unknown"
# Historical Ingestion v1 (openshard/ingest/): rebuilt afterwards from an
# agent's own on-disk history. OpenShard observed nothing live, so this ranks
# below ``external_observed`` and its capture depth is always ``partial``.
ORIGIN_HISTORICAL_IMPORT = "historical_import"

CAPTURE_FULL = "full"
CAPTURE_PARTIAL = "partial"
CAPTURE_UNKNOWN = "unknown"

# Executors OpenShard did not run itself — it only observed the git state an
# external coding agent left behind, or (for the ``*_hooks`` / ``*_plugin``
# executors) the lifecycle evidence the agent's own hooks/plugin handed it.
# Never invents verification, cost, or approval for these (see
# openshard/adapters/claude_code_import.py, openshard/adapters/wrap_exec.py,
# openshard/adapters/claude_hooks.py and openshard/adapters/capture_agents.py).
# The label names the *agent that did the work* — never the model provider:
# an OpenCode session observed through the plugin stays "OpenCode" whatever
# provider/model it used, and is distinct from ``executor ==
# "opencode"`` below, which is OpenShard *routing* work to OpenCode itself.
_EXTERNAL_AGENT_LABELS: dict[str, str] = {
    "claude_code_import": "Claude Code (external)",
    "claude_code_wrap": "Claude Code (external)",
    "claude_code_hooks": "Claude Code (external)",
    "codex_hooks": "Codex (external)",
    "opencode_plugin": "OpenCode (external)",
    "cursor_hooks": "Cursor (external)",
    "antigravity_hooks": "Google Antigravity (external)",
    "grok_build_hooks": "Grok Build (external)",
    "hermes_hooks": "Hermes Agent (external)",
    "goose_hooks": "Goose (external)",
    "deep_agents_hooks": "Deep Agents Code (external)",
    "pi_extension": "Pi (external)",
    "devin_hooks": "Devin (external)",
    "droid_hooks": "Factory Droid (external)",
    "muse_code_hooks": "Muse Code (external)",
    # Grok Bot (adapters/grok_bot.py): Cursor's Action Recording export
    # (platform-observed) and the Bot's own self-report (agent_reported).
    # Same agent label; the evidence difference lives on each Event and in
    # ``capture.evidence_level``.
    "grok_bot_otel": "Grok Bot (external)",
    "grok_bot_report": "Grok Bot (external)",
}
_EXTERNAL_ADAPTER_EXECUTORS = frozenset(_EXTERNAL_AGENT_LABELS)

# Historical Ingestion v1: one executor per parser. Same "agent that did the
# work" rule as above, with its own origin (see ORIGIN_HISTORICAL_IMPORT).
HISTORICAL_IMPORT_LABELS: dict[str, str] = {
    "claude_code_history_import": "Claude Code (imported history)",
    "codex_history_import": "Codex (imported history)",
}
HISTORICAL_IMPORT_EXECUTORS = frozenset(HISTORICAL_IMPORT_LABELS)

# A live session's Receipt rebuilt from the agent's own transcript because its
# hooks did not run (adapters/claude_transcript_import.py, commit_capture.py).
# Same origin as an import: the session was not observed live. Kept apart from
# HISTORICAL_IMPORT_EXECUTORS because a commit capture's
# ``git_head_commit_hash`` is the commit's parent, a real base.
TRANSCRIPT_REBUILD_LABELS: dict[str, str] = {
    "claude_code_transcript_import": "Claude Code (rebuilt from its transcript)",
}
# Records that show an agent worked here, never that its hooks delivered.
RECONSTRUCTED_EXECUTORS = HISTORICAL_IMPORT_EXECUTORS | frozenset(TRANSCRIPT_REBUILD_LABELS)

UNKNOWN_AGENT_LABEL = "Unknown agent"


@dataclass
class Shard:
    """The durable task identity. No proof/evidence fields — see ShardReceipt."""

    shard_id: str
    created_at: str
    task_short: str
    task_full: str
    agent: str
    origin: str
    capture_depth: str
    # task_id (history/task_identity.py): the explicitly declared engineering
    # task this Shard is an attempt at, if one was attached. Read from the
    # record only -- never minted, inferred or backfilled here.
    task_id: str | None = None


def derive_shard_identity(entry: dict) -> tuple[str, str, str]:
    """Return ``(agent_display, origin, capture_depth)`` for a raw run entry.

    Pure, never raises. ``origin``/``capture_depth`` are only ever
    ``ORIGIN_OPENSHARD_ROUTED``/``CAPTURE_FULL`` when there is a positive
    signal that OpenShard itself executed or directly controlled the run —
    never inferred merely from the absence of contrary evidence.
    """
    executor = entry.get("executor") or ""
    workflow = entry.get("workflow") or ""
    adapter = entry.get("adapter") or ""

    if executor == "cursor_hooks":
        # Cursor became the Grok Build desktop app on 30 Nov 2026. A record keeps the
        # name it was made under; only one that says so itself carries the new name.
        capture = entry.get("capture")
        if isinstance(capture, dict) and capture.get("agent_name") == "Grok Build":
            return _EXTERNAL_AGENT_LABELS["grok_build_hooks"], ORIGIN_EXTERNAL_OBSERVED, CAPTURE_PARTIAL
    if executor in _EXTERNAL_ADAPTER_EXECUTORS:
        return _EXTERNAL_AGENT_LABELS[executor], ORIGIN_EXTERNAL_OBSERVED, CAPTURE_PARTIAL

    if executor in HISTORICAL_IMPORT_EXECUTORS:
        return HISTORICAL_IMPORT_LABELS[executor], ORIGIN_HISTORICAL_IMPORT, CAPTURE_PARTIAL

    if executor in TRANSCRIPT_REBUILD_LABELS:
        return TRANSCRIPT_REBUILD_LABELS[executor], ORIGIN_HISTORICAL_IMPORT, CAPTURE_PARTIAL

    if workflow in ("native", "osn_loop") or executor in ("native", "osn_loop"):
        return "OpenShard Native", ORIGIN_OPENSHARD_ROUTED, CAPTURE_FULL

    if workflow == "opencode" or executor == "opencode" or adapter == "opencode":
        return "OpenCode", ORIGIN_OPENSHARD_ROUTED, CAPTURE_FULL

    # _log_run (openshard/run/_pipeline_helpers.py) stamps a "retry_triggered"
    # key unconditionally into every entry the OpenShard run pipeline itself
    # writes, regardless of which workflow ran. Its presence is positive
    # evidence OpenShard executed the run even when the workflow has no
    # dedicated label above; its absence means this code cannot make that
    # claim, so origin/capture_depth stay unknown rather than assumed.
    if "retry_triggered" in entry:
        return "OpenShard", ORIGIN_OPENSHARD_ROUTED, CAPTURE_FULL

    # An executor this version does not know, on a record another agent's capture
    # or import wrote: name the agent the record names, never OpenShard.
    if entry.get("import_source") or isinstance(entry.get("capture"), dict):
        return _recorded_agent_label(entry), ORIGIN_UNKNOWN, CAPTURE_UNKNOWN

    return "OpenShard", ORIGIN_UNKNOWN, CAPTURE_UNKNOWN


# Product names of the agents a record can name. The capture layer has the same
# names on its profiles; this layer may not import it, so a test keeps them equal.
RECORDED_AGENT_NAMES: dict[str, str] = {
    "antigravity": "Google Antigravity",
    "claude_code": "Claude Code",
    "codex": "Codex",
    "cursor": "Grok Build",  # the desktop app; called Cursor until 30 Nov 2026
    "grok_build": "Grok Build",
    "hermes": "Hermes Agent",
    "opencode": "OpenCode",
    "goose": "Goose",
    "deep_agents": "Deep Agents Code",
    "pi": "Pi",
    "devin": "Devin",
    "droid": "Factory Droid",
    "muse_code": "Muse Code",
}


def _recorded_agent_label(entry: dict) -> str:
    """The product name of the agent *entry* itself names (``capture.agent``, else ``import_source``)."""
    capture = entry.get("capture")
    for key in (capture.get("agent") if isinstance(capture, dict) else None, entry.get("import_source")):
        if isinstance(key, str) and key in RECORDED_AGENT_NAMES:
            return RECORDED_AGENT_NAMES[key]
    return UNKNOWN_AGENT_LABEL


# Fields only an OpenShard-controlled run can truthfully carry: they say what
# OpenShard's own gates, approvals, sandbox, budgets, organisation policy and
# routing decided. On an external or historical record OpenShard controlled
# none of that (hooks only observe; ``runs.jsonl`` is a plain file the
# observed agent can write), so such values are never read as evidence.
OPENSHARD_CONTROL_KEYS: frozenset[str] = frozenset({
    "policy_decisions",
    "approval_request",
    "approval_receipt",
    "permission_evidence",
    "sandbox",
    "allowed_paths",
    "blocked_paths",
    "blocked_commands",
    "osn_loop",
    "osn_loop_summary",
    "osn_progress_memory",
    "agent_budgets",
    "organisation_policy",
    "capability_snapshot",
    "adaptive_routing",
    "supervisor_routing",
})
_UNCONTROLLED_ORIGINS = frozenset({ORIGIN_EXTERNAL_OBSERVED, ORIGIN_HISTORICAL_IMPORT})


def control_evidence_view(entry: dict) -> dict:
    """*entry* as control evidence may read it. Pure, never raises, never mutates.

    Records with a positive external/historical origin lose every
    ``OPENSHARD_CONTROL_KEYS`` field (a shallow copy); every other record is
    returned unchanged. Integrity checks must use the stored record itself.
    """
    if not isinstance(entry, dict):
        return entry
    try:
        _, origin, _ = derive_shard_identity(entry)
    except Exception:
        return entry
    if origin not in _UNCONTROLLED_ORIGINS or OPENSHARD_CONTROL_KEYS.isdisjoint(entry):
        return entry
    return {k: v for k, v in entry.items() if k not in OPENSHARD_CONTROL_KEYS}


def build_shard(
    entry: dict,
    *,
    shard_id: str,
    created_at: str,
    task_short: str,
    task_full: str,
) -> Shard:
    """Build the canonical Shard for a raw run entry. Never raises.

    Takes the identity fields already derived by the caller
    (``build_shard_receipt``) so ``shard_id``/``created_at``/task stay in
    sync with the receipt built from the same entry.
    """
    agent, origin, capture_depth = derive_shard_identity(entry)
    return Shard(
        shard_id=shard_id,
        created_at=created_at,
        task_short=task_short,
        task_full=task_full,
        agent=agent,
        origin=origin,
        capture_depth=capture_depth,
        task_id=stored_task_id(entry),
    )
