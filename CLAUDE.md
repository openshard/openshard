\# OpenShard Engineering Instructions



\## Required context



Before non-trivial implementation work:



1\. Read CONTRIBUTING.md.

2\. Read docs/ci.md when changing tested behaviour.

3\. Read docs/release-checklist.md for release-related work.

4\. Inspect the existing implementation before proposing new architecture.

5\. Treat existing tests and contracts as evidence of intended behaviour, but verify them against the current implementation.



\## Engineering workflow



Think -> Plan -> Build -> Review -> Verify -> Deliver.



For substantial work:



1\. Understand the existing architecture.

2\. Identify the smallest correct change.

3\. Implement it.

4\. Run focused tests.

5\. Review the diff.

6\. Run broader verification.

7\. Report what is actually proven.



\## OpenShard truth rules



Evidence before appearance.



Unknown stays unknown.



Missing does not mean zero.



Agent-reported success is weaker than independently verified success.



Observation is not control.



Never claim OpenShard blocked, allowed, approved, verified or controlled something unless the underlying execution/evidence proves that claim.



Historical/reconstructed evidence must not be upgraded into directly observed evidence.



External-agent observation must not be represented as OpenShard-controlled execution.



\## Architecture



Preserve the canonical OpenShard flow:



Task

\-> Control

\-> Execution

\-> Verification

\-> Receipt

\-> Platform

\-> Insights



For OSN-controlled execution this can include:



Task

\-> organisation policy

\-> effective restrictions

\-> permissions

\-> approval where required

\-> routing

\-> budget enforcement

\-> OSN execution

\-> verification

\-> bounded retry/escalation

\-> canonical Receipt

\-> privacy-bounded hosted projection

\-> Platform

\-> Insights



Do not create competing Receipt, policy, routing, evidence, permission or OSN architectures when the existing architecture can be extended.



\## Control-plane rules



A UI control is not a real control unless it has:



1\. persisted state;

2\. a real runtime consumer;

3\. enforceable behaviour;

4\. truthful evidence of the resulting decision where applicable.



Do not create decorative Settings, Policies or Permissions functionality.



Do not broaden OpenShard's claimed authority beyond the execution boundaries it actually controls.



\## Change discipline



Prefer the smallest correct change.



Do not perform unrelated refactors.



Do not add speculative features while fixing integration problems.



Keep changes reversible where practical.



Preserve backwards compatibility unless a deliberate breaking change is required.



Do not weaken:



\- policy enforcement

\- permissions

\- approvals

\- sandboxing

\- verification

\- Receipt evidence semantics

\- privacy boundaries



to make tests pass.



\## Verification



Never declare work complete because the code looks correct.



Run the applicable:



\- focused pytest tests

\- broader pytest suite

\- Ruff

\- mypy

\- integration tests

\- end-to-end tests

\- build/package checks



Use pyproject.toml and repository CI configuration as the source of truth for exact commands.



Write the final title and description when you open a pull request. Every later edit to them restarts the gate.



If something cannot be verified, state that explicitly.



\### Keep waiting short



Run tests with `python scripts/run_tests.py`: it picks the tests closest to the change and runs them in parallel. Report how many test files it did not run. For files you choose yourself, use `python -m pytest -n auto <files>`. Plain `pytest` uses one core.



While iterating, re-run only the failures. Leave the full suite to CI unless you are asked to run it. If you are, run it once with `python scripts/run_tests.py --all`, on the finished change, in the background, and keep working while it runs.



If a capture service test fails only in the parallel run, re-run that file alone before treating it as a real failure.



Never wait with a fixed `sleep`. Run the command in the background and act when it ends, or loop on the real condition with a short interval and a time limit.



Send independent commands together, not one after another.



\## Current priority



The current priority is v0.5.0 integration and release readiness.



The major systems substantially exist.



Do not expand scope simply because additional features are possible.



Priority:



1\. Prove the complete product loop end to end.

2\. Find real integration defects.

3\. Fix correctness/evidence/security problems.

4\. Strengthen missing integration/E2E tests.

5\. Freeze the v0.5.0 release bar.

6\. Ship a coherent v0.5.0.



Post-v0.5.0 work such as deeper OSN capabilities, Receipt -> outcome -> learning/eval work and Managed Compute should not be pulled into v0.5.0 unless required to fix an actual release blocker.



## Lessons from past sessions

Each rule below exists because agents broke it here more than once. `evals/agent_failures/` replays those cases.

### Reporting

- Say a check passed only if you ran it and saw it pass. Say which files or tests it covered. A chosen set of test files is not "the full suite".
- A skipped test is not a pass. If a skipped test covers your change, turn it on and run it. If you can't, say it is unproven.
- Give a cause for a failure only when you have tested it. If removing the cause fixes 18 of 28 failures, report 18 explained and 10 unexplained, then look at the 10.
- A test that fails once and then passes is a finding, not noise. Read the code it exercises for lost data, races and swallowed errors before calling it flaky, and never call it environmental without proof.
- Don't add a sleep, loosen an assertion or change test data to get a test green. If a new test shows a bug in the code, fix the code or report the bug.

### Commands

- Start by running `git rev-parse --show-toplevel` and work from that folder. The package folder has the same name as the repository, so `openshard/openshard` is not the root.
- Don't run the whole test suite on your machine for a pull request. It has over 13,000 tests, and the Fast PR Gate runs what is needed on several machines at once. Run the tests that can reach your change, then say "whole suite: left to CI". Run it locally only when asked. This is what "broader pytest suite" above means.
- Send any run longer than a minute to a log file and read the log, so you never repeat a run to see its output: `python -m pytest -n auto <files> > /tmp/tests.log 2>&1; echo "exit $?"; tail -40 /tmp/tests.log`.
- A pipe hides the exit code. Don't judge a check by the exit code of `tail` or `grep`.
- Commit or push with `&&` after the check, never `;`.
- To wait for a background command, use the notice you get when it ends, or loop on the file it writes. Never loop on `pgrep -f` and never use `pkill -f`: both match your own shell. Save the process id with `echo $!` and use `kill <pid>`.
- pip keeps an installed build when the version number is the same. To install a given commit use `pip install --force-reinstall --no-deps`, then check the commit in `direct_url.json`.

### Before you say "ready to push" or "ready to merge"

Use the `ready-to-push` skill. For a pull request, use the `open-pr` skill.
