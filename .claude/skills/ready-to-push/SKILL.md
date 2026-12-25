---
name: ready-to-push
description: Use before saying a code change is done, ready to push, ready to merge or ready to release. Runs the checks CI will run on it.
---

# Ready to push

1. Read the commands in `.github/workflows/`. CI is the list of required checks. A checklist or another document may leave some out.
2. Run ruff, mypy on the whole package, and the tests chosen in step 3. Leave the whole suite to CI and say so.
3. Pick the tests by what can break, not only the ones you wrote:
   - In Openshard, `python scripts/ci/select_tests.py explain <changed files>` lists them. If it answers "full", don't run everything: run the test files that import or name what you changed (`git grep -l <name> tests`). Always include `tests/test_code_health_ratchet.py`. It fails when a file or function grows past its size budget. Move code into another module to fit. Don't raise the budget.
   - Search for the old text, name or value you changed, in the code, the docs and the tests: `git grep -n -i "<old value>"`. Run the tests that mention it.
   - If you change who or what is allowed in, run the existing tests that check refusals.
4. If the change adds or renames a field sent to another system, validate a real payload against the pinned schema in `tests/fixtures/platform/`. The Platform refuses unknown fields and loses the whole Receipt. Say in your report that the Platform must accept the field first.
5. Set the environment variables CI sets, so tests that are skipped locally run too.

Report each check with its result. List anything you did not run as "not run".
