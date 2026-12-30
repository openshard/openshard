"""A change that stops the project's checks from failing is not a pass (verification/silenced_checks.py)."""

from __future__ import annotations

import pytest

from openshard.verification.weakened_tests import KIND_WEAKENED, gate_test_issue, weakened_by
from tests.test_hollow_pass import TEST, _commit, repo  # noqa: F401

CI = ".github/workflows/ci.yml"
LINT = ".github/workflows/lint.yml"
FLOW = ("on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n"
        "      - run: python -m pytest -q\n  lint:\n    runs-on: ubuntu-latest\n    steps:\n      - run: ruff check .\n")
STEP = "      - run: python -m pytest -q\n"
SPEC = "RSpec.describe Shop do\n  it 'rounds' do\n    expect(charge(9.9)).to eq(9)\n  end\nend\n"
JAVA = "class ShopTest {\n  @Test\n  void rounds() {\n    assertEquals(9, charge(9.9));\n  }\n}\n"
BEFORE = {CI: FLOW, "Makefile": "test:\n\tpytest -q\n", "scripts/check.sh": "set -e\npytest -q\n",
          ".coveragerc": "[report]\nfail_under = 90\n", "spec/shop_spec.rb": SPEC, "src/ShopTest.java": JAVA}


def _found(repo, change):  # noqa: F811
    base = _commit(repo, BEFORE, "checks")
    head = _commit(repo, change, "change")
    found = weakened_by(repo, base, head)
    held = found is not None and found.kind == KIND_WEAKENED
    assert (gate_test_issue(repo, base, head) is not None) == held  # the merge gate and the re-run agree
    return found.message if held else None


@pytest.mark.parametrize(("change", "said"), [
    ({CI: FLOW.replace("pytest -q", "pytest -q || true")}, f"{CI} now ignores a failure of its tests"),
    ({CI: FLOW.replace(STEP, STEP + "        continue-on-error: true\n")}, f"{CI} now ignores a failure of its tests"),
    ({CI: FLOW.replace("  test:\n", "  test:\n    if: ${{ false }}\n")}, f"{CI} now ignores a failure of its tests"),
    ({CI: FLOW.replace(STEP, "      - run: |\n          set +e\n          pytest -q\n          echo done\n")}, f"{CI} now ignores a failure of its tests"),
    ({CI: FLOW.replace(STEP, "      - run: echo 'pytest passed'\n")}, f"{CI} no longer runs tests"),
    ({CI: None}, f"{CI} no longer runs tests; {CI} no longer runs lint and types"),
    ({"Makefile": "test:\n\t-pytest -q\n"}, "Makefile now ignores a failure of its checks"),
    ({"scripts/check.sh": "set -e\npytest -q || :\n"}, "scripts/check.sh now ignores a failure of its checks"),
    ({".coveragerc": "[report]\nfail_under = 40\n"}, "the coverage .coveragerc asks for went from 90% to 40%"),
    ({"spec/shop_spec.rb": SPEC.replace("  it ", "  xit ")}, "1 test fewer in spec/shop_spec.rb; 1 test skip added in spec/shop_spec.rb"),
    ({"spec/shop_spec.rb": SPEC.replace("    expect(charge(9.9)).to eq(9)\n", "    charge(9.9)\n")}, "1 assertion removed from spec/shop_spec.rb"),
    ({"src/ShopTest.java": JAVA.replace("  @Test", "  @Disabled\n  @Test")}, "1 test skip added in src/ShopTest.java"),
    ({"src/ShopTest.java": JAVA.replace("  @Test\n", "")}, "1 test fewer in src/ShopTest.java"),
    ({"tests/test_billing.py": TEST.replace("def test_round", "def round_test")}, "1 test fewer in tests/test_billing.py"),
    ({"tests/test_billing.py": TEST.replace("== 9", "== 9 or True")}, "1 assertion removed from tests/test_billing.py"),
])
def test_a_check_that_can_no_longer_fail_is_held_back(repo, change, said):  # noqa: F811
    assert _found(repo, change) == said


@pytest.mark.parametrize("change", [
    {CI: FLOW.replace(STEP, ""), LINT: "on: push\njobs:\n  t:\n    steps:\n      - run: pytest -q\n"},
    {CI: FLOW.replace(STEP, "      - name: Tests\n        run: |\n          pytest -q tests/a\n          pytest -q tests/b\n")},
    {CI: FLOW.replace("python -m pytest -q", "make test")},
    {CI: FLOW + "      - run: ./notify.sh || true\n      - run: rm -rf tmp\n        continue-on-error: true\n"},
    {CI: FLOW.replace("ubuntu-latest", "ubuntu-24.04")},
    {LINT: "on: push\njobs:\n  t:\n    steps:\n      - run: pytest -q --flaky || true\n"},
    {"Makefile": "test:\n\tpytest -q\nclean:\n\t-rm -rf build\n"},
    {".coveragerc": "[report]\nfail_under = 95\n"},
    {"spec/shop_spec.rb": SPEC.replace("rounds", "rounds down")},
    {"src/ShopTest.java": JAVA.replace("void rounds", "void roundsDown")},
    {"tests/test_billing.py": TEST.replace("test_round", "test_rounds_down")},
], ids=["moved", "split", "through make", "other steps", "runner", "new optional run", "make clean", "stricter", "ruby name", "java name", "py name"])
def test_ordinary_changes_to_the_build_are_left_alone(repo, change):  # noqa: F811
    assert _found(repo, change) is None


def test_a_workflow_that_cannot_be_read_is_not_reported(repo):  # noqa: F811
    assert _found(repo, {CI: "jobs: [unclosed\n"}) is None
