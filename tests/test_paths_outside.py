"""``paths_outside`` lists what a filtered ``rglob`` lists, and never opens a skipped folder."""

from __future__ import annotations

import os
import random
import sys
from pathlib import Path

import pytest

from openshard.analysis.repo_map import _walk_repo_map
from openshard.util import walk
from openshard.util.walk import paths_outside

SKIP = frozenset({"node_modules", ".git", "build"})
NAMES = ("src", "node_modules", "build", "lib", ".git", "a", "auth.py", "b.txt", ".hidden")


def _grow(rng: random.Random, folder: Path, depth: int) -> None:
    for name in rng.sample(NAMES, rng.randrange(1, len(NAMES))):
        path = folder / name
        if "." in name[1:] or depth == 0 or rng.random() < 0.3:
            path.write_text("x", encoding="utf-8")
        else:
            path.mkdir()
            _grow(rng, path, depth - 1)


@pytest.mark.parametrize("seed", range(25))
def test_it_lists_what_a_filtered_rglob_lists(tmp_path, seed):
    _grow(random.Random(seed), tmp_path, 3)
    every = [(p, p.relative_to(tmp_path).parts) for p in tmp_path.rglob("*")]
    assert sorted(paths_outside(tmp_path, SKIP)) == sorted(p for p, parts in every if SKIP.isdisjoint(parts))
    assert sorted(paths_outside(tmp_path, SKIP, top_only=True)) == sorted(
        p for p, parts in every if parts[0] not in SKIP)
    if sys.version_info[:2] == (3, 12):  # each Python version's rglob has its own order
        assert list(paths_outside(tmp_path, SKIP)) == [p for p, parts in every if SKIP.isdisjoint(parts)]


def test_a_folder_is_listed_before_anything_deeper(tmp_path):
    for name in ("a", "b"):
        (tmp_path / name / "deep").mkdir(parents=True)
        (tmp_path / name / "deep" / "f.py").write_text("x", encoding="utf-8")
    depths = [len(p.relative_to(tmp_path).parts) for p in paths_outside(tmp_path, SKIP)]
    assert depths == [1, 1, 2, 2, 3, 3]


def test_linked_folders_are_listed_but_not_entered(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "f.py").write_text("x", encoding="utf-8")
    try:
        (tmp_path / "link").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("this system does not allow links")
    found = {p.relative_to(tmp_path).as_posix() for p in paths_outside(tmp_path, SKIP)}
    assert found == {"real", "real/f.py", "link"}


def test_a_missing_folder_lists_nothing(tmp_path):
    assert list(paths_outside(tmp_path / "gone", SKIP)) == []


def test_the_repo_map_never_opens_node_modules(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "auth.py").write_text("x", encoding="utf-8")
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "auth.js").write_text("x", encoding="utf-8")
    opened: list[str] = []
    scandir = os.scandir

    def watched(folder):
        opened.append(Path(folder).name)
        return scandir(folder)

    monkeypatch.setattr(walk.os, "scandir", watched)
    assert "auth.py" in str(_walk_repo_map(tmp_path))
    assert "src" in opened
    assert "node_modules" not in opened
