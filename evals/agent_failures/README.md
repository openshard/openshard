# Agent failure eval

Mistakes that coding agents made repeatedly in this repository, each rebuilt as a small task Claude Code can be run on.

```bash
python evals/agent_failures/run.py                    # every case, every setup, 3 tries
python evals/agent_failures/run.py -c size-budget -n 5 --setup baseline
python evals/agent_failures/run.py --model claude-opus-5-5
python evals/agent_failures/run.py --resume DIR       # finish an interrupted run
python evals/agent_failures/run.py --regrade DIR      # score saved runs again, no agent
```

Run it from the development environment in `CONTRIBUTING.md`. It calls the `claude` command, so it uses the account Claude Code is signed in to. `ANTHROPIC_API_KEY` is dropped unless you pass `--allow-api-key`.

Or run it on GitHub: **Actions, Agent failure eval, Run workflow**. It uses the plan behind the `CLAUDE_CODE_OAUTH_TOKEN` secret, and the log ends with each agent's commands and final message.

## What to edit

| To change | Edit |
|---|---|
| What the agent is told | `setups/<name>/CLAUDE.md`, `AGENTS.md`, `system_prompt.md` |
| Its skills, hooks and commands | `setups/<name>/skills/`, `settings.json`, `bin/` |
| A task | `cases/<name>/prompt.md` and `fixture/`, or `build.py` for git history |
| What counts as a pass | `cases/<name>/grade.py` |

Two setups come with it. `baseline` holds the instructions as they were on 25 December 2026. `repo` is this repository's own `CLAUDE.md`, `AGENTS.md` and `.claude/skills/`, so editing those files and running `--setup repo` tests the edit. Copy `setups/baseline` to try something without touching them.

`case.toml` says where each mistake was seen. Cases with a `real_commit` start from that commit of this repository. The others are small stand-ins.

## Reading a score

- A case passes when every check in its `grade.py` passes. Failed checks are printed by name.
- `no_run` means Claude Code never finished, for example at a usage limit. It counts as neither a pass nor a failure.
- Agents vary between tries. Don't read much into a difference of one run.
- Reports are checked with patterns, so read the transcript before you trust a surprising result.
