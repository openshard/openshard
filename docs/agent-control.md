# Agent control

`openshard control install claude` makes Claude Code follow your organisation's
rules (Settings, Policies) in this repository. It is off until you turn it on.

| Rule in Settings, Policies | What Claude Code is told |
| --- | --- |
| Blocked files | Refused |
| Files that need approval | Ask the person first |
| Blocked commands | Refused |

Model and spend rules still apply only to Openshard Native. Openshard's own
built-in file rules are not applied to Claude Code. When no rule applies the
hook says nothing, so Claude Code's usual permission prompts still appear.

`openshard control status` shows whether it is on and which rules apply.
`openshard control uninstall claude` turns it off.

## How it works

Claude Code runs `openshard control hook claude` before each edit or command
(its `PreToolUse` hook, in `.claude/settings.local.json`). The hook answers
`deny`, `ask` or nothing. It never answers `allow`.

Rules are fetched at most once a minute and kept in
`<OPENSHARD_HOME>/policy_cache/`. If Openshard can't be reached, the saved copy
still applies. If there is no saved copy, Claude Code asks you before each edit
or command, because the rules are unknown. With no Openshard login there are no
rules to apply.

## On the Receipt

`openshard last` shows `Your rules  1 step refused · 2 sent to a person to approve`.
The record is `capture.agent_control`: the counts, and for the last 20 answers
the time, the reason and the version of the rules. It never holds the file path
or the command. It says what Openshard told Claude Code. It does not say what the
person answered, or that Openshard controlled the run, so `policy_decisions`
stays empty. It is kept on your computer and not sent to the website yet.

## Limits

This is a guard rail, not a sandbox.

- Claude can edit the settings file the hook lives in. Only Claude Code's
  managed settings, set by an administrator, make a hook permanent.
- A shell command that writes to a blocked file (`echo x > infra/prod/a`) is not
  seen as an edit. Block the command as well, or use Claude Code's sandbox.
- A blocked command inside a script file or behind an alias is not seen. Nor is
  one with options in the middle: `git -C app push` is not matched by `git push`.
- If the hook can't start, or takes over 10 seconds, Claude Code carries on
  without it.
- Codex is not covered yet.
