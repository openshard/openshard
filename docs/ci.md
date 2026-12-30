# CI: Fast PR Gate and Full Main Validation

OpenShard's CI is tiered. Pull requests get the fastest run that still
proves enough to merge safely; `main` and releases get everything.

| Tier | Workflow | Runs on | What it proves |
|------|----------|---------|----------------|
| 1 | **Fast PR Gate** (`ci.yml`) | every PR | ruff + mypy, the invariant suite, every test that can reach the change, Windows and macOS smoke slices when relevant |
| 2 | **Fast PR Gate**, full plan | PRs touching evidence-critical or CI paths | the whole PR suite: all parallel-safe files sharded, all serial capture-service files, Windows and macOS smoke |
| 3 | **Full Main Validation** (`main.yml`) | push to `main` | the complete suite on Ubuntu, Windows and macOS x Python 3.11 and 3.12, split over 16 parallel jobs (`full-suite.yml`) |
| 4 | **Release** (`release.yml`) | `v*` tag | the same `full-suite.yml` again from the tagged commit, with lint, types and the build alongside; publish waits for all of them |

None of these runs a real agent. **Live agent check** (`live-agents.yml`) does: it
gives the newest Claude Code small jobs and checks its Receipts, every night and
whenever somebody starts it. It spends real tokens, about one cent a run, and
needs the `CLAUDE_CODE_OAUTH_TOKEN` secret. See `evals/live_capture/README.md`.

`main` requires three checks before a merge: the job named **Fast PR Gate**,
**Openshard gate** (`openshard-gate.yml`, see `docs/merge-gate.md`), and
**Openshard merge check**, which the Openshard GitHub App posts.
The Fast PR Gate's summary tab shows which jobs ran, which were skipped by
the plan, and why.

## How the PR gate decides what to run

`scripts/ci/select_tests.py` runs first, on the runner's stock `python3`
(it is standard-library only, so no install sits on the critical path).
It diffs `base...head`, classifies every changed path, and emits a plan:

1. **Docs-only** (`*.md`, `docs/**`, LICENSE, images, dotfiles): nothing
   runs except the plan and the gate.
2. **Full**: any change under an evidence-critical prefix or to CI
   infrastructure runs the whole PR suite no matter how small the diff.
   Evidence-critical prefixes: `openshard/history/` (Receipt/Shard schema,
   hash, persistence), `openshard/adapters/` (all capture adapters, hooks,
   capture auth), `openshard/verification/`, `openshard/security/`,
   `openshard/safety/`, `openshard/sync/`, `openshard/telemetry/`,
   `openshard/mcp/`, `openshard/util/`, `openshard/native/sandbox_*`.
   CI infrastructure: `.github/`, `scripts/ci/`, `pyproject.toml`,
   `tests/conftest.py`, `tests/capture_fixtures.py`.
3. **Targeted** (everything else): the **invariant suite** always runs,
   plus every test module that transitively imports a changed module.
   The dependency graph comes from real `import` statements (including
   ones inside function bodies) and from dotted `"openshard.x.y"` string
   literals, so `patch("openshard.run.pipeline.foo")` counts. Test files
   that reference no repository module are always included. If more than
   60% of the parallel-safe files are affected anyway, the plan escalates
   to full.

Anything the classifier cannot map (package data such as `*.yml` or
`*.tcss` inside the package, a deleted module, an unknown top-level file,
a git diff that fails) runs the full suite. Unknown means "run
everything", never "run nothing".

The invariant suite is the floor for every non-docs PR: Shard/Receipt
schema, hash, identity and proof contracts, v0.4.4 receipt identity and
semantics, provenance, evidence filtering, verification contracts,
history amendment integrity, the JSONL store, path/secret/shell safety,
platform sync, how much work everyday commands do as a history grows
(counted, not timed), and the red-team Receipt honesty harness. The list lives in `INVARIANT_TEST_FILES` in the selector;
`python scripts/ci/select_tests.py check` (run in every lint job) fails if
any listed file stops existing, so a rename can never silently drop
coverage.

To see what a change would run and why:

```bash
python scripts/ci/select_tests.py explain openshard/tui/app.py
python scripts/ci/select_tests.py plan --base origin/main --head HEAD
```

## Job layout

```
Plan ─┬─ Lint + types                             ruff, mypy, selector self-check
      ├─ Tests (shard 1/N .. N/N)                 parallel-safe files, pytest-xdist
      ├─ Tests (capture services, serial 1/2, 2/2) real HTTP capture service; serial within each job, never Windows
      ├─ Tests (Windows smoke 1/2, 2/2)           curated platform-sensitive slice
      └─ Tests (macOS smoke)                      same slice + 2 capture-service files, serial
                                  └──────── Fast PR Gate                    a required check
```

* **Shards.** The parallel-safe test files are split into up to three shards
  of similar measured time (`scripts/ci/test_timings.json`, about 200 serial
  seconds per shard), so a full plan gets three and a small targeted one runs
  as a single job. Each shard runs `pytest -n auto` and prints
  `--durations=15`.
* **Capture-service tests** (`SERVICE_TEST_FILES`) spin up a real
  background capture service with threads, sockets and in one case a Node
  subprocess. Contention between many of them at once on one machine is
  where the observed Windows flakes came from. Each job runs its files
  strictly serially in a single pytest process; the nine files are spread
  over two such jobs, and separate runners are separate VMs, so nothing is
  shared between them. They are never mixed into a shard and never run on
  Windows in the PR gate. They still run, all of them and serially, on
  every OS x Python combination on main.
* **Windows smoke** (`WINDOWS_SMOKE_TEST_FILES`) covers the code paths
  that actually differ by platform: `util/home.py` and `util/git.py`,
  the JSONL store's atomic replace, hook path/CRLF handling, sandbox
  diff/apply, repo-map git calls, CLI entrypoints. It runs when the plan
  says the change can reach one of those files, as two jobs balanced on
  measured time.
* **macOS smoke** (`MACOS_SMOKE_TEST_FILES`, `MACOS_SERVICE_SMOKE_TEST_FILES`)
  runs the same platform slice on a Blacksmith macOS runner (Apple silicon) under
  xdist, then `tests/test_claude_capture_service.py` and
  `tests/test_v044_capture_auth.py` serially in the same job: those cover
  what differs on macOS in the capture service (the detached
  `start_new_session` spawn, the `fcntl` start lock, the loopback bind under
  BSD socket semantics, SIGTERM drain, the 0600 token file). It runs when
  the plan says the change can reach any of those files, and on every full
  plan. The full suite runs on macOS after merge.
* **Full suite on main** (`full-suite.yml`). `select_tests.py shard I/N --os X`
  deals every test file into exactly one of N slices (Windows 4, Ubuntu and
  macOS 2, for each Python version). Each job runs its parallel-safe files
  under xdist, then its capture-service files serially. The slices are balanced
  on `scripts/ci/test_timings.json`, seconds per file read off earlier runs; a
  stale entry only makes one job slower. A unit test pins that the slices
  together are the whole suite.
* **Dependencies** are installed with `uv` (`astral-sh/setup-uv` with its
  cache) into the interpreter from `actions/setup-python`.
* **Outside actions** are pinned to a full commit, with the version beside it
  (`tests/test_workflow_actions_pinned.py`). A tag or branch can be moved to
  different code after it was reviewed; a commit cannot. To update one, take the
  commit of the new release tag (`git ls-remote --tags https://github.com/<owner>/<action>`;
  the `^{}` line when there is one) and change the comment with it.
* **Runners.** Everything runs on GitHub's own machines, which are free for a
  public repository, except the macOS smoke job and the macOS slices of a
  release. Those run on Blacksmith (paid by the minute), because GitHub is
  often out of macOS machines: jobs wait for a long time or are cancelled.
  `main` stays on GitHub's, so its macOS slices can still be cancelled that
  way; re-run them, or start Full Main Validation by hand on `main` with
  `paid-macs` ticked, which puts only that run's macOS slices on Blacksmith.
* **Editing a PR's title or description** does not run the tests again. The
  edit waits for a run in progress, then `scripts/ci/reuse_run.py` looks up
  the previous run on the same commit: if every job in it was green, only the
  description is checked again and the gate links that run. If it failed, was
  cancelled, or the base branch changed, everything runs.
* **A job that never ran is not a pass.** When GitHub has no free runner it
  ends the job as `abandoned`, and the gate goes red. Re-run the failed jobs
  once a runner is free.
* A new push to a PR cancels the previous run. On `main` a validation that has
  started always finishes; while it runs only the newest push waits, and an
  older waiting push is shown as cancelled. A red run therefore covers every
  commit since the last run that finished.

## Python versions before a merge

The Linux test jobs of the Fast PR Gate run on Python 3.11, the oldest version
Openshard supports. The Receipt's test run below covers the whole suite on 3.12.
Lint, types and the Windows and macOS smoke jobs use 3.12.

## The Receipt's test run

`openshard-cloud-receipts.yml` runs the whole suite on each pushed commit, and
the Openshard gate waits for the Receipt it makes. On branches three jobs share
that run (`scripts/ci/suite_parts.py`). The capture job uses their results only
when together they ran every test file on that exact commit. Otherwise, and on
`main`, it runs the suite itself.

## Expected timings

Measured baseline (September 2026, runs 35922708973 through 36003345568):

| Run | Wall clock | Critical path |
|-----|-----------|---------------|
| docs-only PR | ~9 s | `changes` job |
| any code PR | 3:20 to 3:30 | one job: install 8 to 13 s, xdist subset 76 to 123 s, then serial service tests 47 to 55 s |
| push to main | ~17 min | full serial suite on Windows py3.12 (11 to 16 min); Ubuntu 4 to 5 min |

Lint + type check took 33 to 39 s and the Windows smoke job 90 s, both
off the critical path.

Measured on this change's own PR (run 36014470426, full tier, before the
service split and shard weights): 1:43 wall clock. Plan 8 s; Lint 28 s;
shards 44 / 67 / 74 s (xdist steps 33 / 57 / 60 s); capture services 84 s
in one job (69 s of tests); Windows smoke 76 s (uv install 13 s versus 30
to 42 s with pip; tests 43 s). Ubuntu installs dropped from 8 to 13 s to
1 to 3 s with the uv cache.

Expected per scenario (the full-tier row is measured, the others are
derived from it; each job prints `--durations=15` to refine them):

| Change | Tier | Jobs | Expected wall clock |
|--------|------|------|---------------------|
| docs-only (README, docs/**) | docs | Plan, Gate | 10 to 15 s |
| small isolated Python change (one test file, a leaf module) | targeted, 1 shard | Plan, Lint, 1 shard (invariants + affected), Gate | 45 to 60 s |
| normal Core feature (routing, TUI, scoring ...) | targeted, 2 shards, or full | Plan, Lint, 2 to 3 shards, 2 capture-service jobs, Windows smoke, Gate | 75 to 95 s |
| capture / verification / evidence-sensitive change | full | Plan, Lint, 3 shards, 2 capture-service jobs, Windows smoke, Gate | 85 to 100 s (measured 1:43 with one service job) |
| merge to main | Full Main Validation | Lint, 16 parallel jobs covering the whole suite | about 8 min once machines are free, set by the slowest Windows slice |
| release | Release | verify, then lint, build and the 16 suite jobs side by side, then publish | as a merge to main, plus about 1 min and the `pypi` approval |

Why a "normal Core" change often runs most of the suite: `openshard/cli/main.py`
imports nearly every module, and about 145 test modules import the CLI, so
the import graph honestly reports most tests as reachable from most product
modules. The gate is still fast because that work is sharded and the serial
service tests run alongside instead of after. Making selection sharper
means breaking up the CLI module's import hub, which is product work, not
CI work.

## What did not change

* Every test still runs before code ships: on every OS x Python
  combination after merge, and again before a release.
* The capture-service tests keep the serialisation they need; nothing
  about their execution order or isolation changed, they only moved to
  their own job.
* `release.yml` runs the same OS x Python matrix as `main.yml` (Ubuntu,
  Windows and macOS, the last on Blacksmith machines) before publishing.
