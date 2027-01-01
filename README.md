<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/openshard/openshard/main/docs/assets/openshard-wordmark-white.png">
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/openshard/openshard/main/docs/assets/openshard-wordmark-black.png">
    <img src="https://raw.githubusercontent.com/openshard/openshard/main/docs/assets/openshard-wordmark-black.png" alt="Openshard" width="560">
  </picture>
</p>

<h3 align="center">Receipts for AI coding agents.</h3>

<p align="center">
  <strong>Openshard records changes made by AI coding agents and checks the evidence behind each pull request.</strong>
</p>

<p align="center">
  See which files changed, who ran the checks and whether they passed.<br>
  When your agent shares usage, the receipt can also show tokens and a reported cost or API estimate.<br>
  Teams can also block agent work from merging until its receipt proves it.
</p>

<p align="center">
  <sub>An audit trail, merge gate and policy layer for AI coding agents, neutral across vendors.</sub>
</p>

<p align="center">
  <a href="https://pypi.org/project/openshard/"><img src="https://img.shields.io/pypi/v/openshard?label=PyPI" alt="PyPI"></a>
  <a href="https://github.com/openshard/openshard/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache 2.0"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/macOS%20%C2%B7%20Linux%20%C2%B7%20Windows-tested-success" alt="macOS, Linux, Windows">
</p>

<p align="center">
  <a href="https://openshard.dev">Website</a> ·
  <a href="https://github.com/openshard/openshard/tree/main/docs">Docs</a> ·
  <a href="https://openshard.dev/resources/changelog">Changelog</a> ·
  <a href="https://openshard.dev/pricing">Pricing</a>
</p>

---

## Start in one minute

To record a Receipt, you need a Git repository and a [supported coding agent](#works-with) installed and ready to use. Openshard requires Python 3.11+.

Install [pipx](https://pipx.pypa.io/stable/installation/) or [uv](https://docs.astral.sh/uv/getting-started/installation/). On Linux with Python and pip, you can get uv with `python3 -m pip install --user uv` and add `$HOME/.local/bin` to your `PATH` if needed.

```bash
uv tool install --python 3.11 openshard     # or: pipx install openshard
```

No agent yet? Run `openshard demo` to see a sample Receipt without an account. The demo does not save the sample to your history.

To capture your first task:

```bash
cd your-project
openshard setup            # finds your agents and sets them up
```

Now use Claude Code, Codex, Grok Build or any [supported agent](#works-with) exactly as you do today. When it finishes:

```bash
openshard last             # the receipt for that run
```

When the agent commits, Openshard re-runs your checks on that exact commit by itself, in the background, so "tests pass" is proven rather than just claimed. If you commit the agent's work yourself, run `openshard verify` to re-run checks on your current checkout for the latest Receipt. This requires an existing Receipt.

Local capture needs no Openshard account or API key. Receipts stay in your repo.
Stuck? `openshard doctor` shows what's working, agent by agent.

**Using Claude everywhere?** `openshard setup --everywhere` sets up every Claude Code session on this computer (any repository, terminal or desktop app), links it to the Platform, and writes a plugin for your Claude account so chats that write code on desktop, web or phone get Receipts too. See [docs/claude-plugin.md](docs/claude-plugin.md).

## What you get

Here is a real receipt for a Claude Code change (the key rows of `openshard last --more`). First, what the agent claimed:

```text
  Task        Round prorated seat charges down so nobody is overcharged
  Executor    Claude Code
  Model       Claude Opus 5.5
  Changed     2 files (billing.py, test_billing.py)
  Checks      1/1 passed (agent-reported)
  Verified    Not verified by Openshard (agent reported 1/1 passed)
```

Then the same receipt seconds later, after Openshard re-ran the checks on the agent's commit, with nobody typing a command:

```text
  Verified    Passed (Openshard re-ran the check(s): 1/1 passed @ 654b65e898ea)
  Signature   Signed · key d30b2a87
```

Every receipt answers the questions you'd ask before merging:

| Question | What the receipt shows |
| --- | --- |
| **What changed?** | Every file the agent touched, checked against git. |
| **Did it really work?** | The agent's own claim is marked as a claim. It only becomes **verified** when Openshard re-runs your checks (automatic when the agent commits) or CI passes on that exact commit. |
| **What did it cost?** | [Coverage varies by integration](docs/usage-coverage.md). A missing price stays unknown. API estimates are labelled. |
| **What's missing?** | If something couldn't be recorded, it says so. It never guesses or fills a gap with zero. |
| **Was it edited later?** | Every receipt is signed. Any later change shows up. |

## Block unproven agent work from merging

The **merge gate** is a GitHub check that passes or fails each pull request using its receipt. Verified work passes. Failed checks, unfinished verification, or agent changes with no receipt fail. There is no "pass with warning".

Agent commits are marked in git (an `Openshard-Agent` trailer), so the gate can tell agent work from human work. Today that mark is added automatically for Claude Code; you can turn it off with `openshard setup --no-commit-trailers`.

The gate uses the hosted dashboard, so it needs a Pro or Team plan. Setup takes one workflow file: [docs/merge-gate.md](docs/merge-gate.md).

## Works with

| Agent | How it connects |
| --- | --- |
| Claude Code, Codex, OpenCode | Set up automatically by `openshard setup` |
| Grok Build, desktop app (formerly Cursor) | Its own hooks, set up by `openshard setup` or `openshard capture install cursor` |
| Grok Build, terminal | Its own hooks, set up by `openshard setup`; it asks you to trust the folder once |
| Google Antigravity | Its own hooks, set up by `openshard setup` |
| Goose, Pi, Deep Agents Code, Factory Droid, Muse Code | Their own hooks, set up by `openshard setup` (Pi, Deep Agents and Muse Code ask you to trust the folder once) |
| Hermes Agent | Shell hooks, after a one-time approval in Hermes |
| Claude chats that write code (desktop, web, phone) | [The Openshard plugin](docs/claude-plugin.md) for your Claude account |
| Cloud agents (Claude Code on the web, Codex cloud, CI) | [Remote capture](docs/remote-capture.md) |
| GitHub | The Openshard GitHub App shows receipts on pull requests and runs the merge gate |

Openshard watches these agents. It doesn't run them, slow them down or change how they work. Details: [docs/agent-capture.md](docs/agent-capture.md).

## Free locally. Pay when your team needs it.

| | Free | Pro | Team |
| --- | --- | --- | --- |
| Full receipts on your machine | ✓ | ✓ | ✓ |
| Checks re-run automatically when an agent commits | ✓ | ✓ | ✓ |
| Dashboard across all your machines |  | ✓ | ✓ |
| Merge gate |  | Your repos | Your whole org |
| Shared team dashboard, rules and roles |  |  | ✓ |

Prices and trials: [openshard.dev/pricing](https://openshard.dev/pricing). To connect to the dashboard:

```bash
openshard login        # approve this computer in your browser, no key to copy
```

## Your code stays yours

- **On Free, your receipts never leave your machine.** They live in your repo's `.openshard/` folder.
- **Before you turn on sync**, review `openshard history --json` locally. Synced receipts include task text, which can contain a scrubbed excerpt of your first prompt, alongside file names, checks and usage. Keep sync off for sensitive tasks. See [docs/platform-sync.md](docs/platform-sync.md).
- **Basic usage stats** (version numbers, counts, timings; never code, prompts or file names) help us fix bugs. Turn them off with `openshard telemetry off`. They're always off in CI. See [docs/telemetry.md](docs/telemetry.md).
- **The core is open source** (Apache 2.0), so you can read every line that runs on your machine.

## Everyday commands

```bash
openshard last             # latest receipt (add --more for detail)
openshard history          # recent agent work in this repo
openshard verify           # re-run your checks and record the result
openshard doctor           # is everything set up correctly?
openshard stats            # totals for this repo: agents, models, checks, cost
```

Add `--json` to most commands for scripts. All commands: [docs/cli-reference.md](docs/cli-reference.md).

<details>
<summary><strong>How trustworthy is a receipt? (the honest version)</strong></summary>

<br>

Each receipt is signed with a key stored on your machine. That catches any later edit by someone without the key.

It can't stop the agent itself, because an agent runs as you and can read that key. That's why receipts synced to the dashboard are also witnessed there as the work happens: a record that left your machine can't be quietly rewritten afterwards.

Signed doesn't mean verified. Only an Openshard re-run or a passing CI check on that commit makes a result verified. Full details: [docs/signing.md](docs/signing.md).

</details>

## Status

Alpha, shipping most days. Tested on macOS, Linux and Windows on every change.
Found a bug or something odd? [Open an issue](https://github.com/openshard/openshard/issues/new/choose), or email michael@openshard.dev.
Security issues: please report privately, see [SECURITY.md](SECURITY.md).

[Contributing](CONTRIBUTING.md) · [Architecture](docs/architecture.md) · [Changelog](CHANGELOG.md) · [License](LICENSE)
