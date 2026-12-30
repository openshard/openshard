# CLI reference

This is a task-oriented tour of the Openshard CLI, moved out of the README to
keep that focused on the beginner flow (`openshard setup` -> use your coding
agent -> `openshard last`).

For the full, always-current list of commands, run `openshard --help` (root
commands, grouped) or `openshard <group> --help` for any group. This document
is a curated subset with examples; it does not enumerate every command.

Set up and check Claude Code capture:

```bash
openshard setup                                    # Configure Claude Code capture for this repo (safe to re-run)
openshard setup --json                             # Same, with a machine-readable result
openshard setup --agent --json                     # Read-only status snapshot; never writes (CI/agents)
openshard setup --no-commit-trailers               # Don't mark agent commits with Openshard-Agent (docs/commit-trailers.md)
openshard doctor                                   # Health check: repo, history, Claude Code, MCP, hooks, enrichment
openshard mcp install claude                       # Lower-level: MCP server + hooks + status line only
openshard capture rotate-token                     # Replace the local capture token (then re-run setup per repo)
openshard mcp uninstall claude                     # Remove Openshard's Claude Code config; history is never deleted
```

Configuration. `set-owner` writes `identity.owner` to the user-global
`~/.openshard/config.yml` (under `OPENSHARD_HOME` when set), or with `--repo` to
`<repo root>/.openshard/config.yml`. A repository config's owner wins over the
user-global one. The owner is only what you set here, or, when none is set,
the person who approved `openshard login` (the Platform's `approved_by`,
written user-globally as `Name <email>`; the same person the key syncs as, so the
Platform can show a verified owner). It is never inferred from git, the OS
account or organisation metadata, and Receipts already recorded keep their owner. `--repo` must run inside a project repository (never the home
directory or a repository containing it), and refuses when the repository only
has a root `config.yml`. The rewritten file keeps its other keys but not YAML
comments:

```bash
openshard config show                              # Active configuration, secrets redacted
openshard config show --json                       # Same, machine-readable
openshard config set-owner "Jane Doe"              # Stamp new Receipts with this owner (user-global)
openshard config set-owner "Platform team" --repo  # Same, for this repository only
openshard config set-owner --clear                 # Remove the owner (add --repo for the repository config)
```

Grok Bot (Cursor's cloud teammate; see [grok-bot.md](grok-bot.md)):

```bash
openshard grok-bot ingest export.pb --repo PATH    # Enterprise: ingest an OTLP logs export of Action Recording (protobuf or OTLP/JSON)
openshard grok-bot serve --repo PATH               # Enterprise: OTLP/HTTP receiver; needs OPENSHARD_GROK_BOT_OTLP_TOKEN
openshard grok-bot skill                           # Print the self-report skill to give to the Bot
openshard grok-bot report -                        # Record a Bot self-report (JSON on stdin) as an agent_reported Shard
```

Import past Claude Code / Codex history (see
[architecture/historical-ingestion.md](architecture/historical-ingestion.md)).
Receipts are labelled "Reconstructed from history" and are never marked as
observed live. When Platform sync is connected, only the normal scrubbed Receipt
projection is eligible to sync; raw transcript/import metadata stays local:

```bash
openshard ingest sources                           # Detect local history: sessions found, how many belong to this repo
openshard ingest scan claude-code --since 2026-06-01  # Dry run: what would be imported, duplicates, evidence coverage
openshard ingest run                               # Import into new sealed receipts; safe to re-run; Ctrl-C pauses
openshard ingest status                            # Latest job: counts, quarantined items (no content)
openshard ingest resume ijob_...                   # Resume a paused/interrupted job; nothing is written twice
openshard ingest cancel ijob_...                   # Stop a job at its next checkpoint
```

Most developers who want the interactive experience should start with the TUI:

```bash
openshard tui                                      # Launch the Openshard terminal UI
```

Run tasks:

```bash
openshard run "Review this repo for risks"         # Run a task through Openshard from the shell
openshard run --workflow native "Fix this bug"     # Run using the native workflow path
```

Inspect what Openshard captured (local, offline, works from any subdirectory of the repo):

```bash
openshard last                                     # The latest Receipt: one short card, the verdict last
openshard last --more                              # The same Receipt with every recorded detail
openshard last --full                              # Show full stored/debug details
openshard verify                                   # Re-run approved checks for the latest receipt (OpenShard-observed evidence)
openshard verify --dry-run                         # Show which checks would run, and their safety class
openshard verify --from-observed --approve         # Also re-run the agent's observed checks; allow needs-approval commands
openshard verify --strict                          # Same, but exit 0 only when verified: 1 when a check failed, 2 when a check could not run or the result needs review
openshard verify --ci                              # Attach the GitHub check-run verdict for this Shard's exact commit (independent evidence; needs gh)
openshard verdict --commit <sha> --json            # Verified / failed / unknown for one commit, from recorded evidence (exit 0/1/2; 3 error; docs/verdict.md)
openshard verdict --task <task_id> --json          # Same for a task: its latest Receipt decides
openshard ci gate --commit <sha> [--base <sha>]    # Merge gate: pass or fail from the commit's Receipt in the Platform (docs/merge-gate.md)
openshard remote create --agent codex              # Open a hosted remote capture for a cloud agent environment; prints its short-lived token (trusted machine)
openshard remote attach                            # In the environment: attach to the capture named by $OPENSHARD_REMOTE_CAPTURE_URL / $OPENSHARD_REMOTE_TOKEN
openshard remote status | flush | detach           # What is attached and queued; send now; forget
openshard remote list | revoke <id>                # The organisation's captures; close a token early (trusted machine)
openshard history                                  # Recent receipts for this repo, newest first
openshard history --limit 20 --json                # Same, more rows, machine-readable
openshard context "fix the flaky auth test"        # What relevant_context would give an agent, and why
openshard context --text "fix the flaky auth test" # Just the block an agent would receive
openshard learn signals                            # Evidence-backed learning signals for this repo (see learning.md)
openshard learn signals "update dashboard layout"  # The signals an OSN run would get for a task, and why
openshard learn inspect ls_9a779064fd35            # One signal: counts, freshness, supporting Receipts
openshard learn last                               # What learning did on the latest OSN run, and its outcome
openshard learn impact                             # Outcomes with vs without learning (observational)
openshard learn scoreboard                         # Each agent-and-model pair: verified outcomes, claims, cost
openshard learn shadow                             # Which pair Openshard would have picked for past work (changes nothing)
openshard insights overview                        # Fast evidence-backed analytics over local Receipts
openshard insights models --task visual            # Model outcomes for one recorded task class
openshard insights costs --by agent                # Known cost only; unknown is never treated as $0
openshard insights graph --find rcpt_...            # Receipt relationship neighborhood
openshard insights ask "Which model performs best?" # Plain-English query with conservative evidence rules
openshard stats                                    # Counts over recorded receipts (agents, models, checks, est. cost)
openshard stats completeness                       # Receipt completeness heuristic
openshard stats failures                           # Failure categories over recent runs
```

Reflect and export:

```bash
openshard reflect last                             # Advisory reflection on the last run (local, no model calls)
openshard pr comment                               # Generate a GitHub-ready PR comment from the last run
openshard pr comment --output pr-comment.md        # Write the PR comment to a file
```

Record feedback:

```bash
openshard feedback accept                          # Mark the latest run as accepted
openshard feedback reject --reason "..."           # Mark the latest run as rejected
openshard feedback retry --reason "..."            # Mark the latest run as needing a retry
openshard feedback note "kept as-is"                # Add a free-text note
```

Infer local session signals:

```bash
openshard session infer                            # Infer local behavioural/session signals from run history
```

Workflow packs:

```bash
openshard packs list                               # List available workflow packs
openshard packs show production-iac-hardening      # Show details for a workflow pack
openshard packs prompt production-iac-hardening    # Print the pack prompt
```

Model registry and policy:

```bash
openshard models list                              # List registered models
openshard models role reasoning                    # Show reasoning-capable models
openshard models role cheap_control                # Show low-cost/control models
openshard models mode ask                          # Show Ask Mode model policy
openshard models mode plan                         # Show Plan Mode model policy
```

Local evals:

```bash
openshard eval list                                # List eval suites
openshard eval validate --suite basic              # Validate an eval suite
openshard eval run --suite basic                   # Run an eval suite
openshard eval report                              # Show latest eval report
openshard eval compare                             # Compare models by eval results
openshard eval stats                               # Show eval stats
```

Useful TUI commands:

```text
/ask what models do you support?                   # Ask Openshard product/model questions
/plan review this repo for production readiness    # Generate a local plan without writing files
/packs                                             # List workflow packs inside the TUI
/pack production-iac-hardening                     # Load a workflow pack inside the TUI
/last                                              # Show the latest run
/last more                                         # Show expanded run details
/last full                                         # Show full debug/audit details
/feedback accepted                                 # Record feedback for the latest run
/clear                                             # Clear the output panel
/quit                                              # Exit the TUI
```

After a run completes, the TUI shows command hints for `openshard reflect last` and `openshard pr comment`.