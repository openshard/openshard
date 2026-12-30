# Real agents, stand-in model

Two checks that run real programs and cost nothing: a small local server plays the model, so no account is needed.

| Script | What it proves |
|---|---|
| `agents_smoke.py claude goose pi deep-agents grok-build --out DIR` | Each agent writes a file, runs a passing and a failing test, uses a sub-agent (not Pi, which has none), and is killed part way. Every session must leave one right Receipt, and a killed one must not read as finished. |
| `upgrade_smoke.py dist/*.whl --from 0.6.3 0.5.0 --out DIR` | Old release, then this build, then the old release again, in one repository. No Receipt may be lost or changed. |

They use the `openshard`, `claude`, `goose`, `pi`, `dcode`, `grok` and `uv` on PATH, new home folders, and send nothing to
the Platform. Run both on Linux, Windows and macOS with the **Real agents** workflow before a release.

Not covered: a real paid model, the agents' desktop apps, and Devin, which needs an account.
