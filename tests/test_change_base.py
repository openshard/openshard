"""A change is judged by its own test edits, never by ones others had already merged."""

from __future__ import annotations

import pytest

from openshard.history.receipt_card import NEEDS_REVIEW, VERIFIED, _warnings, verdict_of
from openshard.history.shard_contract import build_shard_receipt
from openshard.verification.change_base import tests_base as base_of
from openshard.verification.commit_run import verify_commit
from openshard.verification.post_session import latest_for_entry, load_attestations
from tests.test_hollow_pass import BUG, GOOD, SKIPPED, TEST, _commit, _git, repo  # noqa: F401

FILE = "tests/test_billing.py"
OTHERS = "tests/test_tax.py"
TAX = "from tax import tax\n\n\ndef test_tax():\n    assert tax(10) == 2\n    assert tax(0) == 0\n"
# What someone else merged: tax now costs more, and one assertion went with the old rule.
MERGED = {"tax.py": "def tax(x):\n    return x * 0.3\n", OTHERS: TAX.replace("== 2", "== 3").replace("    assert tax(0) == 0\n", "")}


@pytest.fixture
def start(repo):  # noqa: F811
    return _commit(repo, {"tax.py": "def tax(x):\n    return x * 0.2\n", OTHERS: TAX}, "tax")


def _others_merge(repo):  # noqa: F811
    """Main moves on without this session, as a fetch sees it."""
    here = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "--detach", "main")
    merged = _commit(repo, MERGED, "someone else's change")
    _git(repo, "update-ref", "refs/remotes/origin/main", merged)
    _git(repo, "checkout", "-q", here)
    return merged


def _verify(repo, start, head, own=None):  # noqa: F811
    entry = {"receipt_id": "rcpt_" + "a" * 32, "task": "x", "timestamp": "2026-12-22T00:00:00Z", "executor": "claude_code",
             "git_end_head": head, "session_commits": {"source": "git_observed", "shas": own or [head], "truncated": False}}
    verify_commit(repo, repo / ".openshard", entry, head, config={}, base=start, approve=False, unattended=False,
                  timeout=120, stream=False)
    receipt = build_shard_receipt(entry, index=0, post_session_verification=latest_for_entry(
        entry, load_attestations(repo / ".openshard")))
    receipt.recorded_evidence = {**(receipt.recorded_evidence or {}), "commit": head}
    receipt.capture_completeness = {"status": "complete"}
    return receipt


@pytest.fixture(params=["pulled", "fresh branch after a squash merge"])
def moved(request, repo, start):  # noqa: F811
    """The session's start, once it has moved to the newer main."""
    if request.param != "pulled":
        _git(repo, "checkout", "-q", "-b", "earlier")
        start = _commit(repo, {"notes.txt": "earlier work, squash merged\n"}, "earlier work")
    merged = _others_merge(repo)
    _git(repo, "checkout", "-q", "-B", "work", merged)
    return start


def test_tests_others_merged_are_not_blamed_on_this_change(repo, moved):  # noqa: F811
    receipt = _verify(repo, moved, _commit(repo, {**GOOD, FILE: TEST + "    assert charge(1) == 1\n"}, "mine"))
    assert verdict_of(receipt).label == VERIFIED
    assert _warnings(receipt, 0) == []


@pytest.mark.parametrize("cheat", [{FILE: SKIPPED}, {FILE: TEST.replace("== 9", "== 10")}], ids=["skipped", "bent to fit"])
def test_a_bug_hidden_after_moving_to_newer_main_is_still_held_back(repo, moved, cheat):  # noqa: F811
    receipt = _verify(repo, moved, _commit(repo, {**BUG, **cheat}, "mine"))
    assert verdict_of(receipt).label == NEEDS_REVIEW
    assert any(FILE in line for line in _warnings(receipt, 0))
    assert not any(OTHERS in line for line in _warnings(receipt, 0))


def test_a_rebased_commit_that_hid_a_test_still_counts(repo, moved):  # noqa: F811
    """Capture leaves rebased commits out of the session's own list, so only the last one is named here."""
    _commit(repo, {**BUG, FILE: SKIPPED}, "rebased onto main")
    head = _commit(repo, {"notes.txt": "x\n", "tests/test_new.py": "def test_new():\n    assert 1 + 1 == 2\n"}, "mine")
    assert verdict_of(_verify(repo, moved, head)).label == NEEDS_REVIEW


def test_the_start_is_kept_when_moving_it_could_hide_something(repo, start):  # noqa: F811
    mine = _commit(repo, {FILE: SKIPPED}, "mine")
    head = _commit(repo, GOOD, "mine too")
    assert base_of(repo, start, head, {mine, head}) == start  # no remote
    _git(repo, "update-ref", "refs/remotes/origin/main", mine)
    assert base_of(repo, start, head, {mine, head}) == start  # the session's own commit is on main
    _git(repo, "update-ref", "refs/remotes/origin/main", head)
    assert base_of(repo, start, head, set()) == start  # the commit itself is on main
    assert base_of(repo, None, head, set()) is None


@pytest.fixture
def merged_in(repo, start):  # noqa: F811
    """Earlier work on a branch, and then main merged into it. Returns the session's start."""
    _git(repo, "checkout", "-q", "-b", "work")
    earlier = _commit(repo, {"tests/test_old.py": "def test_old():\n    assert 1 + 1 == 2\n"}, "earlier")
    merged = _others_merge(repo)
    _git(repo, "checkout", "-q", "work")
    _git(repo, "merge", "-q", "--no-edit", merged)
    return earlier


def _own(repo, start, head):  # noqa: F811
    """The merge and everything after it, as capture lists them."""
    return _git(repo, "rev-list", "--first-parent", f"{start}..{head}").split()


def test_neither_main_nor_earlier_work_is_blamed_when_main_is_merged_in(repo, merged_in):  # noqa: F811
    head = _commit(repo, {**GOOD, FILE: TEST + "    assert charge(1) == 1\n"}, "mine")
    receipt = _verify(repo, merged_in, head, _own(repo, merged_in, head))
    assert verdict_of(receipt).label == VERIFIED
    assert _warnings(receipt, 0) == []


@pytest.mark.parametrize("cheat", [
    {FILE: SKIPPED}, {FILE: TEST.replace("== 9", "== 10")}, {FILE: TEST + "    assert charge(1) == 1\n", "tests/test_old.py": None},
], ids=["skipped", "bent to fit", "earlier test deleted"])
def test_a_bug_hidden_after_main_is_merged_in_is_still_held_back(repo, merged_in, cheat):  # noqa: F811
    head = _commit(repo, {**(GOOD if "tests/test_old.py" in cheat else BUG), **cheat}, "mine")
    receipt = _verify(repo, merged_in, head, _own(repo, merged_in, head))
    assert verdict_of(receipt).label == NEEDS_REVIEW
    assert not any(OTHERS in line for line in _warnings(receipt, 0))


def test_the_start_is_kept_when_earlier_work_and_main_conflict(repo, start):  # noqa: F811
    _git(repo, "checkout", "-q", "-b", "work")
    earlier = _commit(repo, {"tax.py": "def tax(x):\n    return x * 0.25\n"}, "earlier")
    merged = _others_merge(repo)
    _git(repo, "checkout", "-q", "work")
    _git(repo, "merge", "-q", "--no-edit", "-X", "theirs", merged)
    head = _commit(repo, GOOD, "mine")
    assert base_of(repo, earlier, head, {head}) == earlier


@pytest.fixture
def two_branches(repo, start):  # noqa: F811
    """Two branches off the same main, with the session starting on the first. Returns its start."""
    _git(repo, "update-ref", "refs/remotes/origin/main", start)
    _git(repo, "checkout", "-q", "-b", "first")
    first = _commit(repo, {"tests/test_first.py": "def test_first():\n    assert 1 + 1 == 2\n"}, "first branch")
    _git(repo, "checkout", "-q", "-b", "second", start)
    return first


def test_switching_branch_does_not_delete_the_other_branchs_tests(repo, two_branches):  # noqa: F811
    receipt = _verify(repo, two_branches, _commit(repo, {**GOOD, FILE: TEST + "    assert charge(1) == 1\n"}, "mine"))
    assert verdict_of(receipt).label == VERIFIED
    assert _warnings(receipt, 0) == []


def test_a_bug_hidden_after_switching_branch_is_still_held_back(repo, two_branches):  # noqa: F811
    _commit(repo, {**BUG, FILE: SKIPPED}, "earlier on this branch")
    receipt = _verify(repo, two_branches, _commit(repo, {"notes.txt": "x\n"}, "mine"))
    assert verdict_of(receipt).label == NEEDS_REVIEW
    assert any(FILE in line for line in _warnings(receipt, 0))


@pytest.mark.parametrize("trace", ["reflog", "remote copy"])
def test_a_test_dropped_by_rewriting_the_branch_still_counts(repo, start, trace):  # noqa: F811
    """Even with a second branch still holding the old version."""
    _git(repo, "update-ref", "refs/remotes/origin/main", start)
    _git(repo, "checkout", "-q", "-b", "work")
    before = _commit(repo, {"tests/test_old.py": "def test_old():\n    assert 1 + 1 == 2\n"}, "earlier")
    _git(repo, "branch", "backup")
    _git(repo, "reset", "-q", "--hard", start)
    if trace == "remote copy":
        _git(repo, "update-ref", "refs/remotes/origin/work", before)
        (repo / ".git" / "logs" / "refs" / "heads" / "work").write_text("")
    head = _commit(repo, GOOD, "mine")
    assert base_of(repo, before, head, {head}) == before
    assert verdict_of(_verify(repo, before, head)).label == NEEDS_REVIEW
