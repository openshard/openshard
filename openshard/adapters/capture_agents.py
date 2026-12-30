"""Identity of the coding agents whose sessions OpenShard captures (PR12).

One small, static table -- not a framework. ``adapters/claude_hooks.py``
folds a session into a ``runs.jsonl`` record through exactly one code path
regardless of which agent produced the hook stream; the only things that
differ per agent are the labels and identifiers stamped on the record, and
those live here so the fold logic never branches on an agent name.

Canonical identity rules (see ``history/shard.py``):

* ``executor`` is what ``derive_shard_identity`` keys on: every value here
  is in ``_EXTERNAL_ADAPTER_EXECUTORS``, so a captured session is always
  ``external_observed`` / ``partial`` -- never OpenShard-controlled.
* ``import_source`` is the canonical Event ``actor``; ``event_source`` is
  the Event ``source`` (mechanical bookkeeping, never a truth claim).
* ``vendor`` is a fact about the *agent product*, not the model provider:
  Claude Code is Anthropic's, Codex is OpenAI's; OpenCode is vendor-neutral
  and the underlying provider/model are recorded only when OpenCode itself
  exposes them (``provider_id`` on the status observation). OpenCode is
  never collapsed into the model provider. Grok Build is xAI's product; like
  the others its vendor says nothing about the model provider. Google Antigravity is Google's
  product, but it also runs non-Google models, so its vendor says nothing
  about the model provider either. Hermes Agent is Nous Research's product
  and is model-agnostic: the provider/model are recorded only from what
  Hermes reports on its own hooks.
"""

from __future__ import annotations

from dataclasses import dataclass

AGENT_CLAUDE_CODE = "claude_code"
AGENT_CODEX = "codex"
AGENT_OPENCODE = "opencode"
AGENT_CURSOR = "cursor"  # the Grok Build desktop app, called Cursor until 30 Nov 2026; the key never changes
AGENT_ANTIGRAVITY = "antigravity"
AGENT_GROK_BUILD = "grok_build"
AGENT_HERMES = "hermes"
AGENT_GOOSE = "goose"
AGENT_DEEP_AGENTS = "deep_agents"
AGENT_PI = "pi"
AGENT_DEVIN = "devin"
AGENT_DROID = "droid"
AGENT_MUSE_CODE = "muse_code"


@dataclass(frozen=True)
class AgentProfile:
    key: str
    label: str  # human label used in Event action text and summaries
    vendor: str | None  # vendor of the agent product (not the model provider)
    executor: str  # runs.jsonl ``executor``; keyed on by history/shard.py
    import_source: str  # Event actor / runs.jsonl ``import_source``
    import_method: str
    event_source: str  # Event ``source``; see history/event.py SOURCE_*
    capture_source: str  # runs.jsonl ``capture.source``
    hook_evidence_source: str  # metadata.evidence_source on hook-reported file events
    files_source_label: str  # runs.jsonl ``files_source`` when git is unavailable
    model_source: str  # capture.model_source when the hook stream itself names the model
    usage_provenance: str  # cost/tokens provenance stamped for this agent's usage reports
    task_placeholder: str
    import_note: str
    # 0.4.7: the agent's hooks are configured *user-globally* (Hermes reads
    # only ``~/.hermes/config.yaml``), so they fire in every directory the
    # agent runs in. Such an agent is captured only into a git repository
    # that already has an ``.openshard/`` directory -- never into an
    # arbitrary folder, where writing ``.openshard/`` would be clutter.
    opt_in_repo: bool = False
    # Provenance of the session *cost* when it differs from the token
    # provenance: Claude Code's ``cost.total_cost_usd`` is Claude Code's own
    # estimate, not a figure the model provider reported. None = same as
    # ``usage_provenance``.
    cost_provenance: str | None = None
    # Why a Receipt from this agent has no tokens or price, when the agent's hooks never carry any.
    # A later, matched usage report (Cursor's admin API) still fills them in.
    no_usage_reason: str | None = None

    def renamed(self) -> dict[str, str]:
        """The product name to stamp on a new record when the agent was renamed (see ``history/shard.py``)."""
        return {"agent_name": self.label} if self.key == AGENT_CURSOR else {}


NO_USAGE_FROM_AGENT = "agent_does_not_report_usage"

CLAUDE_CODE_PROFILE = AgentProfile(
    key=AGENT_CLAUDE_CODE,
    label="Claude Code",
    vendor="Anthropic",
    executor="claude_code_hooks",
    import_source="claude_code",
    import_method="openshard_claude_hooks_v0",
    event_source="claude_code_hooks",
    capture_source="claude_code_hooks",
    hook_evidence_source="claude_hook",
    files_source_label="claude_hook_reported",
    model_source="status_line",
    usage_provenance="provider_reported",
    cost_provenance="agent_reported",
    task_placeholder="Claude Code session (task not captured)",
    import_note=(
        "Captured automatically from Claude Code lifecycle hooks. "
        "Tool/file facts are as reported by Claude Code; files are inferred from git diff. "
        "Model and cost (Claude Code's own estimate) are read from Claude Code's status line "
        "when one is configured (see `openshard mcp install claude`); token counts are summed from the API usage "
        "Claude Code records in its session transcript. Otherwise they stay Unknown/Not recorded. "
        "OpenShard does not run checks for this capture path: any check outcome here is the "
        "agent's own report (agent_reported) until `openshard verify` re-runs it."
    ),
)

CODEX_PROFILE = AgentProfile(
    key=AGENT_CODEX,
    label="Codex",
    vendor="OpenAI",
    executor="codex_hooks",
    import_source="codex",
    import_method="openshard_codex_hooks_v0",
    event_source="codex_hooks",
    capture_source="codex_hooks",
    hook_evidence_source="codex_hook",
    files_source_label="codex_hook_reported",
    model_source="codex_hook",
    usage_provenance="vendor_telemetry",
    task_placeholder="Codex session (task not captured)",
    import_note=(
        "Captured automatically from Codex lifecycle hooks. "
        "Tool/file facts are as reported by Codex; files are inferred from git diff. "
        "The model slug is the one Codex reports in its hook payloads. When the runtime transcript "
        "is readable, Openshard records its cumulative token counter as vendor telemetry and may "
        "derive a dated list-rate cost estimate for a single known model; otherwise usage stays Not recorded. "
        "OpenShard does not run checks for this capture path: any check outcome here is the "
        "agent's own report (agent_reported) until `openshard verify` re-runs it."
    ),
)

OPENCODE_PROFILE = AgentProfile(
    key=AGENT_OPENCODE,
    label="OpenCode",
    vendor=None,
    executor="opencode_plugin",
    import_source="opencode",
    import_method="openshard_opencode_plugin_v0",
    event_source="opencode_plugin",
    capture_source="opencode_plugin",
    hook_evidence_source="opencode_plugin",
    files_source_label="opencode_plugin_reported",
    model_source="opencode_plugin",
    usage_provenance="agent_reported",
    task_placeholder="OpenCode session (task not captured)",
    import_note=(
        "Captured automatically from the OpenShard OpenCode plugin. "
        "Tool/file facts are as reported by OpenCode; files are inferred from git diff. "
        "Provider/model identity and cost/token counts are the values OpenCode reports "
        "on its own assistant messages, recorded only when present. "
        "OpenShard does not run checks for this capture path: any check outcome here is the "
        "agent's own report (agent_reported) until `openshard verify` re-runs it."
    ),
)

CURSOR_PROFILE = AgentProfile(
    no_usage_reason=NO_USAGE_FROM_AGENT,
    key=AGENT_CURSOR,
    label="Grok Build",
    vendor="SpaceXSI",
    executor="cursor_hooks",
    import_source="cursor",
    import_method="openshard_cursor_hooks_v0",
    event_source="cursor_hooks",
    capture_source="cursor_hooks",
    hook_evidence_source="cursor_hook",
    files_source_label="cursor_hook_reported",
    model_source="cursor_hook",
    usage_provenance="agent_reported",
    task_placeholder="Grok Build session (task not captured)",
    import_note=(
        "Captured automatically from the Grok Build desktop app (formerly Cursor) through its agent hooks. "
        "Tool/file facts are as reported by Grok Build; files are inferred from git diff. "
        "The model name is the one the app reports in its hook payloads; cost and token "
        "counts are not exposed by its hooks and stay Not recorded until later "
        "usage is reconciled onto the same Receipt. "
        "OpenShard does not run checks for this capture path: any check outcome here is the "
        "agent's own report (agent_reported) until `openshard verify` re-runs it."
    ),
)

ANTIGRAVITY_PROFILE = AgentProfile(
    no_usage_reason=NO_USAGE_FROM_AGENT,
    key=AGENT_ANTIGRAVITY,
    label="Google Antigravity",
    vendor="Google",
    executor="antigravity_hooks",
    import_source="antigravity",
    import_method="openshard_antigravity_hooks_v0",
    event_source="antigravity_hooks",
    capture_source="antigravity_hooks",
    hook_evidence_source="antigravity_hook",
    files_source_label="antigravity_hook_reported",
    model_source="antigravity_hook",
    usage_provenance="agent_reported",
    task_placeholder="Google Antigravity session (task not captured)",
    import_note=(
        "Captured automatically from Google Antigravity agent hooks. "
        "Tool/file facts are as reported by Antigravity; files are inferred from git diff. "
        "The model is the name Antigravity reports on each hook; the task prompt, cost and "
        "token counts are not exposed to hooks and stay Not recorded. "
        "OpenShard does not run checks for this capture path: any check outcome here is the "
        "agent's own report (agent_reported) until `openshard verify` re-runs it."
    ),
)

GROK_BUILD_PROFILE = AgentProfile(
    key=AGENT_GROK_BUILD,
    label="Grok Build",
    vendor="SpaceXSI",
    executor="grok_build_hooks",
    import_source="grok_build",
    import_method="openshard_grok_build_hooks_v0",
    event_source="grok_build_hooks",
    capture_source="grok_build_hooks",
    hook_evidence_source="grok_build_hook",
    files_source_label="grok_build_hook_reported",
    model_source="grok_build_hook",
    usage_provenance="agent_reported",
    task_placeholder="Grok Build session (task not captured)",
    import_note=(
        "Captured automatically from Grok Build's native hooks. "
        "Tool/file facts are as reported by Grok Build; files are inferred from git diff. "
        "Grok Build's hook payloads name no model or token counts; those are read from the usage file "
        "Grok Build keeps for the session on this machine, and stay Not recorded when it cannot be read. "
        "The task is the prompt Grok Build delivers on its UserPromptSubmit hook. "
        "OpenShard does not run checks for this capture path: any check outcome here is the "
        "agent's own report (agent_reported) until `openshard verify` re-runs it."
    ),
)

HERMES_PROFILE = AgentProfile(
    key=AGENT_HERMES,
    label="Hermes Agent",
    vendor="Nous Research",
    executor="hermes_hooks",
    import_source="hermes",
    import_method="openshard_hermes_hooks_v0",
    event_source="hermes_hooks",
    capture_source="hermes_hooks",
    hook_evidence_source="hermes_hook",
    files_source_label="hermes_hook_reported",
    model_source="hermes_hook",
    usage_provenance="agent_reported",
    task_placeholder="Hermes Agent session (task not captured)",
    import_note=(
        "Captured automatically from Hermes Agent shell hooks. "
        "Tool/file facts are as reported by Hermes; files are inferred from git diff. "
        "The model and provider are the ones Hermes reports on its own hooks, and token "
        "counts are the usage Hermes reports per provider request; Hermes reports no cost, "
        "so cost stays Not recorded. "
        "OpenShard does not run checks for this capture path: any check outcome here is the "
        "agent's own report (agent_reported) until `openshard verify` re-runs it."
    ),
    opt_in_repo=True,
)

_OWN_REPORT = (
    "OpenShard does not run checks for this capture path: any check outcome here is the "
    "agent's own report (agent_reported) until `openshard verify` re-runs it."
)


def _hook_profile(key: str, label: str, vendor: str | None, via: str, note: str, **extra: str) -> AgentProfile:
    """A profile whose names all follow from *key* and how it is captured (*via*: ``hooks`` or ``extension``)."""
    source = f"{key}_{via}"
    return AgentProfile(
        key=key, label=label, vendor=vendor, executor=source, import_source=key,
        import_method=f"openshard_{source}_v0", event_source=source, capture_source=source,
        hook_evidence_source=f"{key}_{via.removesuffix('s')}", files_source_label=f"{key}_{via.removesuffix('s')}_reported",
        model_source=f"{key}_{via.removesuffix('s')}", usage_provenance="agent_reported",
        task_placeholder=f"{label} session (task not captured)",
        import_note=(
            f"Captured automatically from {label}'s own {via}. Tool/file facts are as reported by {label}; "
            f"files are inferred from git diff. {note} {_OWN_REPORT}"
        ),
        no_usage_reason=extra.get("no_usage_reason"),
    )


GOOSE_PROFILE = _hook_profile(
    AGENT_GOOSE, "Goose", None, "hooks",
    "Model, provider, token counts and any price are read from the session database Goose keeps on this machine.",
)
DEEP_AGENTS_PROFILE = _hook_profile(
    AGENT_DEEP_AGENTS, "Deep Agents Code", "LangChain", "hooks",
    "The model is the one it names when a session starts; its hooks carry no token counts or price.",
    no_usage_reason=NO_USAGE_FROM_AGENT,
)
PI_PROFILE = _hook_profile(
    AGENT_PI, "Pi", None, "extension",
    "Model, provider, token counts and price are the ones Pi reports for each reply.",
)
DEVIN_PROFILE = _hook_profile(
    AGENT_DEVIN, "Devin", "Cognition", "hooks",
    "Its hooks name no model, token counts, price or command exit codes, so those stay Not recorded.",
    no_usage_reason=NO_USAGE_FROM_AGENT,
)
DROID_PROFILE = _hook_profile(
    AGENT_DROID, "Factory Droid", "Factory", "hooks",
    "Model and token counts are read from the session files Droid keeps on this machine; it gives no price in dollars.",
)
MUSE_CODE_PROFILE = _hook_profile(
    AGENT_MUSE_CODE, "Muse Code", "Meta", "hooks",
    "Model, provider and token counts are the ones Muse Code reports for each model reply; its hooks carry no price.",
)

AGENT_PROFILES: dict[str, AgentProfile] = {
    p.key: p
    for p in (
        CLAUDE_CODE_PROFILE, CODEX_PROFILE, OPENCODE_PROFILE, CURSOR_PROFILE, ANTIGRAVITY_PROFILE,
        HERMES_PROFILE, GROK_BUILD_PROFILE, GOOSE_PROFILE, DEEP_AGENTS_PROFILE, PI_PROFILE, DEVIN_PROFILE,
        DROID_PROFILE, MUSE_CODE_PROFILE,
    )
}


def profile_for(agent: object) -> AgentProfile:
    """The profile for an agent key; unknown/absent keys mean Claude Code.

    Buffers and queue lines written before PR12 carry no ``agent`` field at
    all, and every one of them was a Claude Code session -- so the default
    is a compatibility rule, not a guess.
    """
    if isinstance(agent, str) and agent in AGENT_PROFILES:
        return AGENT_PROFILES[agent]
    return CLAUDE_CODE_PROFILE


def agent_for_executor(executor: object) -> str:
    """Agent key for a persisted ``executor`` value (default: Claude Code)."""
    for profile in AGENT_PROFILES.values():
        if profile.executor == executor:
            return profile.key
    return AGENT_CLAUDE_CODE


def is_known_agent(agent: object) -> bool:
    return isinstance(agent, str) and agent in AGENT_PROFILES
