# Check usage before a release

Run a small task in a clean repository for each agent and environment you plan to support. Record the commit and receipt ID. Compare the local receipt with the same hosted ID after syncing twice. Check that the second sync added no duplicate, then repeat with a network interruption.

Run these checks on the candidate build.

```sh
openshard usage coverage --limit 1 --require agent --require model --require tokens --require cost
openshard usage coverage --from-file receipts.json --require model --require effort --require tokens --require cost
```

The first command reads the latest local receipt plus later usage. The second expects a JSON array or a `receipts` array, newest first. Use full hosted records for the release check. A summary export can omit fields that exist in the full record. Use `--limit` to select the sample size (default 50) and `--json` for counts. Empty samples and missing required fields return a nonzero exit. The command displays counts only. It does not change repository merge rules or publish a release.

A model name can be supplied by a commit author. Check the original source before claiming automatic detection. The tokens column needs both input and output. Cost includes estimates. Inspect the breakdown for the rate and source. An effort setting differs from a reasoning token count. Code verification remains a separate decision.

## Expected evidence by integration

| Integration | Evidence to test | What can still be missing |
| --- | --- | --- |
| Claude Code | Hook model and effort, matching transcript counters and cache pricing, how full the context window was | A hook without a transcript can lack usage |
| Codex CLI | Per turn: model, effort, approval policy, sandbox, network, tokens and price of every request (sub-agents included), command exit codes, how full the context window was | A setting that changed inside one Receipt; per-turn detail on a Codex too old to label its requests |
| OpenCode | Per-message model, tokens and cost | Provider fields omitted by the plugin |
| Hermes | Model, provider and usage on an identified API request | Missing request ID or usage |
| Grok Build desktop app (formerly Cursor) | Hook model and later matched usage | Hook alone lacks tokens and a price |
| Antigravity | Invocation model and hook activity | Hook has no token counts or cost |
| Grok Build terminal | Hook activity; model and tokens per turn from the session's `usage.json` | A price when the turns together can include a request over that model's long-context threshold (200,000 prompt tokens for Grok 4, 256,000 for Grok 5 Beta; Grok charges that whole request double, and the file doesn't say how long each was), or for a model with no token list rate |
| Goose | Model, provider and tokens from Goose's session database | A price, when Goose has no rate for the model |
| Pi | Model, provider, tokens and price for each reply | A price, when Pi has no rate for the model |
| Deep Agents Code | Model | Tokens and price: neither its hooks nor its session file carries them |
| Devin | Files, commands and their exit codes in a [cloud session](agent-capture.md) with the plugin. The CLI is untested | Model, tokens and price: Devin reports none |
| Factory Droid | Model and tokens from its session file | A price (Droid gives none in dollars); tokens for a session that began before the Receipt, or that Droid itself leaves at zero |
| Muse Code | Model, provider and tokens for each reply | A price; tokens when another provider than Meta reports cached tokens without a total |
| GitHub-only cloud work | Commit and independent check results | Agent, model, effort and usage need separate evidence |

Do not advertise full usage coverage for a surface until a live test passes. Keep the GitHub-only case in the test set to catch false claims of zero cost.

## Codex thread lookup

On a machine with a signed-in Codex CLI, set `OPENSHARD_CODEX_USAGE=1` in the process running sync to opt in. Sync looks up only the active `CODEX_THREAD_ID` when exactly one locally captured Codex receipt matches in the repository. It requires an already synced, unchanged receipt for this organisation. It skips measured tokens and limits polling to one provider lookup per sync. A background service without that thread variable does no automatic Codex lookup.

For a completed session outside its original process, run `openshard usage reconcile codex --receipt ID`, then `openshard sync now`. An unavailable runtime or an ambiguous ID leaves usage unchanged. Account totals cannot establish a task price.

`openshard usage account` shows the tokens a whole signed-in ChatGPT account used each day, ChatGPT Work included. OpenAI names no model or task for them, so they never change a Receipt. `--send` sends the dates and token counts, and nothing else, to your organisation.

`openshard usage limits` shows how much of the account's five-hour limit is used. ChatGPT Work uses that limit too, so your organisation can put a rough cost on a block of Work and share it between the commits made in it. It is marked as an estimate and never stored as a recorded cost. `--send` sends one reading: the plan's name, the percent and when the window ends. A window can only be read while it is open. `--auto on` reads and sends it every ten minutes while the capture service runs, which it does during agent sessions on this computer and for four hours after. It is off until you turn it on, and `--auto off` stops it.

Native dollar usage is a runtime figure. A runtime estimate takes priority over a list-price calculation. Calculations need one model and a known rate tier. An aggregate exceeding the short context limit cannot establish the length of each request. No conversation content is added to usage evidence.
