# Tool calls on a Receipt

A synced Receipt can carry `tool_calls`: one line per tool call the agent's
own hooks reported. Openshard observed these reports; it did not run or
control the calls, so the block is always `agent_reported`.

Each line has the tool's name, a kind (`shell`, `edit`, `read`, ...), a short
target, when it ended, how long it took and how it ended.

## What the target can hold

| Kind | Target |
|---|---|
| Shell | The program and, for a few known tools, its first subcommand: `git commit`, `pytest` |
| Read, edit, write | A path inside the repository |
| MCP | `server/tool` |
| Search, web, subagent, other | Nothing |

Arguments, file contents, search text, web addresses and output are never
sent. A path outside the repository is left out.

For Claude Code, the time is the one it reports for each call, without the
time spent on a permission prompt, and a call made by a sub-agent names it.
Older Claude Code versions report neither, so both stay empty.

## What it leaves out

- At most 200 calls are listed. `total` counts every call.
- Claude Code's own file reads are counted (`unlisted_by_kind.read`) but not
  listed, because Capture keeps no Event for them.
- A duration the agent did not report stays empty, with the reason in
  `not_recorded`. It is never worked out from the gap between two calls.
- A shell call whose outcome was not reported is `unknown`, not `ok`.
- If the list would make the Receipt larger than the Platform accepts, the
  list is left out and the rest of the Receipt is sent.
