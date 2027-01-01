# Agent instructions

Follow [CLAUDE.md](CLAUDE.md). It applies to every coding agent in this repository, not only Claude Code.

## Put your name on every commit

Openshard shows who did the work, and a commit that names no agent shows as "unknown". End each commit
message on your branch with these lines, filled in for yourself:

```text
Openshard-Agent: ChatGPT
Openshard-Model: gpt-6.3-astra
Openshard-Effort: medium
```

- Leave out a line you are not sure of. Never guess a model or an effort level.
- A Claude Code cloud session uses `Claude-Session: <session link>` instead, which links the commit to its Receipt.
- Name only yourself, in commits and not in the pull request description. Squash merging keeps these lines off `main`.
