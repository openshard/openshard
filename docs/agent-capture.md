# Agent capture

Openshard records work from Claude Code, Codex, OpenCode, Google Antigravity,
Grok Build (its desktop app and its terminal), Hermes Agent, Goose, Pi,
Deep Agents Code, Factory Droid and Muse Code. Devin CLI capture is experimental.
Devin cloud capture uses a plugin enabled before the session starts.

**Cursor is now Grok Build.** On 30 November 2026 Cursor became the
[Grok Build](https://grok.com/news/cursor-is-now-grok-build) desktop app, beside
the Grok Build terminal program (`grok`). Existing installs keep working, and so
does Openshard: the desktop app still reads `.cursor/hooks.json`, so its command
is still `openshard capture install cursor`. New Receipts from either one say
"Grok Build"; Receipts recorded as Cursor keep that name. Below, "Cursor" means
the desktop app and its hook format.

Every agent feeds **one** capture path:

```text
Claude Code hooks (HTTP + SessionStart command) ─┐
Codex hooks (command)  ──────────────────────────┤
Cursor hooks (command) ──────────────────────────┤
Antigravity hooks (command) ─────────────────────┤
Hermes shell hooks (command) ────────────────────┤
Grok Build hooks (command) ──────────────────────┼──> local capture service (127.0.0.1, authenticated)
Goose, Deep Agents Code, Devin,                  │
Factory Droid, Muse Code hooks (command) ────────┤        POST /hooks/{claude,codex,cursor,antigravity,hermes,grok-build,
Pi extension (command) ──────────────────────────┤                    goose,deep-agents,pi,devin,droid,muse-code,opencode}
OpenCode plugin (fetch) ─────────────────────────┘
                                                               │  blocking path: authenticate -> validate -> translate -> reduce -> fsync queue -> 200
                                                               ▼  background: replay through the shared fold (undecodable lines quarantined)
                                                    canonical Events -> Run/Attempt -> Shard -> Receipt
                                                    (.openshard/runs.jsonl, one history per repository)
```

## Trust boundary and authentication (v0.4.4)

The service binds to loopback only, but loopback is not a user boundary:
another local account, a sandboxed process or a web page's cross-origin
`fetch` can all reach `127.0.0.1`. So every `POST` is authenticated, and
`GET /health` -- the only open endpoint -- authorises nothing.

| Credential | Where it lives | Who presents it | Authorises |
|---|---|---|---|
| **Capture token** -- 64 hex chars, random, generated locally on first use | `<OPENSHARD_HOME>/capture-token` (`~/.openshard/capture-token`), mode 0600, never inside a repository | our own processes only: `openshard hooks claude` (SessionStart), `openshard hooks claude-watchdog`, `openshard hooks claude-status`, `openshard hooks codex`, `openshard hooks cursor`, `openshard hooks antigravity`, `openshard hooks hermes`, `openshard hooks grok-build`, `openshard hooks goose`, `openshard hooks deep-agents`, `openshard hooks pi`, `openshard hooks devin`, `openshard hooks droid`, `openshard hooks muse-code`, `openshard capture stop` | every endpoint, including `/shutdown` |
| **Scoped capability** -- `r2.` + HMAC-SHA256(token, normalised repo root + `\n` + agent key) | third-party configuration that runs no process of ours at delivery time: the `X-OpenShard-Capture-Token` header of the Claude Code HTTP hook entries in `.claude/settings.local.json` (agent `claude_code`); the `CAPABILITY` constant in `.opencode/plugins/openshard.js` (agent `opencode`) | Claude Code's HTTP hooks; the OpenCode plugin | events **for that repository and that agent only**; never shutdown |

The service checks a capability against the agent the receiver path records
under (`/hooks/claude` -> `claude_code`, `/status/claude` -> `claude_code`,
`/hooks/codex` -> `codex`, `/hooks/cursor` -> `cursor`, `/hooks/antigravity`
-> `antigravity`, `/hooks/hermes` -> `hermes`, `/hooks/grok-build` -> `grok_build`, `/hooks/goose` -> `goose`, `/hooks/deep-agents` -> `deep_agents`, `/hooks/pi` -> `pi`, `/hooks/devin` -> `devin`, `/hooks/droid` -> `droid`, `/hooks/muse-code` -> `muse_code`, `/hooks/opencode` -> `opencode`), so a leaked Claude capability for repo A cannot submit
Cursor, Codex or OpenCode events for repo A, a Cursor capability cannot
submit Claude events, and no capability for repo A works for repo B.
Every agent except Claude Code and OpenCode needs no capability: its hooks run
`openshard hooks <agent>`, a process of ours that reads the
token file. The master
token never appears in any agent's configuration.

Rules the service enforces (`adapters/claude_capture_service.py`,
`adapters/capture_auth.py`):

* No plausible credential -> `401` before the body is parsed; nothing is
  recorded; `stats.rejected` increments. A credential for a different
  repository -> `401` as well.
* `Origin` / `Referer` / `Sec-Fetch-Site` present -> `403` (browser defence
  in depth; the primary check is still the credential).
* `/shutdown` needs the token *and* the instance id; the instance id in
  `/health` is informational and cannot authorise anything on its own.
* The token never appears in telemetry (the schema has no free-text
  field), in logs, in `/health`, or in normal CLI output.
* `openshard capture rotate-token` replaces the token and invalidates
  every repository capability; re-run `openshard setup` in each Claude
  Code repository.

Why a capability lives in a repository-local file at all: Claude Code's
documented HTTP hooks can send static headers or interpolate a variable
from Claude Code's own process environment, and nothing else; the OpenCode
plugin is a file OpenCode executes. The installers keep both files out of
git (`.git/info/exclude`) and refuse to write a credential into one git
tracks. A leaked capability can only inject events for that one
repository and that one agent, and cannot stop the service.

One side effect worth knowing: Claude Code's CLI fires a `SessionEnd`
HTTP hook even for `claude mcp get` / `claude mcp list`. `openshard
doctor` and `openshard setup` run `claude mcp get openshard` to detect the
MCP registration, so on a repository whose Claude hooks still lack a valid
capability each `doctor` run adds one refused request to the service's
counter. That refusal is correct (a credential-less hook) and harmless (a
`SessionEnd` with no work is never recorded); it disappears once the hooks
are upgraded.

**Migration.** Hooks installed before v0.4.4 carry no credential and are
refused by an upgraded service. `openshard setup` rewrites the Claude hook
entries and the OpenCode plugin; a `SessionStart` of an upgraded Openshard
also upgrades the repository's Claude hook entries itself (Claude Code
snapshots hooks per session, so the fix applies from the next session, and
the in-process fallback fold still records the current one). `openshard
doctor` reports Claude hooks and OpenCode plugins with a missing or stale
credential and shows the service's `refused` counters.

**Upgrades.** A service keeps the code it was started with. When one of
this installation's services reports another Openshard version or build than the
client (`/health` carries `version` and `build`), `openshard setup`, `capture start`
and every session-start hook ask it to drain and exit and start this
version's service in its place; `doctor` and `capture status` report a
stale service until then. Hooks that arrive during the swap take the
command-client and in-process fallback path, as for any restart.

**Which service is ours.** Only a service that shares this installation's
token is ever adopted. Every client of ours (`openshard setup`, the hook
commands, the status line, `doctor`, `capture status`) presents the token on
`GET /health`, and the service answers `credential: accepted` or `refused`
(the field is absent without the header, in a browser context, and from a
service older than it; a service that cannot answer counts as ours only when
this home's state file names its `instance_id`). A service that answers but
is not provably ours -- one started from another `OPENSHARD_HOME` or by
another user account on the same machine -- is treated exactly like any
other program holding the port: `setup` and the hooks start this
installation's own service, which binds the next port in the fallback range
(`claude-capture.log` says why), and the hook entries are written for that
port. Before this, such a service was adopted on the strength of `/health`
alone and then refused every event with `401` while `setup` and `doctor`
reported ready. `doctor` and `capture status` now report a foreign service
on the expected port (`credential: refused` / `unknown` in `--json`), and
`capture stop` does not try to stop one.

**Configured is not captured.** An installed hook or plugin is structural
evidence only: a hook command that never runs (`openshard` not on the PATH of
the process that launches the agent, a sandbox that drops it, an agent that
skips hooks until trusted or approved) leaves no trace, and a plugin can fail
to load. `openshard doctor` therefore shows a separate `Capture verified`
line per agent, green only once a session from that agent is recorded in the
repository's `.openshard/runs.jsonl`, and reports a configured agent with no
recorded session as `Configured but unverified` with what to check. A Receipt
rebuilt from a transcript or imported from history does not count: no hook
delivered it. Claude's cloud containers set `CLAUDE_CODE_IGNORE_PERSISTED_TRUST`,
which makes Claude Code skip a repository's own hooks; `setup` and `doctor` say
so. The hook from `openshard capture install claude --global` still runs there
and records the session. Without it, such a session's commits still get
Receipts, rebuilt from Claude Code's transcript and labelled that way, and
Openshard re-runs their checks itself.

**Agents stay fail-open.** A refused or unreachable service never blocks
the agent: command hooks exit 0 (Cursor still receives its decision reply),
HTTP hook failures are non-blocking in Claude Code, the OpenCode plugin
buffers and retries. Only evidence is lost, and the loss is counted.

## Change attribution (v0.4.4)

Git proves the repository changed. It does not prove which process changed
it, so the fold no longer calls every difference since session start
"changed by the agent". At the first observed hook (SessionStart where the
agent has one) the service snapshots the working tree (`git status
--porcelain -z --untracked-files=all` plus blob ids, bounded to 500 paths)
into the session's baseline. At every fold each path in the git diff is
classified:

| `attribution` | Meaning | Counted in `Changed N files`? |
|---|---|---|
| `agent_reported` | the agent's own positive success signal names this path (Claude `PostToolUse` success, Cursor `afterFileEdit`, OpenCode `file.edited`) | yes |
| `git_observed` | the repository changed; no agent signal; actor not established (a human, another tool, or an agent without a success signal such as Codex) | yes, labelled as git-observed |
| `pre_existing` | already dirty/untracked at session start and content unchanged since | **no** -- listed as excluded |
| `other_session` | reported by another live agent session in the same repository | **no** -- listed as excluded |
| `other_commit` | changed only in commits since the session's base whose `Openshard-Agent` (or `Claude-Session`) trailer names a different agent, not reported by this session, and unchanged in the working tree since; an unmarked commit stays `git_observed` | **no** -- listed as excluded |

A pre-existing file that changed again during the session is
`git_observed` with `pre_existing: true` (never hidden); a pre-existing
file the agent reports editing is `agent_reported` with the same flag. A
Codex `apply_patch` target that appears in the diff is `git_observed` with
`agent_attempted: true` -- Codex reports the attempt, not its success.
The attributions are exclusive: a file the agent reported *and* git's diff
lists stays `agent_reported` (never upgraded or double-counted), and
`changes.agent_reported_in_git` counts those git-backed ones, so the
local receipt reads `1 file (1 agent-reported, also in git diff)`. It is
absent when the file list is the hook's own (git unavailable), and stays
out of the Platform sync envelope, whose `changes` schema is closed.

The record carries `files_detail[].attribution` and a `changes` block
(counts, `baseline.source`, `baseline.dirty_paths`, `baseline.truncated`,
`files_truncated`). The receipt reads `Changed  2 files (1 agent-reported;
1 git-observed, actor not established)` with separate `Pre-existing` /
`Other session` exclusion rows; `--full` lists the excluded files and the
baseline. Limits: a session whose first observed hook is not a start hook
(Cursor background agents) gets its baseline at that first hook; an
*ended* sibling session's files become `git_observed`, never this
session's.

## Capture depth and completeness (v0.4.4)

Two separate questions, kept separate in the record, the JSON and the
receipt:

* **Capture depth** (`capture_depth`, unchanged): how deep Openshard could
  ever observe or control the run -- `full` (Openshard ran it), `partial`
  (observed through an agent's hooks; Openshard did not execute or verify),
  `unknown`.
* **Completeness** (`capture.completeness.status`): within the evidence the
  integration is expected to deliver, is any evidence *known* to be lost?

| `status` | Meaning |
|---|---|
| `complete` | every loss detector stayed at zero -- not a claim that nothing was missed |
| `incomplete` | evidence is known lost; `reasons[]` says why |
| `unknown` | cannot be established: a record written before loss tracking (0.4.3 and earlier hook records) or of unknown origin |

Examples: a healthy Claude Code session is `depth = partial, status =
complete`; the same session with one undecodable queued event is `depth =
partial, status = incomplete`; a native run with no known loss is `depth =
full, status = complete`; a 0.4.3 hook record is `depth = partial, status
= unknown`. There is no score.

Reasons: `corrupt_queued_event` (a durable queue line could not be
decoded; the bytes are kept, bounded, under
`.openshard/claude_sessions/quarantine/` and the service counts
`corrupt_lines`), `dropped_hook_events` (buffer cap of 200 staged events
reached and older events could not be archived to `.openshard/event_log/`), `session_end_not_observed` (the buffer was swept after an hour
idle without a SessionEnd), `integration_limitation`. Valid lines next to
a corrupt one are still applied; transient I/O errors keep the retry path
and are never counted as corruption. The compact receipt keeps the usual
`Capture  partial — Openshard did not execute or verify this run` line
(`... did not execute this run` once an `openshard verify` re-run is on the
Verified row) and adds `Gaps  None known` / `Gaps  1 queued event could not be decoded` /
`Gaps  Unknown (record predates loss tracking)`; the full receipt has a
CAPTURE section with `Capture depth`, `Completeness` and `Known gaps`.
JSON carries `capture_completeness = {depth, status, reasons, derived}`.
Records written before v0.4.4 derive their status at read time and are
labelled `derived`.

## Identity (v0.4.4)

Every new record carries `receipt_id` (`rcpt_` + 32 hex; a UUID4),
minted at creation and safe across repositories, machines and
organisations. `shard_id` (`shard-YYYYMMDD-NNNN`, history position) is
unchanged and remains the grouping key for attempts. `task_id`
(`history/task_identity.py`) is a third, additive identity: one explicitly
declared engineering task across attempts, agents and potentially
repositories. It is minted only by `openshard task new` and attached with
`--task-id` -- or, for an externally launched agent, declared in the launch
environment (see [Declared task context](#declared-task-context-launch-environment)).
It is never inferred from prompt similarity, timing, or
`shard_id`, and old records without one remain fully valid. Owner /
Requested by / Approved by are not recorded locally and are never inferred
from git config or the OS user; only the executing agent is known.

**Permission mode (Claude Code).** Every Claude Code hook payload carries
`permission_mode`, the regime the agent ran under by its own report
(`default`, `acceptEdits`, `plan`, `auto`, `bypassPermissions`, `dontAsk`). Capture
keeps the last one and every distinct one in order
(`capture.permission_mode`, `permission_modes_seen`), the Receipt's
`runtime_configuration` evidence carries it as `agent_reported`, and the
compact Receipt shows a `Permissions` row that says Openshard did not
enforce it. Undocumented values are never recorded. This is observation
of an external agent's own setting; the enforced permission evidence OSN
records for execution it controls is a different block.

Nothing in the fold, the Shard model, the receipt renderer, `history`/
`context`/`relevant_context` or the MCP server was redesigned for
multi-agent capture. What was added is the smallest thing that lets the
existing fold serve several producers: a static agent-profile table, one
translator and one installer per agent, and per-agent readiness in
`setup`/`doctor`. Cursor's translator is documented in
`adapters/cursor_hooks.py`.

## Declared task context (launch environment)

Several agent sessions can belong to one engineering task -- a Claude Code
session that starts it, a Codex session that reviews it, a second Claude
session the next day. Openshard only knows that when **you say so at launch**:

```bash
TASK=$(openshard task new --json | python -c "import json,sys; print(json.load(sys.stdin)['task_id'])")
OPENSHARD_TASK_ID=$TASK claude
openshard task attempts $TASK       # every receipt that declared it
```

`OPENSHARD_TASK_ID` must be a well-formed `task_` + UUIDv7 id. Unset, empty
or malformed simply means "no declaration": nothing is repaired, guessed or
reported as an error, and the session is captured exactly as before.

**How it travels.** A command-hook client (`openshard hooks <agent>`) that
receives the variable validates it and forwards it on a dedicated header,
`X-OpenShard-Task-Id`, next to the capture credential -- never inside the
agent's own JSON, which is not a source of task context (a `task_id` field
in a hook payload is ignored). Claude Code's HTTP hooks get the same header
from the installer (`X-OpenShard-Task-Id: $OPENSHARD_TASK_ID`, with
`OPENSHARD_TASK_ID` added to `allowedEnvVars`; re-run `openshard setup` once
to upgrade an existing install). The capture service accepts one well-formed
id, only on an authorized request, and carries it on the reduced payload
through the queue and into the session buffer. Status-line pings and the
OpenCode plugin do not forward it. Codex CLI 0.154.0 also does not expose an
arbitrary inherited `OPENSHARD_TASK_ID` to project hook commands, so its
session is captured without the declaration; the command-client transport is
ready for runtimes that do pass the variable, but Openshard does not claim a
Codex task relationship it could not receive. Historical ingestion never
reads it.

**What is recorded.** On a session that declared a task, the receipt gets
the existing top-level `task_id` (so `history`, `task attempts`, MCP
`get_receipts_by_task` and Platform sync see it with no new field) plus a
concise provenance block:

```json
"capture": { "task_context": {
  "source": "launch_environment", "variable": "OPENSHARD_TASK_ID",
  "evidence": "declared", "bound_at": "2026-09-25T10:00:00Z", "bound_by": "SessionStart"
} }
```

`evidence: declared` says who vouches for the relationship: the person who
launched the agent -- not a hook, not the agent, not Openshard. Every hook,
tool and session fact on the same receipt keeps the evidence level it always
had (`directly_observed`, `agent_reported`, `git_observed`); no Event is
ever labelled `declared`. The provenance block stays in the local record;
the sync projection is unchanged apart from the `task_id` it already carries.

**Rules.**

* **One receipt per agent session.** Sessions sharing a `task_id` are
  correlated, never merged: each keeps its own `receipt_id`, `shard_id`,
  executor and evidence, even when two agents hand over the same session id.
* **First valid declaration wins, immutably.** It binds while the session's
  receipt does not exist yet (up to and including the first prompt). A later
  id that disagrees -- or one that first appears after the receipt was
  written without one -- is refused, so a receipt's task is never reassigned
  or attached after the fact; it is only counted in
  `capture.task_context_conflicts`.
* **Observational, never enforcement.** Nothing is blocked, rewritten or
  rejected because of a task id (a conflicting or malformed one still gets
  the usual empty `200`); capture reports, it does not gate the agent.
* **Legacy is byte-for-byte legacy.** Without a declaration a record has no
  `task_id`, no `task_context`, and queue lines keep their old shape.

## Agent identity (never inferred from the model)

| Agent | `executor` | Receipt "Executor" | `capture.agent` / `agent_vendor` | Provider / model |
|---|---|---|---|---|
| Claude Code | `claude_code_hooks` | Claude Code (external) | `claude_code` / Anthropic | model from the status line (unchanged) |
| Codex | `codex_hooks` | Codex (external) | `codex` / OpenAI | model slug from every hook payload; provider not in hook payloads, read from `session_meta.model_provider` in the session file when readable (`vendor_telemetry`) |
| OpenCode | `opencode_plugin` | OpenCode (external) | `opencode` / — | `providerID/modelID` OpenCode reports on the user/assistant message, only when present |
| Google Antigravity | `antigravity_hooks` | Google Antigravity (external) | `antigravity` / Google | `modelName` from every hook payload; every distinct model kept; provider **not** exposed (Antigravity also runs non-Google models), so not recorded |
| Grok Build | `grok_build_hooks` | Grok Build (external) | `grok_build` / SpaceXSI | the terminal's hooks name neither. Model and token counts come from the session's own `usage.json`, matched to the turns the Receipt covers; provider not recorded; a list-rate estimate for Grok 4.7 when the turns together used 200,000 input tokens or fewer, because Grok charges longer requests double and the file does not say how long each was. SpaceXSI (formerly xAI) is the vendor of the *agent*, never inferred as the model provider |
| Grok Build desktop app (formerly Cursor) | `cursor_hooks` | Grok Build (external); Cursor (external) on Receipts recorded under that name | `cursor` / SpaceXSI | `model` from the hooks; tokens and price only from a later matched usage report |
| Goose | `goose_hooks` | Goose (external) | `goose` / — | model, provider and token counts from Goose's own session database (`usage_ledger`), plus its price when it has one |
| Deep Agents Code | `deep_agents_hooks` | Deep Agents Code (external) | `deep_agents` / LangChain | model from `SessionStart`; no token counts or price reach a hook or the session file |
| Pi | `pi_extension` | Pi (external) | `pi` / — | model, provider, tokens and price Pi reports for each reply |
| Devin (cloud; CLI untested) | `devin_hooks` | Devin (external) | `devin` / Cognition | none documented |
| Factory Droid | `droid_hooks` | Factory Droid (external) | `droid` / Factory | model and token counts from Droid's own session file, when the session began in this Receipt; no price from Droid; a list-rate estimate only for a model Openshard has a rate for |
| Muse Code | `muse_code_hooks` | Muse Code (external) | `muse_code` / Meta | model and provider on every hook, token counts on `PostLLMCall`; no price |
| Hermes Agent | `hermes_hooks` | Hermes Agent (external) | `hermes` / Nous Research | `model` and `provider` Hermes reports on its request hooks (`provider/model` slug), only when present; token counts as Hermes reports them; no cost |

Every one of these is `origin = external_observed`, `capture_depth =
partial` (`history/shard.py`): Openshard observed the session, it did not
execute or verify it. `executor == "opencode"` (no `_plugin`) still means
Openshard *routed* work to OpenCode itself and is unaffected.

The profile table is `openshard/adapters/capture_agents.py`. The fold in
`adapters/claude_hooks.py` stores the agent key on the staging buffer and
looks every label up from the profile; it never branches on an agent name.

## Canonical event mapping

| Agent event | Openshard event | Canonical Event(s) staged | Evidence |
|---|---|---|---|
| Codex `SessionStart` / OpenCode `session.created` | `SessionStart` | `session.started` (first hook) | directly_observed |
| Codex `UserPromptSubmit` / OpenCode `chat.message` | `UserPromptSubmit` | `session.activity` "user prompt submitted"; first prompt becomes the task excerpt and mints the Shard | directly_observed |
| Codex `PostToolUse` / OpenCode `tool.execute.after` | `PostToolUse` | `tool.invoked` (file tools: target = repo-relative path the agent *tried* to change, status **unknown**; shell: summarized command, status unknown; other tools: name only) | agent_reported |
| OpenCode `file.edited` | `FileEdited` | none (OpenCode publishes it only after a successful write, so the path is kept for the git-unavailable fallback) | — |
| Codex `Stop` | `Stop` | `session.activity` "assistant turn completed"; fold | directly_observed |
| OpenCode `session.idle` | `SessionIdle` | `session.activity` "session idle (turn completion not confirmed)"; fold; **never** a completed turn (`turn_count` untouched, `idle_count` incremented) | directly_observed |
| Codex `Interrupt` | `Interrupt` | `session.activity` "turn interrupted by user"; fold | directly_observed |
| Codex `SessionEnd` / OpenCode `session.deleted` | `SessionEnd` | `run.completed` status **unknown**; fold; buffer removed | directly_observed |
| OpenCode `message.updated` (assistant, completed) | usage report | none; provider/model, cost and tokens recorded per message id | agent_reported |
| fold (every Stop/SessionEnd, throttled tool hooks) | — | `file.changed` from `git diff` against the session-start HEAD, each with `metadata.attribution` (see *Change attribution*) | git_observed |

Codex's `apply_patch` names its files in patch headers (`*** Add File:`,
`*** Update File:`, `*** Delete File:`, `*** Move to:`); only those header
lines are read, never the patch body, and they name the files Codex
*attempted* to change (the `tool.invoked` target), never file evidence.
MCP tools (`mcp__server__tool`) are recorded by name only.

### Codex payload audit (what is read, on what authority)

Confirmed against OpenAI's Codex hooks reference
(`developers.openai.com/codex/hooks`):

| Field | Status | How Openshard treats it |
|---|---|---|
| events `SessionStart`, `UserPromptSubmit`, `PostToolUse`, `Stop`, `SessionEnd`, `Interrupt` | documented | subscribed; `Interrupt` is activity, never completion |
| `PostToolUseFailure` | **does not exist** in Codex (`PostToolUse` also fires for non-zero Bash exits) | a document naming it is not a Codex hook; a Codex `PostToolUse` is never a success signal |
| `session_id`, `cwd`, `hook_event_name`, `model` | documented | read (model slug preserved, bounded) |
| `tool_name` = `Bash` | documented hook-facing name for shell commands, including `exec_command` / unified-exec completions | command tool; `tool_input.command` (string) summarized |
| `tool_name` = `apply_patch` | documented | file tool; patch envelope read from `tool_input.command`, headers only |
| `tool_name` = `Edit` / `Write` | matcher aliases only; hook input still reports `apply_patch` | name-only record, no file evidence |
| `shell`, `exec_command`, `local_shell`, `shell_command`, `unified_exec` as `tool_name` | internal names, not hook-facing | name-only record, never a command |
| `SessionEnd.reason` | documented (currently only `other`) | read; `end_reason` is **not** read |
| `SessionEnd` / `Interrupt` timeouts | documented: default 1 s, max 3 s | hooks installed with 3 s and `--no-spawn` |
| `async: true` on command hooks | documented (SessionEnd always synchronous) | `PostToolUse` installed async |
| `tool_input.command` as an argv list | pre-hooks tool shape, unconfirmed on the wire | tolerated: joined into the scrubbed command summary only |
| `tool_input.patch` | community hook templates only, unconfirmed | tolerated after `command`; headers only |
| `prompt`, `stop_hook_active` | Claude Code field names Codex's vocabulary mirrors, not shown in the reference examples | `prompt` feeds only the scrubbed task excerpt; `stop_hook_active` is carried, never acted on |
| `turn_id`, `tool_use_id` | documented | tie a hook to the lines of Codex's own session file |
| `permission_mode` | documented | recorded as reported (`runtime_configuration`) |
| `agent_id` | present on a sub-agent's hooks, with the parent's `session_id` | its tools count for the turn that started it; its file never replaces the parent's |
| `tool_response` | documented | never read |
| `transcript_path` | documented; transcript format is explicitly unstable | retained only as a transient locator; at fold time Openshard reads session identity, model/provider identifiers, token counts per request, the turn's effort, approval policy, sandbox and network setting, and each command's exit code, then discards the locator. Prompts, replies, commands and output are not read from it for this |

Every unconfirmed shape can only *under*-report: a malformed or unknown
`tool_input` yields a tool record with no file targets and no command,
never invented evidence.

## Evidence and privacy semantics (fail closed)

* **A hook never makes a check Openshard-verified.** A test command is a
  `tool.invoked` with `command_kind = test`. Its outcome is recorded only
  where the agent documents one per command (Verification v2, below), and
  then always as `agent_reported`; `directly_observed` outcomes come only
  from `openshard verify`.
* **File-tool success needs a provider signal.** Claude Code documents
  `PostToolUse` as firing only after a tool completed successfully
  (failures go to `PostToolUseFailure`), so a Claude file edit is
  `passed` and joins the hook-reported file list -- unchanged. Codex's
  `PostToolUse` also fires for failed commands and OpenCode's
  `tool.execute.after` carries no outcome, so their file tools are
  recorded as `unknown` (target = the attempted path) and contribute
  **no** hook-reported paths; only OpenCode's `file.edited` (published
  after a successful write) does. Git-observed changes are evidence on
  their own for every agent.
* **Idle is not completion.** OpenCode's `session.idle` also follows an
  aborted turn, so it never increments `turn_count`, never sets
  `last_turn_completed_at` / `duration_seconds`, and the record's
  `task_status` stays `in_progress` (or `ended_no_turn` after
  `session.deleted`); `capture.idle_count` / `last_idle_at` record what
  was seen. OpenCode exposes no positive "turn finished successfully"
  signal the plugin forwards, so none is claimed.
* **Cost / tokens**: Claude Code's cost is the status line's
  `cost.total_cost_usd` delta over the session -- Claude Code's own
  estimate, so `cost_provenance: agent_reported`. Its tokens are summed at
  fold time from the API `usage` Claude Code writes in the session
  transcript (`transcript_path`, plus `subagents/*.jsonl`), counted once per
  `message.id` and only for messages stamped inside this Receipt's window
  (`tokens_provenance: provider_reported`, `capture.tokens_source:
  transcript`, a local per-model breakdown in `capture.usage_by_model`).
  Only `type`, `timestamp`, `message.id`, `message.model` and
  `message.usage` are read; neither the transcript's content nor its path
  is stored. The status line's `context_window.current_usage` is the last
  API call only and is never recorded as session totals: without a
  readable transcript tokens stay unknown with
  `capture.tokens_not_recorded_reason: transcript_unavailable`. A session that
  took a prompt but never showed a reply, a finished tool call or a finished
  turn says `no_agent_reply_seen`. Codex hooks do not carry token counters directly, but they do expose `transcript_path`: when that runtime transcript proves the same session id, Openshard counts each model request of the turn, its sub-agents' included (`adapters/codex_turn.py`). Tokens are `vendor_telemetry`; cached input and cache writes are separated from uncached input, and every request is priced at its own model's dated list rate. A Codex too old to label its requests by turn is read by its cumulative `token_count`, and priced only when one known model served it. Otherwise tokens/cost stay *Not recorded* rather than guessed, and the Receipt says why. Without tokens (Codex only): `transcript_has_no_usage`, or `earlier_usage_not_separable` for a session picked up partway. With tokens but no cost (any agent): `model_not_identified` (no model named, or several behind one total), `no_official_rate_for_usage`, `usage_incomplete`, `usage_billed_beyond_list_rates` or `cache_write_duration_not_reported`. OpenCode
  reports `cost` and `tokens` on each assistant message; the buffer keeps
  the latest report per message id and sums them, so a message re-reported
  while streaming replaces rather than adds; stamped `agent_reported` and
  displayed as an estimate. OpenCode reports `cost: 0` when it has no
  pricing for the model, which is "unknown", not "free": a cost is
  recorded only when at least one per-message cost is strictly positive
  (the sum of the positive ones, a lower bound); otherwise the receipt
  shows *Not recorded*, never `$0.00`. Tokens are kept either way.
* **Context window**: `capture.context_window` says how full the lead agent's
  context window was: `tokens` at the last request, `start_tokens` at the
  first, `peak_tokens` at the fullest, and `window_tokens`, its size. Claude
  Code's requests come from its transcript and the size from its tool and
  `Stop` hooks (2.1.345 or later) or its status line; Codex's both come from
  its session file, where the size is the part Codex lets itself use.
  OpenCode, Pi and Goose report each request but no size. Claude Code's
  summaries of the conversation are counted in `compactions`. Sub-agents have
  windows of their own and are left out. For Claude Code, `made_of` says what
  the tokens were: `already_there` at the first request (or after a summary),
  then `replies`, `messages`, `files`, `commands`, `web`, `connectors`,
  `helpers` and `other`. It is worked out from how much each request grew, so
  the parts add up to `tokens`. Where several things were added at once, their
  share goes by length, and `split_by_size` counts those tokens. Only lengths
  are measured; no content is kept. Other agents don't give enough to tell. Whatever is
  missing carries `not_recorded_reason` or `window_not_recorded_reason`. Do
  not add these up over Receipts.
* **Model / provider**: preserved as the agent reports them, sanitized and
  bounded. A provider is never guessed from a model name; OpenCode's record
  is `provider/model` only when OpenCode itself exposed both. Claude Code's
  provider is read from the environment it gives its hook processes
  (`capture.provider_source: agent_env`): `CLAUDE_CODE_USE_BEDROCK` ->
  `amazon_bedrock`, `CLAUDE_CODE_USE_VERTEX` -> `google_vertex`,
  `CLAUDE_CODE_USE_FOUNDRY` -> `microsoft_foundry`, none of them ->
  `anthropic`, unless `ANTHROPIC_BASE_URL` routes to a gateway (then
  unknown). `CLAUDE_CODE_ENTRYPOINT` is kept raw as `capture.surface`
  (`cli`, `sdk-cli`, `claude-vscode`, ...). The command-hook client derives
  both and sends them on its own header (`X-OpenShard-Agent-Env`), since
  the capture service does not share Claude Code's environment; the first
  observation in a session wins.
* **Billing basis** (`capture.billing_basis`, `billing_basis` in
  `history --json` and the sync envelope): how the run's usage is paid for,
  so the Platform can label a cost *billed · API key* or *covered by your
  subscription*. The same client header carries it. It comes from presence
  checks only: no credential value is read into the Receipt or logged.
  Claude Code, in its documented credential order: a Bedrock / Vertex /
  Foundry flag or a non-Anthropic `ANTHROPIC_BASE_URL` is unknown (that
  account's terms are not visible); a cloud session (`CLAUDE_CODE_REMOTE`)
  is `subscription`; `ANTHROPIC_AUTH_TOKEN` is unknown; `ANTHROPIC_API_KEY`
  is `api_billed` when non-interactive (`CLAUDE_CODE_ENTRYPOINT`
  `sdk-cli`/`sdk-ts`/`sdk-py`). An interactive session may have declined
  the key, and declining it leaves a subscription login as the only way to
  run, so there it is `api_billed` only when no login exists: no
  `CLAUDE_CODE_OAUTH_TOKEN`, no `claudeAiOauth` entry in
  `.credentials.json`, and a readable `.claude.json` (in
  `CLAUDE_CONFIG_DIR` or the home directory) without `oauthAccount`, and
  on macOS the Keychain reporting no Claude Code login item. Any login
  signal, or anything that cannot be told, is unknown; `apiKeyHelper` in the user, project or managed settings
  file is `api_billed`; `CLAUDE_CODE_OAUTH_TOKEN` is `subscription`; an
  Anthropic profile or federation credential is unknown; otherwise a
  claude.ai login in `.credentials.json` with a `subscriptionType` is
  `subscription`, and so, on macOS, is the Keychain login item existing
  beside an `oauthAccount` and no `primaryApiKey` in `.claude.json` (the
  item alone is not enough: it also holds MCP servers' OAuth tokens). The
  Keychain is asked only whether the item exists:
  `/usr/bin/security find-generic-password -s "Claude Code-credentials"`
  (suffixed `-<first 8 hex of sha256(config dir)>` when
  `CLAUDE_SECURESTORAGE_CONFIG_DIR` or `CLAUDE_CONFIG_DIR` names one), never
  with `-w` or `-g`, no shell, a 1 s timeout, output discarded; exit 0 is
  present, 44 absent, anything else unknown. A name derived from
  `CLAUDE_CONFIG_DIR` is not verified, so not finding it proves nothing. Codex: only `auth_mode` in `$CODEX_HOME/auth.json`
  is read, `apikey` -> `api_billed`, `chatgpt` -> `subscription` unless
  `OPENAI_API_KEY`/`CODEX_API_KEY` is also set; a non-OpenAI
  `model_provider` or `OPENAI_BASE_URL` is unknown. Cursor, OpenCode and
  every other agent: unknown. Unknown is never written; the field is simply
  absent, as it is on older Receipts. Not observable, so not checked:
  settings passed with `--settings`, server-managed settings and a Claude
  apps gateway session.
* **A turn that stopped on an error**: Claude Code fires `StopFailure`
  instead of `Stop` when a turn ends on an API error. It is folded as a
  `SessionIdle` snapshot (never a completed turn) and adds the completeness
  reason `stopped_at_cap` (`error: max_output_tokens`) or `stopped_on_error`
  (any other documented value; an undocumented one is `unknown`), so the
  Receipt's `Partial` says why. These are the agent's report. Openshard's
  own idle timeout stays `session_idle_sealed`; a lost VM cannot be observed
  from inside it and is never claimed locally.
* **A turn that was already running when capture began** (Openshard was
  installed or enabled while the agent worked) adds the completeness reason
  `started_partway`: its earlier tokens and cost are on no Receipt, so the
  recorded ones are a lower bound.
* **A status-line cost that did not move** is not recorded as `$0`: the cost
  stays blank, with a reason.
* **End of session (git)**: at `SessionEnd` (or the idle sweep) capture
  records `git_end_head` and `session_commits` (`git_observed`). A commit
  counts only when it is reachable from the end HEAD but not the start
  HEAD, this checkout's HEAD reflog shows it being *created* (commit,
  amend, merge commit, cherry-pick, revert, `am`, a non-fast-forward merge
  or pull -- never a fast-forward, and never a rebase pick, which can
  rewrite commits made before the session: those are left out rather than
  claimed) between session start and 2 minutes after its last
  hook, its committer time is in that window, and the agent's own tool
  calls include a commit-making `git` command that returned shortly after
  it. Without a reflog the list is unknown. The synced `commit` is the end
  HEAD only when it is one of those; `pr_url` only when `gh pr list --head
  <branch>` (with a `gh api` REST fallback when GraphQL fails; 5 s timeout each, capture service only -- never in a hook process
  Claude Code waits on) reports a PR whose head is a session commit.
  `OPENSHARD_PR_LOOKUP=off` disables that lookup.
* **Cost without a status line** (headless `claude -p`): the transcript
  usage is priced per model at the official list rate, 5-minute and
  1-hour cache writes each at their own published rate
  (`cost_provenance: official_rate_estimate`). Cache writes without the
  5m/1h split, or incomplete usage (subagent transcripts capped,
  `capture.tokens_incomplete_reason`) leave the cost unknown
  (`capture.cost_not_recorded_reason`). So does a model without a rate when
  it did all the work. When it did only part (Codex's "Codex Auto Review"),
  the cost is what the other models came to, shown as "at least", and
  `capture.unpriced_models` names the one left out.
  Transcripts are read incrementally and only under `~/.claude/projects`
  (or `$CLAUDE_CONFIG_DIR/projects`).
* **Owner**: `owner` is stamped only from an explicit `identity.owner`
  (`openshard config set-owner "<name>"`, user-global; `--repo` writes this
  repository's `.openshard/config.yml`, which wins), or, when none is set, from
  the person who approved `openshard login`. Never inferred from git or organisation data.
* **Checks re-run**: a check command that failed and then passed on a
  re-run reads `passed`. The status follows each command's latest reported
  outcome (commands keyed by a hash of their scrubbed text);
  `checks_attempted` counts every run, `checks_passed` / `checks_failed`
  count commands by latest outcome, and the failed run stays in `checks`
  and `capture.check_runs`.
* **Never stored**: transcripts / `transcript_path` (the path lives only on
  the transient staging buffer and capture queue), `tool_response` /
  tool output and error text (only a shell command's outcome markers and exit code are
  read from them, never output or error text; see Verification v2), `last_assistant_message`, patch bodies, tool arguments other
  than the file path / command, absolute paths outside the repository,
  environment variables. Prompts are reduced to a secret-scrubbed, 300-char
  excerpt of the *first* prompt (the Shard task); commands to a scrubbed,
  100-char summary. The OpenCode plugin already truncates what it sends
  (400 chars, so an OpenCode prompt's recorded length is at most 400; a shell
  command is sent whole since plugin v7, so a commit or check at its end is
  seen) and never reads tool output.
* **Steering** (`docs/steering-capture.md`): every human prompt, and each
  message an agent's own log shows as sent mid-turn, is classified locally
  into an intent; only the intent, confidence, rule id and length in
  characters are kept, never the text. Each agent's own local log is read on
  the machine where it runs, for steering only: the Claude Code transcript
  (`queue-operation`, interrupt markers, tool rejections), the Codex rollout
  (`task_started` / `user_message` / `turn_aborted`, `rejected by user`),
  Cursor's agent transcript (`turn_ended`) and `state.vscdb`
  (`userDecision`, read-only), Antigravity's `transcript.jsonl`
  (`USER_INPUT` steps), Grok Build's `updates.jsonl` and Hermes' `state.db`
  (`steer` / `_queued_prompt` rows, read-only). Files changed between turns
  come from git (paths and counts only). Only the prompt that starts a task
  names a Receipt; a continuing Receipt is the task's title and turn number.
* **Session boundary**: one agent session = one Shard, attempt 1 — exactly
  the Claude rule. Sessions are never grouped by prompt text or timing, and
  two agents' sessions never merge: staging buffers and capture-service
  queue files are scoped per agent (`<agent>.<sid>.json`,
  `<agent>.<sid>.queue.jsonl`; Claude Code keeps its pre-PR12 names) and
  records are upserted by `(executor, capture.session_id)`. Pre-PR12
  buffers and queue lines carry no `agent` field and are read as Claude
  Code sessions.
* **Repository isolation**: Codex's `cwd` and OpenCode's `worktree` resolve
  to the nearest git root exactly as Claude's `cwd` does; the home
  directory is refused as a capture root; `.codex/`, `.opencode/`, `.cursor/`,
  `.agents/hooks.json` and `.grok/hooks/openshard.json` join
  `.openshard/`/`.claude/` as local state that is never counted as the
  task's changed files.
* **Deleted worktrees**: a linked worktree has its own `.openshard/`, which
  `git worktree remove` deletes without a warning. While the capture service
  runs, it copies that history to
  `<OPENSHARD_HOME>/worktrees/<name>-<key>/`. Once the worktree is gone,
  `openshard history` in the main checkout says where the copy is, and
  anything not yet sent to a linked Platform is sent from it, unless either
  checkout switched sync off. Copies are not removed automatically. Work
  recorded after the service's last pass (at most five minutes, sooner after
  a turn ends) or without the service is not copied.

## Verification evidence (v2)

External-agent receipts used to show *Attempted (unverified)* or *Not run*
because hooks show that a check command ran but rarely how it ended.
Verification v2 records the strongest outcome each agent's **current official
documentation** defines, and adds a way for Openshard to re-run checks itself.
The evidence rules stay strict:

| What happened | `verification.status` | `source` |
|---|---|---|
| No check command observed | `not_run` | `directly_observed` (hook stream seen) |
| Check invoked, outcome not available | `unknown` + `outcome_not_observed` | `directly_observed` (the invocation) |
| Agent's hook reported the outcome (exit code / success-only event / failure event) | `passed` / `failed` / `partial` | `agent_reported` |
| Interrupted, timed out, denied or backgrounded command | `unknown` (a failed *tool call*, never a failed *check*) | as above |
| `openshard verify` ran the check and read its exit code | `passed` / `failed` | `directly_observed`, mode `openshard_executed` |
| ...on a clean commit (same HEAD, no tracked change after) | same, plus `artifact_sha` | `directly_observed`; binding established by git |
| `openshard verify --ci` found GitHub check runs for the exact artifact commit | `passed` / `failed` (cancelled: `unknown` + `ci_cancelled`) | `independently_verified`, mode `ci_report`, always with `artifact_sha` |

A pass is never manufactured: a missing, truncated, conflicting (exit code vs
event) or undocumented signal leaves the check `unknown`. Receipts label
agent-reported outcomes on screen (`Checks  1/1 passed (agent-reported)`);
the synced `checks` string is unchanged, and `verification.source` carries
the distinction across sync.

### One interpretation for every surface

`history/verification_truth.py` is the single reader of this evidence. The
receipt's `Verified` row, `openshard last` / `last --json`
(`verification_truth`), `proof last`, `trust last`, the Home screen's
`Verify` column, the quality summary and the CI policy check all call it,
so they cannot disagree. It states three things:

| Field | Values | Meaning |
|---|---|---|
| `authority` | `directly_observed`, `git_verified`, `independently_verified`, `agent_reported`, `none` | who vouches for the *current* outcome |
| `state` | `verified_passed` / `verified_failed` / `verified_partial`, `agent_reported_passed` / `_failed` / `_partial`, `attempted_unverified`, `manual_review`, `skipped`, `not_run`, `not_observed` | the strongest claim the evidence supports |
| `effective_status` | `passed`, `failed`, `partial`, `skipped`, `manual_review`, `not_run`, `unknown` | the flat token older consumers use |

Rules, in order:

1. Later evidence attached to the receipt describes the current state. The
   newest conclusive attestation wins: an `openshard verify` re-run that ran
   at least one check (`basis: post_session`) or a CI verdict bound to a
   commit (`basis: ci`, authority `independently_verified`). One refinement:
   when CI reported on the very commit the newest re-run tested, CI's
   verdict stands in for that re-run (same artifact, stronger source) unless
   the re-run *failed*. A failure is never hidden by a pass, and a weaker
   pass never overrides a CI failure on the same commit. The session's own
   claim stays visible as `claim_status` / `claim_source` ("the agent had
   reported passed"), and `history` lists every piece of evidence oldest
   first. An attestation that concluded nothing (nothing ran, CI cancelled)
   overrides nothing; a sidecar block of the wrong source or mode, or a CI
   block with no commit, is never promoted.
2. An observed outcome (`directly_observed`, `git_verified`,
   `independently_verified`) is reported as it is.
3. An **agent-reported pass is `unknown`**: shown as
   `Not verified by Openshard (agent reported 1/1 passed)`, weak proof
   (`partial`, detail `agent_reported_passed`) in the proof contract, and the
   `verification_unverified` penalty in the trust score. It is never
   "Verification passed". An agent-reported *failure* stays `failed`: a
   claimed failure can lower confidence, never raise it.
4. `integrity` is the record's checksum state. A `mismatch` is an unsafe proof
   finding (`content_hash_mismatch`, proof `unsafe`, exit 1) and zeroes the
   trust score, because none of an edited record's signals can be trusted.
   The receipt row reads `Checksum matches` / `Checksum mismatch (record
   edited after it was written)`: the hash is an unkeyed SHA-256, so it
   detects edits and says nothing about who wrote the record. A record whose
   hash is recomputed after an edit reads as matching again; that is the
   limit of an unkeyed checksum, and the wording never claims more.

Activity failures are kept apart from verification. A shell command the
agent reports as exited non-zero -- whichever hook carried it -- counts in
`capture.command_failure_count`, is listed under the receipt's `Activity`
(`Shell × 2 (1 failed)`, then the scrubbed command with its exit code and
whether Openshard's own re-run rules would re-run it, e.g. `outside
Openshard's re-run rules (not enforced)` for `rm -rf /`; Openshard only
observed the command, so nothing was blocked), and appears in the summary
sentence. It is never a verification check, and `tool_failure_count` (the agent's own tool-failure
events, also what telemetry reports) is unchanged.

### Integration audit (latest official docs, 2026-09)

| Agent | Check invocation | Check result | Exit / error | Transcript | Model / provider | Now recorded |
|---|---|---|---|---|---|---|
| Claude Code | `PostToolUse` / `PostToolUseFailure`, Bash + PowerShell `tool_input.command` | `PostToolUse` is documented success-only; a non-zero exit fires `PostToolUseFailure` | `error` first line `Exit code N` (the only stable part); `is_interrupt`; timeout line | `transcript_path` (read at fold for token `usage`, context window/`compact_boundary`, subagents and steering) | status line `model.id`; `SessionStart`/`Stop`/tool `model`, `PostModelSwitch.to_model`; provider from hook env (`agent_env`) | foreground Bash `PostToolUse` -> `passed`; `Exit code N` -> `failed` + N; interrupt/timeout, `run_in_background`, `backgroundTaskId`, `interrupted` -> `unknown` |
| Codex | `PostToolUse` Bash | none in hook payload (`PostToolUse` fires for non-zero exits too); `CommandExecution` `exit_code` in session file | none documented in hooks | `transcript_path` (documented as unstable; read for usage, setup, provider and command exit codes) | `model` every event; `session_meta.model_provider` from session file when readable | `exit_code` from session file -> `passed` / `failed`; else `unknown` |
| Cursor | `postToolUse` / `postToolUseFailure` `Shell` | `tool_output` JSON; the reference `Shell` example carries `exitCode` | `exitCode`; `failure_type` (`error`/`timeout`/`permission_denied`); `is_interrupt` | `transcript_path` (read for steering only) | `model` / `model_id`; no provider | `exitCode` -> `passed` / `failed`; timeout / denied / interrupt -> `unknown`; no `exitCode` -> `unknown` |
| OpenCode | `tool.execute.after` `bash` | not documented (source: `output.metadata.exit`, null on timeout/abort) | not documented | not exposed to plugins | `providerID` / `modelID` on messages | unchanged: `unknown` (source-only field not relied on) |
| Google Antigravity 2.0 | `PostToolUse` `run_command` (`CommandLine`) | `error`: "detailed runtime error message if the tool call failed. Empty if successful" | non-empty `error` only; no exit code; `exit status N` is display text | `transcriptPath` (full conversation, no schema; read for steering only) | `modelName` every event; no provider | non-empty `error` -> `failed`; empty `error` stays `unknown` (see below) |
| Hermes Agent | `post_tool_call` `terminal` | `status` `ok` / `error` / `blocked` / `cancelled` | `result` JSON (runtime-verified: a completed command carries `exit_code` with `error` null, whatever it exited; a set `error` means no command result; `error_type` / `error_message` text not read) | `~/.hermes/state.db` (read for steering only) | `model`, `provider` on request hooks | foreground `exit_code` -> `passed` / `failed`; `background` (spawn acknowledgement), `error` / `blocked` / `cancelled`, unparseable result -> `unknown` |
| Grok Build | `PostToolUse` `run_terminal_command` | `toolResult.exit_code` (bundled hooks reference); `PostToolUse` fires even for non-zero exits | `exit_code`; `toolResultTruncated` | `updates.jsonl` (steering) and `usage.json` (model/tokens) | not in hooks | `exit_code` -> `passed` / `failed`; truncated -> `unknown` |
| Goose 1.64.0 | `PostToolUse` / `PostToolUseFailure` `shell` | `tool_output.structuredContent.exit_code` | the same exit code on a failure | sessions.db (read for usage only) | session database | exit code -> `passed` / `failed`; none -> `unknown` |
| Deep Agents Code 0.1.88 | `PostToolUse` / `PostToolUseFailure` `Bash` | `tool_response.artifact.exit_code` | the same exit code on a failure | not read | `SessionStart` | exit code -> `passed` / `failed`; none -> `unknown` |
| Pi 1.12.0 | `tool_result` `bash` | `structuredContent.exit_code` | the same exit code on a failure | not read | every event | exit code -> `passed` / `failed`; none -> `unknown` |
| Devin (cloud; CLI untested) | `PostToolUse` `exec` | the exit line Devin adds after the output | the same exit line | not read | none | exit code -> `passed` / `failed`; none -> `unknown` |
| Factory Droid 1.42.0 | `PostToolUse` `Execute` | last line of `tool_response`, `[Process exited with code N]` | no hook runs for a failure: the next hook reads it from the transcript | transcript (failed calls only) and `<session>.settings.json` (usage) | session file | exit code -> `passed` / `failed`; refused or stopped -> `unknown` |
| Muse Code | `PostToolUse` / `PostToolUseFailure` | `exit_code` in `tool_response`, or in `error` when it failed | `exit_code` in `error` JSON (other error text not read) | not read | every event | exit code -> `passed` / `failed`; none -> `unknown` |
| Grok Bot (Cursor) | OTel shell action | none attributable: shell actions carry no exit code or output; the only shell status is a metric without correlation ids | none | none | none | unchanged: `unknown` (`outcome_not_observed`) |

**Antigravity 2.0 specifically.** The current contract includes
`PostToolUse` after execution, an `error` string, `transcriptPath` and
`modelName`, and the reference example is a `run_command` `npm test` with
`"error": "exit status 1"`. A non-empty `error` is therefore recorded as the
agent's failure report, as before. An **empty** `error` is deliberately
*not* read as a command pass. "Successful" is defined for the tool call.
`run_command` hands a command still running after `WaitMsBeforeAsync` to the
background, so the call can complete before the command exits, and no exit
code is documented. Also new: a `PostToolUse` document with no
`toolCall.name` is ignored, because CLI builds before 1.1.9 fired it on
non-tool steps. `modelName` stays verbatim (e.g. `gemini-3.6-flash-medium`,
never split into a provider). `transcriptPath` is read for steering facts only, never for outcomes. To get
a real outcome for Antigravity (or Codex, OpenCode, Hermes, Grok Bot), run
`openshard verify`.

### `openshard verify`: post-session re-run

```
external agent completes
  -> openshard verify [--receipt ID] [--from-observed] [--approve] [--dry-run] [--json] [--strict]
  -> checks: verification_commands in .openshard/config.yml (a list; the older
     single verification_command also works), else the detected test command;
     with --from-observed, also the check commands the agent ran
  -> each classified by the native safety rules: blocked never runs,
     needs_approval runs only with --approve, safe runs (argv, never a shell)
  -> Openshard reads each exit code: 0 passed, non-zero failed; a timeout or a
     command that cannot start is unknown (check_not_completed)
  -> a non-zero exit whose output shows the project could not be set up to
     run the check is unknown too (verifier_setup_failed), with the reason:
     an incomplete install (Electron's binary or a native module missing
     because install scripts were skipped) always; a missing command, Python
     module, npm script or package, or a runner killed by a signal, only when
     no test results were reported. Once results are reported it stays failed
  -> when such a check's output holds one runner summary (vitest, jest,
     pytest, mocha, node --test) with every test passing, its counts are kept
     on the check (reported_runner/passed/failed/skipped) as partial evidence;
     the check is still unknown and the Receipt is never Verified by it
  -> one attestation appended to .openshard/verifications.jsonl
```

* **Binding.** `artifact_sha` is set only when the tree was a clean commit
  before the run (no tracked or untracked change) and still has the same
  HEAD with no tracked change afterwards. Untracked files a check writes,
  such as caches, do not unbind it. Otherwise the result is recorded
  unbound (`artifact_not_bound`), and the outcome itself is still real.
* **Never written into a receipt.** Receipts are content-hashed, and a hook
  session's line is rewritten on every fold, so the re-run lives in the
  sidecar and names the receipt (`receipt_id`, else `run_id`).
  `openshard last --more` shows `Re-verified: 1/1 passed @ <sha> (Openshard re-run)`
  and `last --json` carries `post_session_verification`. The receipt's own
  session evidence is left as it was, and every surface reads the
  attestation through the shared interpretation above, so a failed re-run
  shows as failed in the `Verified` row, `proof last`, `trust last` and Home.
* **Exit code.** By default `verify` records evidence and exits 0 whatever
  the outcome. `--strict` makes the exit code carry the result for scripts
  and CI: `1` when an executed check failed, `2` when a planned check could
  not run (blocked, needing approval without `--approve`, executable not
  found, timed out), nothing was run, or the result still needs review (the
  change weakened its own tests, or fails them as they were before it). `0`
  means every check passed and nothing holds the result back; with uncommitted
  changes it is still not bound to a commit. The attestation is recorded in every case. A future release may make strict the default
  behind a deprecation notice; until then the default stays evidence-only.
* **`--commit <sha>`** picks checks from what the commit changed
  (`verification/change_checks.py`); a configured `verification_commands`
  contract always wins. When every changed path is documentation, nothing
  runs and the attestation is `not_run` with `no_checks_applicable`, shown
  as `No checks needed: documentation-only change (nothing run; not
  verified)`. It is never verified, passed or failed, has no
  `artifact_sha`, and is sent to the Platform as `not_run`. Documentation
  means: `*.md`, `*.rst`, `*.txt`, `*.adoc` and `.gitignore` at the
  repository root; text and images under `docs/` or `doc/`; and README,
  LICENSE, CHANGELOG and similar files anywhere. Paths under test, fixture,
  `.github/` or dependency folders, `requirements*.txt`, config files and any
  other nested Markdown (it may be package data) are code, so the normal
  selection, and its whole-suite fallback, still applies.
* **Timeouts.** A check stopped by `--timeout` (default 600 seconds) is
  `unknown`, and the CLI says so plainly: `<check> timed out after 600s and
  was stopped, so the outcome is unknown (not passed, not failed). To allow
  longer, re-run with --timeout SECONDS`.
* **Observed commands** are re-run only on request, only when the stored
  summary is complete (not redacted, not at the 100-character cap where it
  may be truncated), and only when classified safe. Shell chaining is
  blocked.
* **Read-only checkers** a contract names are treated as safe, but never
  with a writing flag: `ruff check`, `ruff format --check`, `mypy`,
  `flake8`, `pylint`, `black --check`, `tsc --noEmit`, `go vet`.
* **Evidence, not policy.** `verify` exits 0 whatever the outcome and gates
  nothing. Output streams to the terminal (discarded under `--json`) and is
  never stored.

### Current state versus the original Receipt

A Receipt records what was known when the session ended and is never
rewritten. Evidence that arrives later is appended to
`.openshard/verifications.jsonl` and joined at read time (`last`, `history`,
the TUI, MCP and the hosted projection all read the same interpretation,
`history/verification_truth.py`: the `Verified` row, the turn `Status` row's
`(unverified)` suffix and the `history` checks column), so the same Shard
can read, over time:

```
T1  session     agent reported   failed   0 passed, 1 failed
T2  re-run      Openshard        passed   8/8 passed @ 1a2b3c4d5e6f
T3  CI          GitHub checks    passed   5/5 passed @ 1a2b3c4d5e6f
```

`openshard last --more` shows the current state and what it replaced as four
separate facts (`last --json`: `verification_view`), for an externally
captured session and for any Receipt with later evidence:

```
  VERIFICATION
  Work          Completed
  Verification  VERIFIED (5/5 passed)
  Evidence      Independent CI, commit 1a2b3c4d5e6f
  Capture       Partial (session end was not observed)
  Tool activity 188 call(s), 4 tool failure(s) (not verification)
  Original      Failed (agent reported: 0 passed, 1 failed)
  Evidence history (oldest first; nothing here was rewritten)
    ...
```

* **Work** is the session state only: `Completed`, `Turn completed (session
  still open)`, `In progress`, `Session ended (no turn observed)`, or
  `Session ended without final event` when the stale sweep closed a session
  whose end event never arrived.
* **Verification** is the outcome with counts that name each group (`19
  passed, 4 failed, 27 unknown`, not `19/50 passed`) and the failed check
  names. Counts are check commands, not individual test cases: command
  output is never stored. Upper case (`PASSED`, `VERIFIED`, `FAILED`) is
  reserved for an outcome Openshard or CI observed; an agent's own account
  reads `Passed` / `Failed` with `Evidence  Agent reported (not verified by
  Openshard)` and still scores as unverified everywhere.
* **Evidence** is who vouches: `Independent CI`, `Openshard verified`, or
  `Agent reported`, with the commit when it is bound to one.
* **Capture** is how much of the session Openshard has: `Partial` for a run
  it only observed through an agent's hooks or one with known gaps,
  `Complete` only for a run it executed itself with nothing known missing.
  It is independent of verification: a partial capture does not grey out an
  outcome Openshard observed itself, and a complete capture does not
  upgrade an agent's claim.

Platform sync sends the Receipt with its own `verification` block, once,
and sends later evidence separately: each attestation plus this same
interpretation, to the Platform's verification evidence route
([platform-sync.md](platform-sync.md)). The hosted Receipt therefore shows
the same current state and the same original as `openshard last`.

### `openshard verify --ci`: independent CI for the exact commit

```
openshard verify --ci [--receipt ID] [--dry-run] [--json] [--strict]
  -> the commit: the one the newest bound `openshard verify` re-run tested,
     else HEAD when the tree is a clean commit that descends from the
     session's start commit (and is not that commit while the session
     changed files)
  -> gh api repos/{owner}/{repo}/commits/<sha>/check-runs   (read-only)
  -> only runs whose head_sha is exactly that commit are counted; a re-run
     check counts by its newest run
  -> passed / failed / cancelled appended as a `ci_verification` attestation
```

| Situation | Result |
|---|---|
| Dirty working tree, no earlier bound re-run | refused (`dirty_tree`); CI is not queried |
| HEAD is still the session's start commit but the session changed files | refused (`session_changes_not_committed`) |
| HEAD does not descend from the session's start commit | refused (`commit_not_descended_from_session`) |
| HEAD moved after a bound re-run | CI is looked up for the re-run's commit only; re-run `openshard verify` to bind the new one |
| Pull request head is past the commit | verdict attached for the commit, `ci.pr_head_matches: false`, and said so |
| CI pending | nothing recorded (`ci_pending`); a failed run is conclusive even while others are still running |
| CI failed | recorded; current state `FAILED`, `Independent CI`, failed run names listed |
| CI cancelled or stale | recorded as `unknown` + `ci_cancelled`; changes nothing |
| No runs, all skipped, only other commits' runs, `gh` missing or without access | nothing recorded (`ci_unavailable`) |

The merge gate's own run is never counted. Runs named under `ci:
ignore_checks:` in the default branch's Openshard config are left out too, and
named in the output; the list in the change being checked is never used.

Only run names and conclusions are stored: no logs, no URLs, no token. The
hook Receipt itself records HEAD at session *start*, never an end commit,
which is why the artifact commit must come from a clean tree Openshard saw.
`--strict` exits 1 on a CI failure and 2 when nothing conclusive could be
attached, or when CI passed but an Openshard re-run of that commit is held
back over its tests, because CI ran the same edited tests. `openshard ci check` reads the current state, so a re-run or CI
verdict counts there too (in both directions).

### Post-session verification of uncommitted work (on by default)

When a captured session changed files but made no commit, Openshard re-runs
the checks that change calls for, by itself, and records the outcome beside
the Receipt. It starts a detached `openshard verify --receipt <id> --snapshot --auto --json`
at session end (or, for per-turn Receipts, once the Task settles):

* git writes a snapshot of the checkout as it is: HEAD plus every tracked
  change and every untracked file it does not ignore. A throwaway index is
  used, so your staging area, branch and files are untouched and no ref is
  created.
* the checks are chosen as for a commit (your `verification_commands`, else
  the checks the changed files call for) and only `safe` ones run, in an
  isolated `git worktree` of the snapshot that is removed afterwards. Nothing
  is approved.
* the result is an Openshard re-run (`directly_observed`, `openshard_executed`)
  that is **not bound to a commit** (`artifact_not_bound`): nobody merges a
  snapshot, so it never counts as commit verification for the merge gate.
  Committed work is verified on its commit as before.
* a session that changed no files starts nothing, and the same snapshot is
  never run twice for the same Receipt.

```yaml
# .openshard/config.yml
post_session_verify: off    # no automatic re-run at all (commit verification included)
post_session_verify: safe   # the older behaviour: run in the checkout itself
```

`OPENSHARD_NO_AUTO_VERIFY=1` turns it off for a process. The hook does not
wait for it and nothing is recorded if it cannot start.

### Session finalisation

| How the session ended | What is recorded |
|---|---|
| End event received | `capture.session_end_observed: true`, a `run.completed` Event, `Work  Completed` |
| Terminal closed, crash, hook missing, agent has no end hook | the last snapshot stays; after one idle hour the stale sweep marks `session_end_not_observed` (capture `Partial`, `Work  Session ended without final event`). No end event is fabricated. |

The sweep runs when the next session starts in the repository, before a
Platform sync, and at the start of `openshard verify`, so a crashed session
can be closed and independently verified in one step.

## Codex integration

* **Config**: project-local `<repo>/.codex/hooks.json` (the same
  matcher-group layout Claude Code uses, so `merge_openshard_hooks` /
  `remove_openshard_hooks` are reused with Codex specs). Created files are
  added to `.git/info/exclude`; a pre-existing file is merged into and left
  to the user's git.
* **Hooks** (all `type: command`, `openshard hooks codex`): `SessionStart`
  (15s; starts the service), `UserPromptSubmit` (5s), `PostToolUse` (5s,
  **async** so Codex's tool loop never waits), `Stop` (5s), `SessionEnd`
  and `Interrupt` (3s, `--no-spawn`: Codex caps these timeouts, so the
  hook never tries to start a service it could not wait for).
* **Blocking path**: `openshard hooks codex` is dispatched on the fast
  console-script path (no Click import), reads stdin, POSTs the raw
  document to `/hooks/codex`, exits. If no service answers it starts one
  (spawn-coordinated, once) or, with `--no-spawn` / when disabled, folds
  in-process as a fallback. The fold-side translator never imports in the
  hook process while a service is reachable.
* **Trust**: Codex runs project hooks only once it trusts the project
  (`[projects.'<path>'] trust_level = "trusted"` in `$CODEX_HOME/config.toml`)
  **and** the person has approved the hooks under `/hooks`
  (`[hooks.state.*]` entries). Until then Codex skips them without a warning,
  in `codex exec` too, and there is no Receipt (seen with 0.162.1 and
  0.180.0). `setup` and `capture install codex` say so unless both are on
  record, and `openshard doctor` gives it as the reason capture is not
  verified (`--json`: `codex.hooks_trust`, `codex.hooks_review`). Openshard
  never approves a hook for the person, and does not recompute Codex's hash.
* **Every repository**: `openshard capture install codex --global` writes the same
  hooks, with `--scope user`, into `$CODEX_HOME/hooks.json`. They stand aside only
  where Codex has the repository's own hooks trusted and approved. A session started
  outside every repository is followed into the ones it works in (`codex_follow`); one
  started in a repository is recorded there, even where a command edits another.
* **Commands**: `openshard setup` (when `codex` is on PATH),
  `openshard capture install codex`, `openshard capture uninstall codex`.

## OpenCode integration

* **Config**: `<repo>/.opencode/plugins/openshard.js`, OpenCode's supported
  project-local plugin location (loaded automatically; `opencode.json` is
  never touched). The file starts with a marker comment; install only ever
  overwrites a marked file, uninstall only removes one, and a user's own
  file at that path is reported as `skipped_existing`. The plugin is plain
  ESM JavaScript on purpose: OpenCode's CLI runs on Bun, which strips
  TypeScript types, but OpenCode Desktop runs its server under Electron's
  bundled Node, which cannot, so a `.ts` plugin is refused there and never
  loads. Install and uninstall also remove a pre-0.4.5 Openshard-owned
  `openshard.ts` (identified by the marker) so OpenCode never loads both; a
  user's own `openshard.ts` is left alone.
* **Plugin** (`opencode_plugin_install.PLUGIN_SOURCE`, no imports, no
  Openshard logic): observes `session.created` / `session.idle` /
  `session.status` / `session.error` (aborts only) / `permission.asked` /
  `permission.updated` / `permission.replied` /
  `session.deleted` / `file.edited` / `message.updated` and the
  `chat.message` / `tool.execute.after` hooks; sends one bounded JSON
  document per observation with `fetch` (1.5s timeout) to
  `/hooks/opencode`. Child (sub-agent) sessions are filtered by
  `parentID`. If the service is unreachable the document joins a bounded
  in-memory buffer (200) and the plugin asks `openshard capture start`
  (fire-and-forget) -- at most once per 60 s, so a service that dies
  mid-session is restarted on the next failed delivery after the cooldown
  and a missing Openshard never causes a spawn storm. The buffer is
  replayed in order by a short timer after each start attempt and by the
  next delivery attempt; with Openshard uninstalled the plugin fails
  silently.
* **Commands**: `openshard setup` (when `opencode` is on PATH),
  `openshard capture install opencode`, `openshard capture uninstall
  opencode`.

## Google Antigravity integration

Sources: Google's hooks reference, one page for Antigravity 2.0, the CLI and
the IDE (`antigravity.google/docs/hooks`; `/docs/ide/hooks` now redirects
to `?tab=ide`), re-audited for Verification v2. Field shapes are cross-checked against
open-source integrations that parse live payloads, because the reference is
terse per event; see the field audit in `adapters/antigravity_hooks.py`.

* **What Antigravity exposes to hooks, and nothing more is claimed.** Five
  command-hook events (`PreToolUse`, `PostToolUse`, `PreInvocation`,
  `PostInvocation`, `Stop`); camelCase stdin with `conversationId`,
  `workspacePaths`, `modelName`, `transcriptPath`, `artifactDirectoryPath`;
  `toolCall.{name,args}`, `stepIdx` and an `error` string (empty on
  success) on `PostToolUse`; `terminationReason`, `fullyIdle` and `error` on
  `Stop`. The event name is not reliably in the payload, so each installed
  command carries `--event <Name>`.
* **Not exposed** (so never recorded, never inferred): the user's prompt to
  hooks (the task stays "Google Antigravity session (task not captured)";
  steering reads the prompts' facts, never their text, from `transcriptPath`), token
  counts, cost, the model provider, a session end, a numeric exit code, and
  who approved a tool (Antigravity's own permission prompts are not
  visible to hooks). Openshard does not read the transcript or artifact
  directory to fill any of these in.
* **Config**: `<repo>/.agents/hooks.json`, a map of hook *names* to event
  configurations; Openshard owns the `openshard` name only and refuses to
  touch an `openshard` entry holding someone else's command. A file it
  creates is added to `.git/info/exclude`; `.agents/hooks.json` (not the
  rest of `.agents/`, which holds shared rules) is never counted as a
  task's changed file. No `timeout` is written (the documented default is
  30 s).
* **Workspace hooks need an Antigravity project.** Antigravity loads a
  workspace `.agents/hooks.json` only when the folder belongs to an
  Antigravity project. Confirmed against Antigravity 1.2.9: plain `agy` run
  in a folder that is not registered as a project can load zero workspace
  hooks, so nothing is captured even though the file is installed. Register
  the repository as an Antigravity project before relying on capture. IDE
  behaviour has not been verified separately.
* **Events** (all `openshard hooks antigravity --event <Name>`):

  | Antigravity event | Openshard event | Recorded |
  |---|---|---|
  | `PreInvocation` (before every model call) | `ModelInvocation` | the first one creates the Shard; each is counted (`capture.invocation_count`); the model is observed, and a `session.activity` "model invoked: <model>" Event is staged whenever it differs from the previous call's |
  | `PostToolUse`, empty `error` | `PostToolUse` | `run_command` -> command (`CommandLine`, scrubbed, `command_kind` test/lint/other, status unknown: an empty `error` is not a command pass, because the command may still be running in the background); `write_to_file` / `replace_file_content` / `multi_replace_file_content` / `client_*_file` -> file write, `passed` and hook-reported (Antigravity's success signal); `view_file` / `view_file_outline` / `view_code_item` / `list_dir` / `client_view_file` -> **read** (repo-relative path, `metadata.access = read`, never a change); anything else (search, browser, MCP) by name only |
  | `PostToolUse`, non-empty `error` | `PostToolUseFailure` | the same tool record, `failed`; a check command -> `verification.status = failed`, `agent_reported` (the `error` text is never parsed or stored) |
  | `PostToolUse` with no `toolCall.name` | *(ignored)* | not a tool step (pre-1.1.9 CLI builds fired it for user input / model responses) |
  | `Stop`, `terminationReason` `USER_CANCELED` / `USER_CANCELLED` | `Interrupt` | user stop (activity, never a completed turn); fold |
  | `Stop`, otherwise no error and not `fullyIdle: false` | `Stop` | completed turn; fold |
  | `Stop`, otherwise error or `fullyIdle: false` | `SessionIdle` | snapshot, never a completed turn |

  Not subscribed: `PreToolUse` (a permission gate; any reply but a decision
  denies the tool, and recording never needs to gate) and `PostInvocation`
  (repeats the model and would double the per-call cost).
* **Replies**: `{"decision": "stop"}` for `Stop` (an empty object is
  reported to be rejected there), `{}` otherwise, written whatever capture did. A
  refused or unreachable service never blocks or changes the agent.
* **Session boundaries**: one `conversationId` = one Shard. With no start
  hook, the service anchors the change-attribution baseline when it
  *receives* a session's first `PreInvocation` (one `git status`, once per
  session); with no end hook, the idle sweep (run on each session's first
  invocation, and by every sync run) closes a session after an hour idle and
  its completeness says `session_end_not_observed`. Sync sends the session
  only after that sweep has closed it.
* **Performance**: every event is a process start of `openshard hooks
  antigravity` on the fast console-script path plus a loopback POST whose
  server-side work is validate + reduce + fsync; the fold, git diff and
  `runs.jsonl` write happen on the service's background worker.
  `PreInvocation` runs once per model call, so its cost is the process
  start (tens to a few hundred ms depending on the machine) next to a model
  call that takes seconds; `tests/test_antigravity_capture.py` guards the
  server-side budget like the other agents. Measured on the Linux
  container this was built in (Python 3.11, warm service): real
  `openshard hooks antigravity` subprocess median 42 ms / p95 54 ms per
  event; server-side blocking p50 0.8 ms / p95 1.1 ms; loopback POST alone
  median 2.3 ms. A regression signal, not a universal claim.
* **Known Antigravity limitations**: hook delivery differs by build (some
  CLI builds are reported not to fire `PostToolUse`, and some IDE builds
  not to fire workspace hooks at all). Git-observed changes are still
  recorded whenever `PreInvocation`/`Stop` arrive; if no hook fires, nothing
  is recorded and `openshard doctor` can only show that the hooks are
  configured, not that Antigravity runs them.
* **Commands**: `openshard setup` (when `agy` or `antigravity` is on PATH),
  `openshard capture install antigravity`, `openshard capture uninstall
  antigravity`. Open the repository as the Antigravity workspace (or run
  `agy` in it once it belongs to an Antigravity project; see above);
  restart Antigravity if it was already running.

## Hermes Agent integration

Sources: the Hermes Agent hooks documentation
(`hermes-agent.nousresearch.com/docs/user-guide/features/hooks`, the plugin-hook
catalog and the *Shell Hooks* section), cross-checked against the runtime that
builds the payloads (`agent/shell_hooks.py`, `model_tools.py`,
`tools/file_tools.py`, `tools/approval_context.py`); the full field audit is in
`adapters/hermes_hooks.py`. This integration is **observation only**: Hermes'
`pre_tool_call` hook can block, rewrite or escalate a tool call, and Openshard
never subscribes it and never returns a directive (every reply is `{}`).

* **Mechanism.** Hermes *shell hooks*: a `hooks:` block in
  `<hermes home>/config.yaml` runs a command per lifecycle event, with one JSON
  document on stdin (`hook_event_name`, `tool_name`, `tool_input`, `session_id`,
  `cwd`, `profile`, and every event-specific field under `extra`). Hermes runs a
  shell hook only after the `(event, command)` pair is in
  `<hermes home>/shell-hooks-allowlist.json`. The hook process is
  `openshard hooks hermes` (fast console-script path), which presents the
  capture token and POSTs the raw document to `/hooks/hermes`; a refused or
  unreachable service never blocks or changes Hermes. `HERMES_HOME` is honoured
  (default `~/.hermes`, `%LOCALAPPDATA%\hermes` on Windows); a Hermes profile has
  its own home, so install once per profile with `HERMES_HOME` set.
* **Scope is user-global; capture is per repository.** Hermes has no
  project-level hook file, so the hooks fire in every directory Hermes runs
  in. Hermes is captured only in a **git repository that already has an
  `.openshard/` directory** (never in an arbitrary folder, never in the home
  directory). `openshard capture install hermes` creates that marker in the
  repository you run it in; run it in each repository you want captured.
  `openshard setup` detects Hermes but does **not** edit Hermes' global config on
  its own: it reports `detected; run openshard capture install hermes`.
* **Config edit.** Openshard adds one entry per event under `hooks:` (`command:
  "openshard hooks hermes"`, `timeout: 15`, no `matcher`, no `fail_closed`), and
  records Hermes' documented first-use consent in the allowlist file (the same
  entry Hermes writes when a person approves its prompt). When `config.yaml` has
  no `hooks:` key the block is appended between marker comments, so every
  existing byte and comment survives; when `hooks:` already exists it is merged
  and the file re-serialised (comments are not preserved) after a one-time
  `config.yaml.openshard-backup`. Other hooks, `hooks.outbound` and
  `hooks_auto_accept` are never touched; an unparsable file is never written.
  `openshard capture uninstall hermes` removes only Openshard's entries from both
  files.
* **Events** (Hermes name -> Openshard event -> recorded):

  | Hermes hook | Openshard event | Recorded |
  |---|---|---|
  | `on_session_start` | `SessionStart` | session identity, `model` (new sessions only) |
  | `pre_llm_call` | `UserPromptSubmit` | the turn's `user_message` (scrubbed excerpt becomes the task; text parts only for a multimodal message), `model`. Replies `{}`: no context is injected. The full `conversation_history` is never read (steering reads only `steer` / `_queued_prompt` user rows of `state.db`, read-only) |
  | `post_tool_call`, `status: ok` | `PostToolUse` | tool name and arguments as below, `duration_ms`, `tool_call_id`, `turn_id`, `tool_status`; a file tool becomes `passed` and hook-reported (Hermes' success signal); a `terminal` command carries its own `exit_code` from `result` (the only part of the result that is read): a foreground check that exited 0 is `agent_reported` passed, a non-zero one `agent_reported` failed |
  | `post_tool_call`, `status: error`, `blocked` or `cancelled` | `PostToolUseFailure` | the same record, `failed` (`blocked` = a policy hook stopped it; it never ran). A check command with any of these never completed, so it has no result and stays `unknown` (`error` is Hermes' own derivation from a result whose `error` is set -- a timeout, a spawn failure -- never a command that ran and exited, which reports `ok` with its exit code) |
  | `post_api_request` | usage observation | per-request `usage` (`input_tokens`, `output_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens`) keyed by request id, plus the `model` and `provider` Hermes called |
  | `on_session_end` (fires **every turn**) | `Stop` (`completed`), `Interrupt` (`interrupted`), else `SessionIdle` | a completed / interrupted turn, or a neutral boundary that is never a completed turn |
  | `on_session_finalize` | `SessionEnd` | the real teardown, with Hermes' `reason` |
  | `subagent_start` / `subagent_stop` | `SubagentStart` / `SubagentStop` | child role, child session id, subagent ids, `child_status`, `duration_ms`, the *number* of child tool calls; counted in `capture.subagents` |
  | `pre_approval_request` / `post_approval_response` | `ApprovalRequest` / `ApprovalDecision` | `surface`, `pattern_key`, `tool_call_id`, `turn_id`, the scrubbed command, `choice` and `decided_by`; counted in `capture.approvals` |

  Tool arguments read: `terminal` -> `command` (scrubbed, `command_kind`
  test/lint/other); `write_file` / `patch` -> `path`, or for a V4A patch only the
  `*** Add|Update|Delete|Move File:` header paths; `read_file` -> `path` (a read,
  never a change). Everything else (`search_files`, `execute_code`,
  `delegate_task`, web, browser, skill and MCP tools) is by name only. File
  contents, replacement strings, patch hunks, the tool `result` /
  `error_message`, the delegated goal, the child's summary and the transcript are
  never read.

  Not subscribed: `pre_tool_call` (control), `post_llm_call` (needs the whole
  transcript and repeats `on_session_end`), the stream and auxiliary-call hooks,
  and the gateway, kanban and skill hooks.
* **Evidence classification.**
  * *Directly observed*: the session/turn lifecycle (start, prompt, completed /
    interrupted turn, session end), Openshard receiving each hook.
  * *Agent reported*: every tool call and its outcome (`status`), model and
    provider, token counts, approvals and their decisions, subagent activity,
    durations, correlation ids, and the *fact that a check command ran*.
  * *Git observed / verified*: the changed files (`git diff` plus a baseline taken
    when the session was first seen, exactly as for the other agents); a
    hook-reported file path is used only as the no-git fallback, and only for a
    tool Hermes reported `ok`.
  * *Independently verified*: never. Openshard does not read the outcome
    of Hermes' checks beyond `status`: an observed check stays `unknown` with
    `outcome_not_observed` (`ok` is "completed normally", not documented as
    exit 0), and a check Hermes reported as failed is `agent_reported` failed.
    `verification_passed` stays `None`. `openshard verify` can re-run it.
  * *Unknown stays unknown*: absent `status`, `usage`, provider, session id or
    `child_status` records nothing; an approval whose payload has no session id is
    dropped rather than attributed; a `timeout` / `cancelled` / `notify_failed`
    approval is recorded as "not decided", never as a grant or a denial.
* **Provider / model.** `capture.provider` and the `provider/model` slug come from
  Hermes' request hooks only; a hook that names the model without a provider
  never downgrades an already-observed `provider/model`. Hermes is never
  collapsed into its model provider (`agent_vendor` is Nous Research).
* **Tokens and cost.** Token counts are Hermes' own per-request figures, summed
  over distinct request ids (a re-reported request replaces, never
  double-counts) and stamped `agent_reported`; how a provider splits cached
  tokens between `input_tokens` and the cache fields is as Hermes reports it.
  Hermes reports **no cost**, so cost stays Not recorded.
* **Session boundaries.** One Hermes `session_id` = one Shard; `on_session_end`
  is per turn, so a multi-turn conversation accumulates turns in one Shard and
  `on_session_finalize` closes it. A subagent runs as a Hermes session of its
  own: if it emits hooks it becomes its own Shard, linked from the parent's
  `subagent started` Event by `child_session_id`. An interrupted CLI that never
  reaches `on_session_finalize` is closed by the shared idle sweep
  (`session_end_not_observed`).
* **Performance.** Every subscribed event is a process start of `openshard hooks
  hermes`; `post_tool_call` and `post_api_request` fire per tool call / request,
  and `pre_llm_call` carries the conversation history in its stdin (read and
  forwarded, never stored). Server-side work is validate + reduce + fsync; the
  fold runs on the background worker. `tests/test_hermes_capture.py` guards the
  blocking budget like the other agents.
* **Known limitations.** Hermes registers shell hooks when a session starts, so a
  session already running keeps its old hooks; `HERMES_SAFE_MODE=1` and an
  un-allowlisted hook make Hermes skip them (`openshard doctor` reports both,
  and a repository that has not opted in); the task is the first user message of
  the session, which for a gateway platform is whatever Hermes passes as
  `user_message`; the approval hooks carry a session id only when Hermes has
  bound its correlation context.
* **Commands**: `openshard capture install hermes` (works outside a repository;
  inside one it also opts that repository in), `openshard capture uninstall
  hermes`, `openshard doctor` (config, allowlist, safe mode, opt-in), and
  `openshard setup` (detects Hermes, does not edit its config). Start a new
  Hermes session afterwards.

## Grok Build integration

Sources: xAI's hooks reference (`docs.x.ai/build/features/hooks`), Grok's own
bundled guide (`~/.grok/docs/user-guide/10-hooks.md`), and -- what the field
audit in `adapters/grok_build_hooks.py` rests on -- **real payloads from Grok
Build 1.0.41 on Windows** (a headless task that edited a file, added a test
and ran pytest; a permission denial; a `--max-turns` interruption; a non-zero
exit and a missing file; a subagent). Grok Build's hooks are
Claude-Code-*shaped* but it is **not** Claude Code: the config lives in
`.grok/hooks/*.json`, the event set differs, and Grok also *loads*
`~/.claude/settings.json` and `<repo>/.claude/settings.json` for compatibility.
Openshard reads only Grok's own camelCase vocabulary, and the agent is fixed by
the receiver path, so a Grok Build session is always a `grok_build_hooks`
Shard.

* **The payload carries both vocabularies at once** (observed): Grok's
  `hookEventName` (a *snake_case value*, e.g. `post_tool_use`), `sessionId`,
  `cwd`, `workspaceRoot`, `toolName`, `toolInput`, `toolResult`, `promptId`,
  `timestamp`, `permissionMode`, `transcriptPath` -- **and** Claude-compatible
  aliases in the same document (`hook_event_name` with a PascalCase value,
  `session_id`, `tool_name`, `tool_input`, `tool_response`, ...). Hook
  processes also get `GROK_HOOK_EVENT`, `GROK_HOOK_NAME`, `GROK_SESSION_ID`,
  `GROK_WORKSPACE_ROOT` and a `CLAUDE_PROJECT_DIR` alias. Session ids are
  UUIDv7. `PostToolUse` matchers alias Claude names (`Bash` matches
  `run_terminal_command`) but a payload's `toolName` is always Grok's own:
  `run_terminal_command`, `search_replace` (Grok's single edit tool),
  `read_file`, `list_dir`, `search_tool`, `spawn_subagent`, MCP tools as
  `server__tool`.
* **Read**: the event (installed `--event`, else `hook_event_name`, else
  `hookEventName`), `sessionId`, `cwd`, `prompt` (the task -- **confirmed**
  delivered on `UserPromptSubmit`), `source` (`SessionStart`: `new`), `reason`
  (`SessionEnd`: `shutdown`; `Stop`: `end_turn`), `toolName`, and from
  `toolInput` only `command`, `file_path` (edit), `target_file` (read) or
  `target_directory` (`list_dir`); on `run_terminal_command` only the integer
  `toolResult.exit_code` (Verification v2; `agent_reported`). **Never read**:
  the rest of `toolResult` (the command output), `old_string` /
  `new_string`, `lastAssistantMessage`, Grok's session files under `~/.grok`
  other than `updates.jsonl` (steering) and `usage.json` (model/tokens), both located via `transcriptPath`.
  `StopCancelled`'s `reason` / `cancelledBy` tell a person's interrupt or
  declined prompt from a runtime cancel (steering). **Not in any payload**:
  the model, provider, token counts and cost; `PermissionDenied` alone does
  not say who or what denied.
* **Claude compatibility -- a Grok session must never become a Claude Code
  Receipt.** Because every document is also a valid Claude payload, a user who
  has Openshard's Claude Code hooks anywhere Grok looks (e.g. a user-level
  `~/.claude/settings.json`, which Grok loads without a trust prompt) would get
  a **duplicate Claude-labelled Shard** for the same Grok session. This was
  observed on the first real run (a `claude_code_hooks` Shard next to the
  `grok_build_hooks` one, same session id). The Claude receiver now refuses any
  document carrying Grok's own keys (`hookEventName`, `sessionId`,
  `workspaceRoot`; Claude Code never sends them) -- it counts as `ignored` --
  and the native Grok hooks are the one recorder. An Openshard build without
  this check that is still installed as the Claude hook will keep producing the
  duplicate: upgrade it too.
* **Transport**: `command` handlers. Grok's `http` handler is documented only
  as "POST the event to a url" with no header or authentication contract,
  and the capture service requires a bearer token on every request, so
  nothing tokenised is ever written into `.grok/`. `openshard hooks
  grok-build` (fast console-script path, ~170 ms per event measured) posts the
  raw document over authenticated loopback to `POST /hooks/grok-build`,
  exactly like the other command-hook agents, and always prints `{}` and exits
  0 (never Grok's deny code 2). A capture service that is older than the hook
  (no `/hooks/grok-build` route) is not an error: the hook falls back to the
  in-process fold, and `openshard capture stop` + the next hook restarts it
  on the current build.
* **Config**: `<repo>/.grok/hooks/openshard.json` -- a file Openshard owns
  outright (Grok merges every `*.json` in the directory, so no other file is
  ever touched; entries in our file that are not ours survive). It must be
  valid JSON *without a BOM* (Grok silently skips a BOM file). A file it
  creates is added to `.git/info/exclude` and is never counted as a task's
  changed file (the rest of `.grok/`, which holds shared skills and rules,
  is). `timeout` is written explicitly (15 s `SessionStart`, 5 s others).
* **Trust**: Grok Build does not run project hooks until the folder is
  trusted; until then they are silently skipped (`grok inspect` shows
  `projectTrusted: false` and lists only the user-level hooks). Grant it with
  `/hooks-trust` inside Grok, or launch with `--trust` (works in 1.0.41 though
  it is missing from `grok --help`; it records `[folders.'<path>'] trusted =
  true` in `~/.grok/trusted_folders.toml`, a file Openshard does not parse).
  `capture install` prints the step, and `openshard doctor` reports "Capture
  verified" only after a real Grok Build Shard exists in the repository --
  until then it says "configured but unverified" and names the trust step. A
  hook file is structural evidence only.
* **Events** (all `openshard hooks grok-build --event <Name>`):

  | Grok Build event | Openshard event | Recorded |
  |---|---|---|
  | `SessionStart` | `SessionStart` | anchors the change-attribution baseline; opens the session |
  | `UserPromptSubmit` | `UserPromptSubmit` | first one creates the Shard; the scrubbed, bounded task excerpt from `prompt` |
  | `PostToolUse` | `PostToolUse` | `run_terminal_command` -> command (scrubbed, `command_kind` test/lint/other; outcome from the one integer `toolResult.exit_code`, `agent_reported`: 0 `passed`, else `failed`; `unknown` when `toolResultTruncated`); `search_replace` -> file target, status **unknown**, no hook-reported path; `read_file` / `list_dir` -> **read** (repo-relative, never a change); anything else (search, subagent, MCP) by name only. **Fires for every tool that ran** -- a shell command that exited non-zero and a `read_file` of a missing file both arrive here (observed) -- so it is never a success signal, and git supplies the file evidence |
  | `PostToolUseFailure` | `PostToolUseFailure` | the same tool record, `failed` (a failed check -> `verification.status = failed`, `agent_reported`). Documented for a tool that failed to dispatch or an MCP error; **not provoked** in the real run |
  | `PermissionDenied` | `PermissionDenied` | an `approval.denied` Event, `agent_reported`, `failed`, naming the **tool only** (`capture.permission_denied_count`); never work, never opens a Shard, never an approval receipt |
  | `Stop`, `reason: end_turn` | `Stop` | completed turn; fold |
  | `Stop`, any other `reason` | *(ignored)* | Grok fires a **second** `Stop` (`reason: shutdown`) *after* `SessionEnd`; counting it doubled the turn count in the first real run |
  | `StopCancelled`, `reason: user_interrupt` and `cancelledBy: user` | `Interrupt` | user stop (activity, never a completed turn); fold |
  | `StopFailure`, other `StopCancelled` | `SessionIdle` | snapshot, never a completed turn (`StopCancelled` fires *instead of* `Stop` for `max_turns`, a user interrupt or a declined permission) |
  | `SessionEnd` | `SessionEnd` | finalises the Shard (`session_end_observed`, reason `shutdown`) |
  | any event carrying `subagentType` | *(ignored)* | a subagent is a session of its own (own `sessionId`, own `UserPromptSubmit` / `SessionEnd`); it must not become a phantom Shard. The parent's `spawn_subagent` call is an ordinary tool record and files a subagent changed are still found by git |

  Not subscribed, on purpose: `PreToolUse` (Grok's only blocking event;
  Openshard records, it does not gate, and it adds no fact `PostToolUse` /
  `PermissionDenied` lack -- **no policy enforcement is implemented**),
  `SubagentStart` / `SubagentStop`, `Notification`, `PreCompact`,
  `PostCompact`, `TaskCreated`, `TaskCompleted`, `InstructionsLoaded`,
  `CwdChanged`.
* **Known limitations**: (1) Project hooks fire only for a trusted folder.
  (2) End-of-session hooks are best-effort: Grok gives queued turn-end hooks
  about half a second and `SessionEnd` about 1.5 s at teardown, and a session
  whose `grok` process is killed leaves no `SessionEnd` -- the idle sweep then
  closes it (`session_end_not_observed`). (3) A `pytest` run's outcome is
  Grok's own `toolResult.exit_code` (Verification v2) -- `agent_reported`,
  never Openshard-observed; a truncated result leaves it "attempted, outcome
  not observed". (4) Subagent activity is not attributed to the
  parent (its own events are dropped); only its `spawn_subagent` call and the
  files git sees are.
* **Commands**: `openshard setup` (when `grok` is on PATH),
  `openshard capture install grok-build`, `openshard capture uninstall
  grok-build`. Trust the folder, then restart Grok Build if it was running.

* **One session, one Receipt**: with `cursor_hook_entries` switched on, the
  terminal also runs `.cursor/hooks.json`. Those copies are ignored when
  Openshard's own `.grok/hooks/openshard.json` is installed in the workspace.
* **Tokens**: Grok writes each turn's counts to
  `~/.grok/sessions/<folder>/<session>/usage.json` after `Stop` and before
  `SessionEnd`, so they are read when the Receipt is written. Only turns that
  ended after the Receipt's work started are counted.

## Goose, Deep Agents Code, Pi, Devin, Factory Droid and Muse Code

| Agent | Set up with | File in the repository | You also need to |
|---|---|---|---|
| Goose | `openshard capture install goose` | `.agents/plugins/openshard/` | nothing; on Windows Goose runs hooks through `sh` (Git for Windows has it) |
| Deep Agents Code | `openshard capture install deep-agents` | `.deepagents/hooks.json` | trust the folder, or pass `--trust-project-hooks` with `dcode -n` |
| Pi | `openshard capture install pi` | `.pi/extensions/openshard.js` | trust the folder, or pass `--approve` with `pi -p` |
| Devin | `openshard capture install devin` | `.devin/hooks.v1.json` | see below |
| Factory Droid | `openshard capture install droid` | `.factory/settings.local.json` | trust the folder if Droid asks |
| Muse Code | `openshard capture install muse-code` | `.muse/hooks.json` | trust the folder, or pass `--trust-workspace` with `muse exec`; see below |

`openshard setup` sets up Goose, Deep Agents Code, Pi, Factory Droid and Muse Code when it
finds `goose`, `dcode` / `deepagents-code`, `pi`, `droid` or `muse` on PATH. Each file is kept out of git, other hooks in it are left alone, and
`openshard capture uninstall <agent>` removes only Openshard's part. None of
them can stop or approve anything the agent does.

What was tested: the real Goose 1.64.0, Deep Agents Code 0.1.88 and Pi 1.12.0,
on Linux, Windows and macOS, against a stand-in model. Each one wrote a file,
ran a passing and a failing test, was killed part way through a session, and
then ran another session. Goose and Deep Agents Code also used a sub-agent; Pi
has none built in. A Goose sub-agent gets a Receipt of its own, and the Receipt
of the session that started it names that session. Not tested: a
real paid model and their desktop apps. The tests are in `evals/real_agents/`.

On Windows, Deep Agents Code 0.1.88 stops at start-up with "Unable to configure
formatter" because it needs `colorama` and doesn't install it. Install it with
`uv tool install deepagents-code --with colorama`.

**Factory Droid** 1.42.0 was run for real on Linux, Windows and macOS with a stand-in
model, through `droid exec`: files, a passing and a failing test, a killed session, and tokens.
Not tested: its full-screen terminal, its sub-agents, a resumed session and Factory's
own models. Droid runs no hook when a tool fails, so Openshard's
next hook reads the failure from the session's transcript. If Droid is killed
first, that failure is not recorded. Droid's token counts are running totals for
the session, so a session that began before the Receipt shows none.

**Muse Code** 1.5.5 was run for real on Linux with a stand-in model, through
`muse exec`: files, a passing and a failing test, a sub-agent, a killed session, and
tokens. Not tested: its full-screen terminal, a resumed session, Meta's own models,
other model providers, Windows and macOS. Its token counts include the small helper
agent Muse Code runs by itself after a turn. While a sandboxed command runs, Muse Code
puts empty read-only files such as `.envrc` in the repository; Openshard leaves those
out. This is Meta's coding agent. The Muse assistant app is a different product and
has no hooks to record it with.

**Devin CLI (opt-in).** `openshard setup` skips Devin. In the target git
checkout, run `openshard capture install devin`. Keep `openshard` on PATH
(activate the same virtual environment), then start a **new** `devin` session
from that directory. Use [`/hooks`](https://docs.devin.ai/cli/extensibility/hooks/overview)
to confirm the Openshard commands are loaded. Ask Devin to edit a file and run
one passing and one failing pytest case as separate commands. After the turn,
run `openshard capture status` and `openshard last --more` in the same checkout.
Check `.openshard/runs.jsonl` for `capture.source` = `devin_hooks`, the session
ID, file paths, `exec` events and `verification.checks`. Installation alone
does not prove recording. Claude hook copies with `DEVIN_PROJECT_DIR` are ignored.

**Live cloud probe (Linux, Python 3.12, Openshard 0.6.4 from source).** In a new
git repo inside an already running Devin cloud session, installation wrote five
hooks. Devin added `slug.py` and `test_slug.py`, then ran `pytest -q
test_slug.py::test_spaces` (exit 0) and `pytest -q test_slug.py::test_punctuation`
(exit 1). Before any replay the service showed 0 queued, 0 folded and 0 errors.
`openshard last` found no history: no session, files, commands or results.
This does not establish whether CLI hooks reload mid-session.

**Devin cloud.** Configure `SessionStart`, `UserPromptSubmit`, `PostToolUse`
and `Stop` in a [Devin plugin's hooks](https://docs.devin.ai/product-guides/plugins#hooks).
Use `openshard hooks devin` for each event. Enable the plugin before starting a
fresh session and make `openshard` available on the hook process's PATH before
the first hook. `openshard setup` and `openshard doctor` show cloud guidance
when they detect Devin, including through an existing Devin Receipt or a
Devin environment variable.

A live plugin session delivered both tool and lifecycle events. The hook
ran from the common parent of the checkouts and the payloads omitted `cwd`.
Capture uses the tool's working directory or file paths to find a Git root.
When `Stop` has no path, it seals the repositories identified in that prompt.
A command or edit without repository evidence is
left out, counted, and makes the Receipt say it is incomplete. A command's reported exit
status comes from the Devin exec wrapper, so test summaries written to stdout
and the tool's success flag cannot determine check outcomes. A check stays
unknown when it has no attributable exit code. Run `openshard last --more` in
the target checkout after finishing the turn. A fresh plugin session confirmed checkout
routing and shell exits 1 and 0. A later prompt starts its own Receipt by
default. Capture strips the chat envelope before staging a prompt.

**Manual replay, not live evidence.** In separate repos we piped synthetic
documents to the installed commands: start, prompt, two writes, two `exec`
calls and `Stop`. The service folded all seven and recorded both files and
commands under one Devin session. Before the fix, `success: false` counted
as zero tool failures; afterwards it counted as one. Both checks stayed
`unknown`: the documented boolean describes the tool, not a process exit
code. Openshard does not parse Devin's output or error text for results.

### Fidelity compared with the other agents

| Fact | Claude Code | Google Antigravity | Hermes Agent | Grok Build |
|---|---|---|---|---|
| Session identity | `session_id` | `conversationId` | `session_id` | `sessionId` (UUIDv7) |
| Task | first prompt excerpt (documented `prompt`) | never (no prompt to hooks) | `user_message` on `pre_llm_call` | first prompt excerpt (`prompt`, observed) |
| Model | status line (`model.id`), `SessionStart`/`Stop`/tool `model`, `PostModelSwitch.to_model` | `modelName` on every hook | `model` on request hooks | session `usage.json` |
| Provider | hook env (`agent_env`) | not exposed | `provider` on request hooks | not exposed |
| Tokens / cost | tokens from `transcript_path` (`provider_reported`); cost from status line (`agent_reported`) or list-rate estimate | not exposed | tokens per request; no cost | tokens per turn from `usage.json`; no cost |
| Tool success signal | `PostToolUse` documented success-only -> `passed` edits | empty `error` string | `status: ok` -> `passed` edits | none (`PostToolUse` fires for every tool that ran, even a non-zero exit) -> file tools `unknown` |
| Tool failure | `PostToolUseFailure` | non-empty `error` | `status: error` / `blocked` | `PostToolUseFailure` (dispatch / MCP failures only) |
| Changed files | git plus hook-reported | git plus hook-reported | git plus hook-reported | git only (`git_observed`) |
| Permission / approval | `Notification` `permission_prompt` and `permission_mode` | none | `ApprovalRequest` / `ApprovalDecision` with the choice | `PermissionDenied` -> `approval.denied` (tool name only; no grant or request) |
| Subagents | `SubagentStart` / `SubagentStop` plus `subagents/*.meta.json` and transcripts | none | counted, linked by child session | own sessions ignored; parent's `spawn_subagent` call recorded |
| Verification (v2, all `agent_reported`) | foreground `PostToolUse` = passed; `Exit code N` = failed | failure from non-empty `error`; success unknown | failure from `status: error` | `toolResult.exit_code` |
| Turn completion | `Stop` | `Stop` (not when errored / not idle) | `on_session_end` `completed` | `Stop` with `reason: end_turn` (not `StopFailure` / `StopCancelled`) |
| Session end | `SessionEnd` | none (idle sweep) | `on_session_finalize` | `SessionEnd` (best-effort at teardown) |
| Transport / scope | HTTP hooks, per repository | command hook, per repository | command hook, user-global, per-repository opt-in | command hook, per repository (folder trust) |

## Setup / doctor / uninstall

* `openshard setup` starts the capture service, configures Claude Code
  (unchanged), then each other supported agent whose CLI is on PATH except
  Hermes and Devin (explicit install only).
  Readiness is judged across agents: `ready` when at least one detected
  agent is fully configured, `ready_partial` when a limitation was
  recorded (custom status line, user-owned plugin file, an agent CLI
  missing while another is configured), `not_ready` only when no supported
  agent is installed, the repository is unusable, or every install failed.
  `--json` adds `agents.<key>` and `configured_agents`;
  `--agent` adds read-only snapshots for each supported agent.
* `openshard doctor` prints one ✓/✗ section per agent (CLI, integration,
  shared capture service) and a final line naming the agents that are
  ready; `--json` adds one key per supported agent.
* `openshard mcp uninstall claude` is unchanged; `openshard capture
  uninstall codex|opencode` remove only Openshard's own hook entries /
  plugin file. History under `.openshard/` is never deleted.

## Performance

`python scripts/bench_agent_capture.py` (same safety rules as
`bench_claude_capture.py`: in-thread ephemeral service, temp
`OPENSHARD_HOME`, `OPENSHARD_CAPTURE_NO_SPAWN=1`, bounded iterations and
wall clock). The design envelope is the PR9.5 one: the caller's blocking
path is a loopback POST whose server-side work is validate + translate +
reduce + fsync; no git, no fold and no `runs.jsonl` rewrite happens before
the response. For Codex the irreducible extra is the `openshard hooks
codex` process start (Codex has no HTTP hook type), which is why
`PostToolUse` is installed async.

Measured on one development machine (Windows 11, Python 3.11, node 24;
`--iterations 100`, run alone). A regression signal, not a universal
claim -- the same machine's Claude numbers are in
`capture-performance.md`, and it carries an unrelated editable-install
import hook that inflates every process start.

| Scenario | n | median | p95 | p99 |
|---|---:|---:|---:|---:|
| codex: POST UserPromptSubmit (python client) | 100 | 15.1ms | 27.1ms | 37.1ms |
| codex: POST PostToolUse Bash (python client; async hook in Codex) | 100 | 15.1ms | 26.8ms | 33.3ms |
| codex: POST PostToolUse apply_patch (python client) | 100 | 14.5ms | 31.4ms | 36.9ms |
| codex: POST Stop (python client; folds in background) | 100 | 20.0ms | 32.8ms | 48.1ms |
| codex: Stop POST returned -> receipt folded in runs.jsonl (not on the caller's path) | 100 | 238.6ms | 571.2ms | 2474.2ms |
| opencode: POST chat.message (python client) | 100 | 8.7ms | 25.1ms | 29.9ms |
| opencode: POST tool.execute.after bash (python client) | 100 | 7.8ms | 25.1ms | 30.2ms |
| opencode: POST message.updated usage (python client) | 100 | 9.2ms | 25.6ms | 37.2ms |
| opencode: POST session.idle (python client; folds in background) | 100 | 20.8ms | 32.5ms | 33.5ms |
| opencode: session.idle POST returned -> receipt folded in runs.jsonl (not on the caller's path) | 100 | 381.3ms | 2571.0ms | 2929.4ms |
| opencode: POST tool.execute.after via node `fetch` (plugin runtime stand-in) | 100 | 7.2ms | 16.7ms | 19.1ms |
| codex: `openshard hooks codex` UserPromptSubmit (real subprocess) | 20 | 356.1ms | 444.2ms | 527.1ms |
| codex: `openshard hooks codex` Stop (real subprocess, synchronous) | 20 | 424.2ms | 514.8ms | 529.6ms |
| codex: `openshard hooks codex --no-spawn` SessionEnd (real subprocess) | 20 | 423.0ms | 482.4ms | 575.5ms |
| server-side blocking time per request, aggregate over the 965 requests above | 965 | p50 3.5ms | 8.0ms | max 19.5ms |

Reading it: the service adds single-digit milliseconds server-side and
~8-20ms end to end over loopback for both agents -- the same envelope as
the Claude HTTP hooks. The OpenCode plugin pays only that. Codex pays the
process start on top (~350-425ms here, the same floor the Claude command
hooks had before PR9.5 and dominated by interpreter/site start-up on this
machine), synchronously for `Stop`/`SessionEnd`/`UserPromptSubmit` and
asynchronously for `PostToolUse`. The fold-behind rows are eventual
consistency: the receipt is normally visible a few hundred milliseconds
after the turn ends; the p99 tail (2-4s) is this box's git/antivirus
contention during the background fold and never blocks the agent.

`tests/test_codex_capture.py::TestServicePath::test_blocking_path_stays_within_budget`
and the OpenCode counterpart guard the server-side p50 < 25 ms / p95 <
50 ms budget in CI, loosely, exactly like the Claude test.

## Tests

* `tests/test_task_context_capture.py` — declared task context: launch-env
  validation, command-client header forwarding for every agent receiver and
  the in-process fallback, Claude HTTP hook installer/upgrade, the service
  flow (authorized-only, malformed/repeated/body-borne ids never bind, 200
  on conflict), reduced-payload decode/replay idempotency, buffer binding
  and conflict/late/after-end behaviour, one task across sessions and agents
  staying separate receipts, evidence labels, privacy, sync projection
  (plus the unchanged historical-ingestion case in
  `tests/test_historical_ingestion.py`).
* `tests/test_codex_capture.py` — translator (headers-only patch parsing,
  documented vs tolerated `apply_patch` keys, argv commands, internal tool
  names recorded by name only, malformed/unknown shapes under-reporting,
  Windows-style and CRLF patch paths, MCP tools), inline and HTTP records
  (identical stable view), `apply_patch` never `passed` / never
  hook-reported without git, receipt identity, Interrupt, unknown model,
  repo isolation, same session id as a Claude session, agent-scoped
  queue-line privacy, blocking budget, `hooks codex` fast path never
  importing fold code, `--no-spawn` fallback, installer idempotence /
  preservation / malformed config / uninstall, CLI
  install/uninstall/setup/doctor.
* `tests/test_opencode_capture.py` — translator, inline and HTTP records,
  idle never a completed turn (abort/idle regressions), `file.edited` as
  the only hook-reported file signal, `cost: 0` and mixed costs, per-message
  usage dedupe, provider/model identity vs routed OpenCode, the **real
  plugin executed under node** against representative SDK event shapes
  with a stubbed `fetch` (documents fed back through the translator and
  folded) plus the service-down → start → dies → cooldown → restart →
  queued events recover sequence with a bounded queue (the skip reason
  names the node found; `OPENSHARD_REQUIRE_NODE_PLUGIN_TESTS=1` turns a
  missing/too-old node into a failure), installer idempotence / port
  update / preservation of other plugins and `opencode.json` / user-owned
  file / uninstall, CLI.
* `tests/test_antigravity_capture.py` — translator (event from the command
  line, `error`/`fullyIdle` semantics, tool classification, malformed
  shapes, payload agent labels ignored, transcript/contents never read),
  inline and HTTP records (identical stable view), per-model Events,
  read vs write evidence, invocation-only sessions, baseline at receipt,
  idle sweep completeness, receipt identity, sync envelope and telemetry,
  replies, authentication (no token, another agent's capability),
  blocking budget, installer, CLI install/uninstall/setup/doctor.
* `tests/test_grok_build_capture.py` — translator (documented vs tolerated
  fields, event from the command line, Claude vocabulary never read as Grok,
  tool classification, malformed shapes, results/contents/transcripts never
  read), inline and HTTP records (identical stable view), `PermissionDenied`
  (tool name only, never opens a Shard, no approval receipt), no success
  signal from `PostToolUse`, `StopFailure` never a turn, receipt identity,
  sync envelope and telemetry, empty reply, authentication (no token,
  another agent's capability), installer (own file, other hook files
  untouched, idempotent, foreign entries kept, unparseable never clobbered),
  CLI install/uninstall/setup/doctor including "configured but unverified".
* `tests/test_hermes_capture.py` — translator (`status` as the only success
  signal, `on_session_end` per-turn semantics, tool classification incl. V4A
  headers, usage keyed by request id, subagent/approval attrs, unsubscribed
  events ignored, hostile shapes), inline and HTTP records (identical stable
  view), tokens without invented cost, approval outcomes never guessed,
  subagent linkage, repository opt-in (plain repo, non-repo, subdirectory,
  other agents unchanged, a not-opted-in answer is never cached), the
  authenticated service path, replies, blocking budget, installer (comment-
  preserving append, merge + one-time backup, idempotence, foreign hooks and
  allowlist entries preserved, refusal on unparsable input, exact uninstall),
  CLI install/uninstall outside a repository, setup (opt-in only), doctor
  readiness states.
* `tests/test_cross_agent_capture.py` — all three agents in one
  repository: distinct Shards and executors, `list_shards` /
  `search_history` / `relevant_context` reach each, receipts keep identity
  and provenance, a shared session id never merges, no cross-repository
  bleed, fail-closed tool semantics per agent (Claude `passed`,
  Codex/OpenCode `unknown`, hook-reported fallback needs a positive
  signal), pre-PR12 buffer / queue-line compatibility, the same through
  one running service, and a crash mid-queue with agent-scoped queue files
  (hook and status lines) replaying into separate Shards.

## Grok Bot (Cursor)

Grok Bot runs on a cloud computer and does **not** use the capture service
above: there are no hooks and no local repository to diff. Enterprise teams
can ingest Cursor's OpenTelemetry Export of Action Recording (`openshard
grok-bot ingest` / `serve`). Those events are observed by Cursor's platform
and recorded `directly_observed` with `metadata.observer =
cursor_action_recording`. Every other plan can only use the self-report skill
(`openshard grok-bot skill` / `report`), whose facts are all
`agent_reported`. See [Grok Bot](grok-bot.md) for the evidence comparison and
the limits.


## GitHub fallback metadata for cloud agents

The GitHub fallback is provider-neutral. A captured cloud commit must name the
agent explicitly with commit trailers; Openshard does not guess Codex, Claude
Code, Cursor or any other harness from GitHub alone.

Local agent commits get `Openshard-Agent` from the hook `openshard setup`
installs, and only inside a session Openshard observed: see
[Agent commit trailers](commit-trailers.md).

```text
Openshard-Agent: Claude Code
Openshard-Model: claude-sonnet-5.5
Openshard-Provider: Anthropic
Openshard-Surface: Claude cloud
Openshard-Owner: Michael Obasa
```

`Openshard-Effort` (`low`, `medium`, `high`, `xhigh` or `max`) says how hard the
agent was told to think. When the commits of a merged pull request name different
agents, or some name nobody, the merge's Receipt keeps `agent` unknown and lists
each name in `named_agents` with its model, effort and number of commits. Those
are claims from the commits, never attribution.

When the runtime exposes usage, it can also attach:

```text
Openshard-Tokens-Input: 12000
Openshard-Tokens-Output: 2400
Openshard-Tokens-Cache-Read: 8000
Openshard-Tokens-Cache-Creation: 1000
Openshard-Cost-USD: 0.1234
```

`Openshard-Tokens-Cache-Creation` is the total cache write; the optional
`Openshard-Tokens-Cache-Creation-1h` names the part billed at the 1-hour rate.

Claude Code cloud sessions do not add these themselves. In a repository where
`openshard setup` installed its `prepare-commit-msg` hook, the hook adds them to
every commit made in a Claude Code cloud session (`CLAUDE_CODE_REMOTE`), unless
commit trailers are opted out or a rebase is replaying commits; laptop sessions
are left alone, since their hook-captured Receipt already holds the usage.
Otherwise, before committing, the agent runs
`openshard usage trailers --append-to <message-file>` (or prints the
lines with `openshard usage trailers`). It writes `Openshard-Model`,
`Openshard-Usage-Scope` and the token trailers for the usage no earlier commit
has claimed, replacing any declared `Openshard-Model`, and prints a one-line
summary (scope, tokens, list-rate estimate) to stderr.

Codex gives the commands it runs its thread id (`CODEX_THREAD_ID`). In a Codex
thread Openshard did not capture, the same hook adds `Openshard-Model`,
`Openshard-Usage-Scope: agent` and the input, output and cache-read token
trailers from that thread's own cumulative `token_count`
(`$CODEX_HOME/sessions/.../rollout-*-<thread>.jsonl`), each token claimed by one
commit (`~/.openshard/usage-trailers/codex-<thread>.json`). Codex reports no
cache writes, so no `Cache-Creation` trailer is written. A thread served by
several models, or with a malformed counter, gets no usage trailers. A thread
Openshard captured is left alone: its Receipt already holds the usage.

- `Openshard-Usage-Scope: agent`: only the committing agent's own transcript.
  Claude Code gives commands no agent id, but each transcript (main thread
  `<session>.jsonl`, subagents `<session>/subagents/agent-<id>.jsonl`) records
  the Bash call it is waiting on before the command runs; the caller is the one
  whose open call is this command or `git commit`, narrowed by the repository
  and message-file paths when several agents commit at once. It counts every
  message of that transcript not yet claimed, so a subagent's first commit
  carries its whole run, and a rebase or merge before committing (which moves
  `HEAD` to a newer commit) does not shrink the count.
- `Openshard-Usage-Scope: session-window`: the caller could not be told apart,
  so every unclaimed message of the session since its latest landed claim (the
  whole session before the first) is counted. It may
  include parallel agents' work, and its Receipt cost is recorded with
  `cost_provenance: official_rate_estimate_session_window`.

Each message is claimed by one commit only (locked state in
`~/.openshard/usage-trailers/<session>.json`, shared by every agent and
worktree); a commit that never lands releases its claim. `--since COMMIT|TIME`
overrides where the window starts. When no true number
exists (no transcript, nothing new, malformed counters, several models,
surcharged requests) it prints nothing and exits 1. Do not copy token trailers
into a PR body: a squash-merge commit would read them again. In a throwaway cloud clone
a hook can do it for every commit:

```sh
printf '#!/bin/sh\nopenshard usage trailers --append-to "$1" || true\n' > .git/hooks/prepare-commit-msg
chmod +x .git/hooks/prepare-commit-msg
```

A provider-reported dollar amount wins. If only trustworthy token counters are
available, Core can calculate a dated official-list-rate estimate for an exact
supported model and marks it as estimated. Missing usage remains unknown, never
zero.

This fallback still records `capture_depth: partial`: GitHub and CI can prove
repository state and verification, but they cannot claim runtime events they
did not observe.

## Herdr

[Herdr](https://herdr.dev) runs each agent CLI in a terminal pane and exports
`HERDR_ENV=1`, `HERDR_WORKSPACE_ID`, `HERDR_PANE_ID` and `HERDR_BIN_PATH` to
processes in it. Openshard turns that into **declared** `correlation` links
(`evidence: declared`, no new Receipt fields):

```json
{"evidence": "declared", "source": "herdr", "external_ids": [
  {"namespace": "herdr.terminal", "id": "term_65dd088a69b528"},
  {"namespace": "herdr.pane", "id": "w5/p2"},
  {"namespace": "herdr.delegated_session", "id": "ses_0123456789abcdef0123456789abcdef"}]}
```

- **Launch context** (`herdr.terminal`, `herdr.pane`, `source: herdr`) is read
  where `OPENSHARD_CORRELATION_CONTEXT` is read: the command-hook processes
  (Claude `SessionStart`, Codex, Cursor, Antigravity, ...), `wrap` and
  `run`. One `herdr agent get <pane>` call with a 2 s timeout resolves the
  terminal id (cached per pane within the process). If Herdr is absent, slow or
  returns garbage, the terminal id is skipped and capture is unaffected.
  Claude's HTTP hooks carry no environment; the launch context reaches them
  through the existing authenticated capture header.
- An explicit `OPENSHARD_CORRELATION_CONTEXT` always wins. Herdr only supplies a
  missing `source` and appends its ids while the 16-id cap has room.
- **Delegation edges.** When a captured shell command (Claude `Bash`,
  Codex/others whose command hooks expose it) successfully runs
  `herdr agent prompt|send-keys|start <target>`, the target is resolved with
  `agent get` and the **child's `session_key`** is recorded on the **parent**
  Receipt as `herdr.delegated_session`. `get/list/read/wait` are ignored. If
  resolution fails, nothing is recorded; a target with a terminal id but no
  session or Core capture adapter still records `herdr.delegated_terminal`. Order is first-seen; ids beyond the 16 cap are dropped (they are
  appended last, so launch and explicit ids are never displaced).
- **Privacy.** The agent's raw session id never leaves the machine: the id is
  `ses_` + sha256(`<capture agent>:<session id>`)[:32], the same function that
  produces `session.session_key`. Only ids are copied: no prompt text, cwd or
  terminal output.

Platform matching rule: a parent Receipt's `herdr.delegated_session` id equals
the child Receipt's `session.session_key`. `herdr.terminal` groups Receipts
captured in one terminal.

Limitations: workspace and pane ids are reused across Herdr restarts, so
`herdr.pane` is a hint, not an identity (`herdr.terminal` and the session key
are the strong identifiers). A delegation is seen only if the orchestrator's
shell command is captured. A Herdr-run agent without a Core capture adapter
has no child Receipt to link. Cost and tokens stay on each agent's own Receipt;
Core never sums across a delegation, which would double count.
`openshard workflow timeline --task-id ID --herdr-terminal TERM` shows these ids
and can filter by terminal.

**Codex in Herdr: start it with `codex --no-daemon`.** Codex 0.162 runs hooks
and tools in a shared background app-server daemon by default. The daemon was
started outside the pane, so its hooks never see `HERDR_*` (or the pane's
`PATH`): the Codex Receipt carries no `herdr.terminal`, Herdr never learns the
Codex session id, and the lead's delegation cannot be linked. `--no-daemon`
runs Codex, and so its hooks, as a child of the pane. Also note that
`herdr agent prompt ... --wait` fails with `agent_prompt_stalled` when the
agent reports `working` later than 5 s (cold hook start-up on Windows);
because that command then exits non-zero, no delegation edge is recorded. A
more robust orchestrator sequence is `agent prompt` without `--wait`, then
`agent wait --until working`, then `agent wait --until done --until idle`.
