# Agent control

Your organisation's rules (Settings, Policies) can stop Claude Code and Codex
before they change a file or run a command. It is off until you turn it on, one
repository and one person at a time:

```bash
openshard control install claude
openshard control install codex    # then run /hooks in Codex and approve it
openshard control status           # is it on, and which rules apply
openshard control uninstall claude # turn it off
```

| Rule in Settings, Policies | Claude Code | Codex |
| --- | --- | --- |
| Blocked files | Refused | Refused |
| Files that need approval | Asks you first | Refused, because Codex can't be told to ask |
| Blocked commands | Refused | Refused |
| Models, providers and spend | Not applied | Not applied |

Model and spend rules apply only to Openshard Native. Openshard's own built-in
file rules are not applied to Claude Code or Codex. When no rule applies
Openshard says nothing, so the agent's usual permission prompts still appear.

## How it works

The agent runs `openshard control hook claude` (or `codex`) before each edit or
command. This is its `PreToolUse` hook, in `.claude/settings.local.json` or
`.codex/hooks.json`. The hook answers `deny`, `ask` or nothing, never `allow`.

Rules come only from the organisation's Policies page, not from a file in the
repository. They are fetched at most once a minute and kept in
`<OPENSHARD_HOME>/policy_cache/`. If Openshard can't be reached, the saved copy
still applies. If you never logged in to Openshard, there are no rules to apply.

## When the rules can't be read

The agent is stopped at every edit and command, never let through. This happens when:

- Openshard can't be reached and there is no saved copy yet.
- The saved login is damaged. `openshard run` stops too.
- The check itself can't start, fails or takes too long, for example because
  Openshard was uninstalled. This needs Claude Code 2.1.295 or later. Older
  versions carry on without the check.

Run `openshard control status` in your own terminal. It says what is wrong and
how to fix it. `openshard control uninstall claude` (or `codex`) turns the check off.

If you turned this on with Openshard 0.6.3, run `openshard control install claude`
again to stop the agent when the check can't start. `status` reminds you.

## On the Receipt

`openshard last` shows `Your rules  1 step refused · 2 sent to a person to approve`.
The record is `capture.agent_control`: the counts, and for the last 20 answers
the time, the reason, the kind of rule and the version of the rules. It never
holds the file path or the command. The Platform is sent only the counts, the
kinds of rule and the version.

It says what Openshard told the agent. It does not say what the person answered,
or that Openshard controlled the run, so `policy_decisions` stays empty. The
agent can write to the folder this is kept in, so it is a record, not proof.
A Receipt without it means no rule was met or the check was off, not that the
agent was checked.

## Limits

This is a guard rail, not a sandbox.

- It sees file edits and the text of commands. It has no rule for the network,
  MCP tools or reading files.
- A shell command that writes to a blocked file (`echo x > infra/prod/a`) is not
  seen as an edit. Block the command as well, or use the agent's own sandbox.
- A blocked command inside a script file or behind an alias is not seen. Nor is
  one with options in the middle: `git -C app push` is not matched by `git push`.
- Codex does not run the check for text it types into a command that is already
  running, so a blocked command typed into an open shell is not seen.
- The agent can edit the settings file the hook lives in. Only the agent's
  managed settings, set by an administrator, make a hook permanent.
- Codex skips the hook, without a warning, until you approve it under `/hooks`.
  `openshard control status` says when that is still to do.
- A command over 200,000 characters, not counting heredoc text, is too long to
  check: Claude Code asks you and Codex's is refused.
- The check gives itself 4 seconds, reading the rules included. A step it can't
  finish checking by then is treated the same way.
- If the hook can't start, or takes over 10 seconds, Codex 0.180.0 stops the
  step; Codex 0.162.1 carries on.
- Cloud agents and other agents are not covered.

Checked with Claude Code 2.1.358 and Codex 0.180.0 and 0.162.1 on Linux, with a
scripted model asking for the steps. Not tried on Windows or macOS.
