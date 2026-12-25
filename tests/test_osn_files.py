"""File listing and search for OSN runs: the same answers as walking with ``Path`` objects, without the cost."""

from __future__ import annotations

import os
import random
import sys
from pathlib import Path

import pytest

from openshard.cli.osn_cmd import _count_repo_files
from openshard.native import tools
from openshard.osn import files, repo_map
from openshard.osn.loop import _list_files

# Every separator str.splitlines() knows, and letters whose lower case is longer or depends on their neighbours.
SEPARATORS = ["\n", "\r", "\r\n", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
PIECES = [*SEPARATORS, "K", "\u212a", "İ", "Σ", "ΑΣ", "ß", "foo", "FOO", " ", "é", "x"]


def _by_path_objects(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def _search_every_line(root: Path, query: str, max_matches: int) -> tuple[str, dict]:
    matches: list[str] = []
    truncated = False
    skipped = tools._IGNORE_SUFFIXES | tools._BINARY_SUFFIXES
    for dirpath, dirnames, filenames in os.walk(root.resolve()):
        dirnames[:] = [d for d in dirnames if d not in tools._IGNORE_DIRS]
        for name in filenames:
            if Path(name).suffix in skipped:
                continue
            full = Path(dirpath) / name
            try:
                text = full.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for number, line in enumerate(text.splitlines(), start=1):
                if query.strip().lower() in line.lower():
                    matches.append(f"{full.relative_to(root.resolve())}:{number}:{line.rstrip()}")
                    if len(matches) >= max_matches:
                        truncated = True
                        break
            if truncated:
                break
    return tools.compact_tool_result("\n".join(matches)), {"matches": len(matches), "truncated": truncated}


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    rng = random.Random(7)
    folders = ["", "a", "a/b", "c d", ".git/objects", "node_modules/x", "a/venv", "__pycache__", "vendor", "empty"]
    for folder in folders:
        (root / folder).mkdir(parents=True, exist_ok=True)
    names = ["f{}.py", ".h{}", "x{}.pyc", "i{}.png", "I{}.PNG", "n{}.tar.gz", "u{}é.txt"]
    tails = [b"", b"\xff\xfe foo", b"\x00", b"\r\nfoo \t"]
    for i in range(160):
        text = "".join(rng.choice(PIECES) for _ in range(20)).encode() + rng.choice(tails)
        (root / rng.choice(folders[:-1]) / rng.choice(names).format(i)).write_bytes(text)
    (root / ".pyc").write_text("foo")
    (root / "a" / ".git").write_text("gitdir: elsewhere foo")  # a worktree's .git is a file
    return root


def _add_links(root: Path) -> None:
    target = next(p for p in sorted((root / "a").iterdir()) if p.is_file())
    try:
        (root / "to_file.py").symlink_to(target)
        (root / "to_folder").symlink_to("a/b", target_is_directory=True)
        (root / "a" / "b" / "up").symlink_to(root / "a", target_is_directory=True)
        (root / "broken").symlink_to("nowhere")
        (root / "loop").symlink_to("loop")
    except OSError:
        pytest.skip("this machine cannot make links")


@pytest.mark.parametrize("links", [False, True])
def test_listing_and_counting_match_rglob(tree: Path, links: bool) -> None:
    if links:
        _add_links(tree)
    expected = _by_path_objects(tree)
    assert len(expected) > 100
    assert _list_files(tree) == expected
    ignored = {".git", ".openshard", "__pycache__", ".venv", "venv", "node_modules", ".pytest_cache"}
    counted = [f for f in expected if ignored.isdisjoint(f.split("/"))]
    assert 5 < len(counted) < len(expected)
    assert _count_repo_files(tree, cap=10_000) == len(counted)
    assert _count_repo_files(tree, cap=5) == 5
    assert _list_files(tree / "missing") == []
    assert _count_repo_files(tree / "missing") == 0


@pytest.mark.parametrize("links", [False, True])
def test_list_files_tool_matches_path_objects(tree: Path, links: bool) -> None:
    if links:
        _add_links(tree)
    for subdir in (".", "a", "a/b", "c d", "missing"):
        base = tree.resolve() / subdir
        expected = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in tools._IGNORE_DIRS]
            expected += [str((Path(dirpath) / f).relative_to(tree.resolve()))
                         for f in filenames if Path(f).suffix != ".pyc"]
        result = tools._exec_list_files(tree, subdir)
        assert result.ok and result.output == "\n".join(sorted(expected)), subdir
    if links:
        assert not tools._exec_list_files(tree, "to_folder").ok
    assert not tools._exec_list_files(tree, "../x").ok


@pytest.mark.parametrize("links", [False, True])
def test_search_matches_checking_every_line(tree: Path, links: bool) -> None:
    if links:
        _add_links(tree)
    found = 0
    for query in ["foo", " FOO ", "k", "\u212a", "i", "i\u0307", "İ", "σ", "ς", "ας", "Σ", "ß", "é", "foo foo",
                  "foo\nfoo", "foo\r\nk", "\u2028foo", "\ufffd", "\ud800", "zzz"]:
        for max_matches in (1, 3, 50, 10_000):
            result = tools._exec_search_repo(tree, query, max_matches=max_matches)
            assert (result.output, result.metadata) == _search_every_line(tree, query, max_matches), (query, max_matches)
            found += result.metadata["matches"]
    assert found


def test_no_line_separator_changes_how_its_neighbours_are_lowered() -> None:
    """What lets the whole text be checked before it is split: only a capital sigma looks at its neighbours."""
    separators = [chr(c) for c in range(sys.maxunicode + 1) if len(f"a{chr(c)}b".splitlines()) == 2]
    assert set(separators) == set(SEPARATORS) - {"\r\n"}
    for sep in separators:
        for text in (f"ΑΣ{sep}Α", f"Α{sep}ΣΑ", f"Α{sep}Σ", f"ΑΣ{sep}Σ{sep}ΣΑ"):
            assert text.lower().splitlines() == [line.lower() for line in text.splitlines()]


def test_ignored_folders_are_not_opened_when_counting(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    real = os.scandir

    def scandir(path):
        opened.append(Path(path).relative_to(tree).as_posix())
        return real(path)

    monkeypatch.setattr(files.os, "scandir", scandir)
    _count_repo_files(tree, cap=10_000)
    assert sorted(opened) == [".", "a", "a/b", "c d", "empty", "vendor"]


def test_no_path_object_is_built_per_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for i in range(200):
        (tmp_path / f"f{i}.py").write_text("nothing here\n")
    built = 0

    def counting(*parts):
        nonlocal built
        built += 1
        return Path(*parts)

    monkeypatch.setattr(tools, "Path", counting)
    monkeypatch.setattr(files, "Path", counting)
    assert len(_list_files(tmp_path)) == 200
    assert tools._exec_list_files(tmp_path).output.count("\n") == 199
    assert tools._exec_search_repo(tmp_path, "zzz").metadata["matches"] == 0
    assert built <= 5


def test_a_file_that_cannot_hold_the_query_is_not_split(tmp_path: Path) -> None:
    path = tmp_path / "f.py"
    path.write_bytes(b"One\nTWO\n")
    assert tools._lines_to_search(str(path), "three") == []
    assert tools._lines_to_search(str(path), "é") == []
    assert tools._lines_to_search(str(path), "two") == ["One", "TWO"]
    with pytest.raises(OSError):
        tools._lines_to_search(str(tmp_path / "missing"), "two")


def test_the_repository_map_works_out_each_role_once(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    listed = _list_files(tree)
    asked: list[str] = []
    real = repo_map.file_role

    def file_role(rel: str) -> str:
        asked.append(rel)
        return real(rel)

    monkeypatch.setattr(repo_map, "file_role", file_role)
    built = repo_map.build_repo_map(tree, listed)
    assert len(asked) == len(set(asked)) == sum(built.roles.values())
    assert not any(rel.startswith((".git/", "vendor/", "node_modules/")) for rel in asked)
