"""Lookups whose cost must grow with the input, not with its square."""

from __future__ import annotations

import random

from openshard.history import query
from openshard.verification import change_checks


def _paths_by_whole_scan(task: str) -> list[str]:
    tokens = (m.group(0).strip(".,;:()[]{}'\"") for m in query._PATH_RE.finditer(task))
    return list(dict.fromkeys(t for t in tokens if t))


def test_path_mentions_are_those_of_one_scan_of_the_whole_text() -> None:
    rng, found = random.Random(3), 0
    pieces = ["a", "B", ".", "/", "\\", "-", "_", "1", " ", "\n", ".py", ".md", "\u00e9", "\u017f", "\u212a", "(", ")",
              ",", "'", "src/", "foo.py", "..", "../", ".c", ".tsx"]
    for _ in range(20_000):
        text = "".join(rng.choice(pieces) for _ in range(rng.randrange(16)))
        got = query._extract_path_mentions(text)
        assert got == _paths_by_whole_scan(text), text
        found += bool(got)
    assert found > 2_000


def test_a_long_token_that_holds_no_path_is_never_searched_for_one(monkeypatch) -> None:
    searched: list[str] = []

    class Spy:
        def finditer(self, text: str, start: int, end: int):
            searched.append(text[start:end])
            return iter(())

    monkeypatch.setattr(query, "_PATH_RE", Spy())
    query._extract_path_mentions("fix " + "deadbeef" * 20_000 + " in src/app.py please")
    assert searched == ["src/app.py"]


def _related_by_every_pair(stems: set[str], tests: list[str]) -> list[str]:
    def names(test: str) -> bool:
        body = change_checks.tested_name(test)
        return any(body == stem or body.startswith(stem + "_") for stem in stems)

    return [t for t in tests if change_checks.is_python_test(t) and names(t)]


def test_related_tests_are_those_of_comparing_every_pair() -> None:
    rng, found = random.Random(4), 0

    def word() -> str:
        return "".join(rng.choice(["a", "b", "_", "\u00e9", "test", ".", "1", "A"]) for _ in range(rng.randrange(1, 7)))

    for _ in range(10_000):
        stems = {word() for _ in range(rng.randrange(6))}
        tests = []
        for _ in range(6):
            name = rng.choice([word(), rng.choice(sorted(stems) or ["z"]) + rng.choice(["", "_", "_x", "x"])])
            tests.append(rng.choice(["tests/", "", "x/"]) + rng.choice(["test_{}.py", "{}_test.py", "{}.py"]).format(name))
        got = change_checks._related_tests(stems, tests)
        assert got == _related_by_every_pair(stems, tests), (stems, tests)
        found += bool(got)
    assert found > 2_000


def test_related_tests_never_go_through_the_changed_modules() -> None:
    class Stems(set):
        def __iter__(self):
            raise AssertionError("compared a test with every changed module")

    assert change_checks._related_tests(Stems({"app"}), ["tests/test_app_start.py", "tests/test_other.py"]) == [
        "tests/test_app_start.py"]
