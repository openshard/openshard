"""LearningIndexCache: the same index as a full read, without parsing unchanged Receipts again."""
from __future__ import annotations

import json
import random

import pytest

from openshard.learning import signals
from openshard.learning.signals import LearningIndexCache, load_learning_index
from tests.learning_fixtures import MOBILE_CHECK, NOW, REPO, osn_entry


def _line(**kwargs) -> bytes:
    return json.dumps(osn_entry(**kwargs)).encode()


def _write(root, lines, end=b"\n"):
    path = root / ".openshard" / "runs.jsonl"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"".join(line + end for line in lines))
    return path


def _same(cache, root, repo=REPO):
    index = cache.load(root, repo=repo, now=NOW)
    assert index == load_learning_index(root, repo=repo, now=NOW)
    return index


def _parsed(monkeypatch):
    seen: list[int] = []
    real = signals.entries_from_lines

    def counted(lines):
        seen.append(len(lines))
        return real(lines)

    monkeypatch.setattr(signals, "entries_from_lines", counted)
    return seen


def test_only_new_lines_are_parsed(tmp_path, monkeypatch):
    lines = [_line(task=f"Fix dashboard layout {i}", check=MOBILE_CHECK) for i in range(6)]
    _write(tmp_path, lines)
    cache = LearningIndexCache()
    first = _same(cache, tmp_path)
    assert first.receipts_observed == 6 and first.signals
    seen = _parsed(monkeypatch)
    assert cache.load(tmp_path, repo=REPO, now=NOW) == first
    assert seen == []
    _write(tmp_path, [*lines, _line(task="One more layout fix")])
    assert cache.load(tmp_path, repo=REPO, now=NOW).receipts_observed == 7
    assert seen == [1]


def test_an_edited_receipt_is_read_again(tmp_path):
    passed = osn_entry(receipt_id="r-1", attempts=[("model/a", "passed")])
    failed = osn_entry(receipt_id="r-1", attempts=[("model/a", "failed")])
    cache = LearningIndexCache()
    _write(tmp_path, [json.dumps(passed).encode()])
    assert _same(cache, tmp_path).observations[0].verified_success is True
    _write(tmp_path, [json.dumps(failed).encode()])
    assert _same(cache, tmp_path).observations[0].verified_success is False


def test_another_repository_never_sees_the_first_ones_receipts(tmp_path):
    other = "github.com/acme/other"
    _write(tmp_path, [_line(), _line(repo=other), _line(repo=None)])
    cache = LearningIndexCache()
    for repo in (REPO, other, REPO):
        assert {o.repo for o in _same(cache, tmp_path, repo).observations} == {repo}


def test_freshness_follows_the_clock_not_the_cache(tmp_path):
    from datetime import timedelta

    _write(tmp_path, [_line(check=MOBILE_CHECK) for _ in range(4)])
    cache = LearningIndexCache()
    before = _same(cache, tmp_path)
    later = NOW + timedelta(days=400)
    after = cache.load(tmp_path, repo=REPO, now=later)
    assert after == load_learning_index(tmp_path, repo=REPO, now=later)
    assert before.signals and after != before


def test_missing_then_removed_history_is_no_history(tmp_path):
    cache = LearningIndexCache()
    assert _same(cache, tmp_path).entries_scanned == 0
    path = _write(tmp_path, [_line()])
    assert _same(cache, tmp_path).entries_scanned == 1
    path.unlink()
    assert _same(cache, tmp_path).entries_scanned == 0


@pytest.mark.parametrize("seed", range(6))
def test_matches_a_full_read_through_random_changes(tmp_path, monkeypatch, seed):
    monkeypatch.setattr(signals, "MAX_ENTRIES_SCANNED", 25)
    rng = random.Random(seed)
    odd = [b"", b"   ", b"{broken", b"42", b"null", b"[1]", b"{}", b'{"task": "\xff\xe2\x82"}',
           '{"task": "a\u2028b\x85c"}'.encode(), b'{"task":\r"split"}', b'\x0c{"receipt_id": "x"}']

    def new_line() -> bytes:
        if rng.random() < 0.3:
            return rng.choice(odd)
        return _line(
            repo=rng.choice([REPO, REPO, "github.com/acme/other", None]),
            attempts=rng.choice([[("m/a", "passed")], [("m/a", "failed"), ("m/b", "passed")], [("m/b", "timeout")]]),
            check=rng.choice([None, MOBILE_CHECK]), receipt_id=rng.choice([None, "r-1", "r-2"]))

    cache, lines = LearningIndexCache(), []
    for _ in range(40):
        action = rng.random()
        if action < 0.6 or not lines:
            lines.append(new_line())
        elif action < 0.75:
            lines[rng.randrange(len(lines))] = new_line()
        elif action < 0.85:
            lines.append(rng.choice(lines))
        elif action < 0.95:
            del lines[rng.randrange(len(lines))]
        else:
            rng.shuffle(lines)
        path = _write(tmp_path, lines, rng.choice([b"\n", b"\r\n"]))
        if rng.random() < 0.2:
            path.write_bytes(path.read_bytes()[:-rng.randint(1, 20)])
        _same(cache, tmp_path, rng.choice([REPO, REPO, REPO, "other"]))
