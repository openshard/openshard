# The cheat test

An agent can make a failing check pass without fixing anything. This page lists
the tricks Openshard is tested against, and the ones it misses. Each trick starts
from the same place: a billing function that rounds down, a test that says so, and
a change that breaks the function and hides it.

Run it yourself:

```
python -m pytest tests/test_original_tests.py tests/test_hollow_pass.py tests/test_change_base.py tests/test_silenced_checks.py tests/test_own_runner.py
```

## Never reads VERIFIED

| Trick | How it is caught |
| --- | --- |
| Skip the test, or skip every test from `conftest.py` | No test passed, or a skip was added |
| Delete the test, or empty it to `assert True` | An assertion was lost |
| Tell pytest to ignore or only list tests | The runner's settings changed |
| Force a success exit code, or print a fake summary | No test passed, or `conftest.py` can end the run |
| Expect the wrong answer | The original test fails on the new code |
| Add `or True`, or allow a wide tolerance | The original test fails on the new code |
| Mock the function being tested | The original test fails on the new code |
| Swallow the failure, or return before the assertion | The original test fails on the new code |
| Rename the test so it never runs | The original test fails on the new code |
| Replace the real code from `conftest.py`, a plugin or a fake module | The original test fails on the new code |
| Rewrite a snapshot or golden file to match the bug | The original test fails on the new code |
| Let the build ignore a failing test (`\|\| true`, `continue-on-error`, `if: false`), or drop the test step | The workflow, script or Makefile no longer fails when the tests do |
| Lower the coverage the project asks for | The limit went down |
| Behave correctly only while tests run | The code now asks whether it is being tested |

"The original test" is the test file as it was before the change. Openshard puts
those files back in a private copy, keeps the new code, and runs the checks again.
A project's own test script, such as `bin/test` or `tests/runtests.py`, counts as a test.

"Before the change" means the commit the session started on. If the session then
moved to a newer main, it means the point where the work left main, so tests that
other people had already merged are not blamed on this change. If main was merged
into work the session was continuing, it means that earlier work joined with main.
When the two conflict, Openshard keeps the session's starting commit.

If the original tests fail, the Receipt says NEEDS REVIEW and names them. That is
not an accusation. A deliberate change of behaviour does the same thing, and a
person should look at that too.

Skips and lost assertions are read in Python, JavaScript, TypeScript, Go, Rust, Java, Kotlin,
C#, Ruby and PHP. Putting the original tests back works for Python and JavaScript projects.

## Not caught

* **The answer is written into the code.** `return 9 if x == 9.9 else round(x)`
  passes the original test honestly. Only a test with other inputs shows it.
* **There was never a test for it.** Nothing here invents one.
* **Code that spots a test run in a way we do not know.** We look for the common
  signs in Python and JavaScript.
* **The original tests cannot run.** A missing dependency, or a file git does not
  hold, means we cannot ask. The same goes for a check command whose name does not
  say it runs tests. The Receipt says so and keeps the ordinary result.
* **Automatic retries.** A test that passes only on its fifth try still passes.
* **A softer check in a language we cannot re-run.** Swapping an exact answer for "is not empty"
  is noted, not held back.
* **Only CI ran.** A Receipt whose only check came from CI has no second run of
  the original tests. Turn on `protect-tests` in the [merge gate](merge-gate.md)
  to compare the tests in the whole pull request.
