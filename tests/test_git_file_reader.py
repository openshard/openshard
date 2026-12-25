"""``FileReader`` answers exactly what ``git show <rev>:<path>`` does, with one process, and falls back to it."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from openshard.util import git as gitmod
from openshard.util.git import FileReader, run_git
from openshard.verification import change_checks as cc
from openshard.verification import pr_findings as pf

REAL_GIT = shutil.which("git") or "git"
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps one git show per file")


def _git(root: Path, *args: str, data: bytes | None = None) -> str:
    done = subprocess.run(["git", *args], cwd=root, input=data, check=True, capture_output=True)
    return done.stdout.decode().strip()


def _repo(root: Path) -> Path:
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "t"), ("commit.gpgsign", "false"),
                       ("core.autocrlf", "false")):
        _git(root, "config", key, value)
    return root


def _commit_tree(root: Path, entries: dict[bytes, tuple[bytes, bytes]], parent: str | None = None) -> str:
    """Commit *entries* (path -> mode, content or object id) without touching the working tree."""
    lines = []
    for path, (mode, value) in entries.items():
        oid = value if mode == b"160000" else _git(root, "hash-object", "-w", "--stdin", data=value).encode()
        lines.append(mode + b" " + oid + b"\t" + path)
    _git(root, "read-tree", "--empty")
    _git(root, "update-index", "-z", "--index-info", data=b"\0".join(lines) + b"\0")
    tree = _git(root, "write-tree")
    commit = _git(root, "commit-tree", tree, "-m", "x", *(["-p", parent] if parent else []))
    _git(root, "update-ref", "refs/heads/main", commit)
    return commit


F, LINK, SUB = b"100644", b"120000", b"160000"
CONTENTS = {
    b"plain.py": b"def a():\n    pass\n",
    b"empty": b"",
    b"no-final-newline": b"x",
    b"only-newlines": b"\n\n\n",
    b"crlf": b"a\r\nb\r\r\nc\rd\n\r",
    b"latin1": "caf\u00e9\n".encode("latin-1"),
    b"split-utf8": b"\xe2\x82",
    b"utf16": "hello\n".encode("utf-16"),
    b"bom": b"\xef\xbb\xbfx = 1\n",
    b"nul.bin": bytes(range(256)) * 40,
    b"fake": b"0123456789012345678901234567890123456789 blob 5\nhello\nx missing\n",
    b"separators": "a\x0bb\x0cc\u0085d\u2028e\n".encode(),
    b"big": b"0123456789abcde\n" * 200_000,
    b"with space.py": b"1\n",
    b" lead": b"2\n",
    b"trail ": b"3\n",
    b"a:b": b"4\n",
    b":c": b"5\n",
    b"-dash": b"6\n",
    b"--textconv": b"7\n",
    b"quo\"te's": b"8\n",
    b"back\\slash": b"9\n",
    b"tab\tname": b"10\n",
    b"line\nbreak": b"11\n",
    b"line": b"wrong file\n",
    b"cr\r": b"12\n",
    b"cr": b"wrong file\n",
    b"dots..name": b"13\n",
    b"caret^-x": b"14\n",
    b"caret^@": b"15\n",
    b"star*": b"16\n",
    b"at@{0}": b"17\n",
    b"brace{x": b"18\n",
    "caf\u00e9.py".encode(): b"19\n",
    "cafe\u0301.txt".encode(): b"20\n",
    b"bad\xff.py": b"21\n",
    b"dir/inner.py": b"22\n",
    b"x missing": b"23\n",
    b"conv.txt": b"24\r\n$Id$\n",
}


@pytest.fixture
def awkward(tmp_path: Path) -> tuple[Path, str, list[str]]:
    if sys.platform == "win32":
        pytest.skip("these names are not valid on Windows")
    root = _repo(tmp_path / "repo")
    first = _commit_tree(root, {b"f": (F, b"a commit this repository holds\n")})
    entries = {path: (F, text) for path, text in CONTENTS.items()}
    entries[b".gitattributes"] = (F, b"conv.txt diff=conv ident eol=crlf\n")
    entries[b"link"] = (LINK, b"plain.py")
    entries[b"dangling"] = (LINK, b"nowhere\r\n")
    entries[b"sub-absent"] = (SUB, b"1" * 40)
    entries[b"sub-present"] = (SUB, first.encode())
    head = _commit_tree(root, entries, first)
    (root / ".gitattributes").write_bytes(b"conv.txt diff=conv ident eol=crlf\n")
    _git(root, "config", "diff.conv.textconv", "echo converted")
    # A working-tree file whose own name is the argument: git show calls it ambiguous.
    (root / f"{head}:plain.py").write_text("x")
    paths = [os.fsdecode(p) for p in entries]
    paths += [p.decode("utf-8", "replace") for p in entries]
    paths += ["", "dir", "dir/", "gone", "gone*", "app/[id]/x", "gone?", "gone\\x", "gone dir/x", "plain.py/x", "./plain.py", "../x", "/plain.py", "nul\0"]
    return root, head, paths


def test_every_answer_is_what_git_show_gives(awkward: tuple[Path, str, list[str]]) -> None:
    root, head, paths = awkward
    odd_revs = ["main", "HEAD", f"{head}^", head[:12], "0" * 40, "no-such-ref", "-p", "", ":", "HEAD^{tree}"]
    asked = [(rev, path) for rev in (head, "HEAD~1") for path in paths]
    asked += [(rev, path) for rev in odd_revs for path in ("plain.py", "f", "gone", "gone*", "dir", "line\nbreak")]
    found = 0
    with FileReader(root) as reader:
        for rev, path in asked:
            want = run_git(root, ["show", f"{rev}:{path}"])
            assert reader.show(rev, path) == want, (rev, path)
            found += want is not None
        assert reader._usable  # none of these broke the batch process
    assert found > len(CONTENTS)


def _counting(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    started: list[list[str]] = []
    real = subprocess.Popen

    class Counted(real):  # type: ignore[misc, valid-type]
        def __init__(self, argv, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
            started.append(list(argv))
            super().__init__(argv, *args, **kwargs)

    monkeypatch.setattr(gitmod.subprocess, "Popen", Counted)
    return started


@posix_only
def test_the_number_of_git_processes_does_not_grow_with_the_change(tmp_path: Path, monkeypatch) -> None:
    root = _repo(tmp_path / "repo")
    old = {f"d{i}/m{i}.py".encode(): (F, f"def f{i}():\n    pass\n".encode()) for i in range(40)}
    old[b"package.json"] = (F, b'{"scripts": {"test": "vitest"}}')
    base = _commit_tree(root, old)
    new = {path: (F, b"X = 1\n") if path != b"package.json" else value for path, value in old.items()}
    head = _commit_tree(root, new, base)
    started = _counting(monkeypatch)

    findings = pf.pr_findings(root, base, head) or []
    assert [f.extra["removed_functions"] for f in findings if f.kind == "removed_public_code"] == [40]
    assert sum("cat-file" in argv for argv in started) == 1
    assert not [argv for argv in started if "show" in argv]

    started.clear()
    assert cc.select_checks(root, head, base)
    assert sum("cat-file" in argv for argv in started) == 1
    assert not [argv for argv in started if "show" in argv]


BROKEN = {
    "exits at once": "exit 1",
    "exits cleanly saying nothing": "exit 0",
    "dies after one file": "head -n 1 | '{git}' cat-file --batch; exit 1",
    "stops inside a file": "'{git}' cat-file --batch | head -c 60",
    "answers with something else": "while read -r line; do echo hello there; done",
    "never answers": "sleep 30",
    "reads but never answers": "cat >/dev/null; sleep 30",
    "says ambiguous": 'while read -r line; do echo "$line ambiguous"; done',
    "sizes that are wrong": 'while read -r line; do printf "0 blob 3\\nabcdef\\n"; done',
}


@posix_only
@pytest.mark.parametrize("how", BROKEN)
def test_a_failing_batch_process_is_never_read_as_nothing_there(how: str, tmp_path: Path, monkeypatch) -> None:
    root = _repo(tmp_path / "repo")
    files = {f"m{i}.py".encode(): (F, f"def function_number_{i}():\n    pass\n".encode()) for i in range(5)}
    base = _commit_tree(root, files)
    head = _commit_tree(root, {path: (F, b"X = 1\n") for path in files}, base)
    want = pf.pr_findings(root, base, head)
    assert want

    fake = tmp_path / "bin"
    fake.mkdir()
    script = fake / "git"
    script.write_text(
        f'#!/bin/sh\ncase " $* " in *" cat-file "*) {BROKEN[how].replace("{git}", REAL_GIT)} ;;\n'
        f"*) exec '{REAL_GIT}' \"$@\" ;; esac\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(FileReader.__init__, "__kwdefaults__", {"timeout": 0.3})
    started = _counting(monkeypatch)
    began = time.monotonic()
    assert pf.pr_findings(root, base, head) == want
    assert time.monotonic() - began < 20  # the 30 s child is not waited for
    assert sum("cat-file" in argv for argv in started) == 1  # and a broken process is not tried again


@posix_only
def test_a_corrupt_object_is_unreadable_and_the_rest_is_still_read(tmp_path: Path) -> None:
    root = _repo(tmp_path / "repo")
    head = _commit_tree(root, {b"a": (F, b"one\n"), b"b": (F, b"two\n"), b"c": (F, b"three\n")})
    oid = _git(root, "rev-parse", f"{head}:b")
    loose = root / ".git" / "objects" / oid[:2] / oid[2:]
    loose.chmod(0o644)
    loose.write_bytes(b"not an object")
    with FileReader(root) as reader:
        assert [reader.show(head, p) for p in "abc"] == ["one\n", None, "three\n"]
        assert [run_git(root, ["show", f"{head}:{p}"]) for p in "abc"] == ["one\n", None, "three\n"]


@posix_only
def test_the_process_is_gone_when_the_reader_closes(tmp_path: Path) -> None:
    root = _repo(tmp_path / "repo")
    head = _commit_tree(root, {b"a": (F, b"one\n")})
    with FileReader(root) as reader:
        assert reader._proc is None  # nothing read, nothing started
        assert reader.show(head, "a") == "one\n"
        proc = reader._proc
        assert proc is not None and proc.poll() is None
    assert proc.returncode == 0


def test_no_git_and_no_directory_are_none(tmp_path: Path, monkeypatch) -> None:
    with FileReader(tmp_path / "gone") as reader:
        assert reader.show("HEAD", "a") is None
    monkeypatch.setenv("PATH", str(tmp_path))
    with FileReader(tmp_path) as reader:
        assert reader.show("HEAD", "a") is None


@posix_only
def test_a_submodule_answer_from_newer_git_does_not_stop_the_batch(tmp_path: Path, monkeypatch) -> None:
    root = _repo(tmp_path / "repo")
    head = _commit_tree(root, {b"a": (F, b"one\n"), b"sub": (SUB, b"1" * 40), b"z": (F, b"two\n")})
    fake = tmp_path / "bin"
    fake.mkdir()
    script = fake / "git"
    # Newer git names an absent submodule instead of calling it missing.
    script.write_text(
        f"#!/bin/sh\ncase \" $* \" in *\" cat-file \"*) while read -r line; do case \"$line\" in\n"
        f"*:sub) echo '{'1' * 40} submodule' ;; *) echo \"$line\" | '{REAL_GIT}' cat-file --batch ;; esac; done ;;\n"
        f"*) exec '{REAL_GIT}' \"$@\" ;; esac\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    started = _counting(monkeypatch)
    with FileReader(root) as reader:
        assert [reader.show(head, p) for p in ("a", "sub", "z")] == ["one\n", None, "two\n"]
    assert sum("cat-file" in argv for argv in started) == 1
    assert sum("show" in argv for argv in started) == 1  # only the submodule was asked twice
