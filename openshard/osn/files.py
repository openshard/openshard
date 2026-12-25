"""Listing the files of an isolated copy or a repository, without a ``Path`` object per file."""
from __future__ import annotations

import os
from collections.abc import Collection, Iterator
from pathlib import Path


def iter_files(root: Path, skip: Collection[str] = ()) -> Iterator[str]:
    """``/``-separated path under *root* of every file ``root.rglob("*")`` yields, in no set order.

    Links to files count and linked folders are not entered, as with
    ``rglob`` and ``Path.is_file``. An entry named in *skip* is left out, and
    a folder so named is never opened.
    """
    pending = [(str(root), "")]
    while pending:
        folder, prefix = pending.pop()
        try:
            with os.scandir(folder) as found:
                entries = list(found)
        except OSError:
            continue
        looked = False
        for entry in entries:
            if entry.name in skip:
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    pending.append((entry.path, f"{prefix}{entry.name}/"))
                    continue
                plain = entry.is_file(follow_symlinks=False)
            except OSError:
                plain = False
            # The listing already says what a plain file is. A link needs a real
            # look, and so does one file per folder: a folder that can be listed
            # but not entered shows there (PermissionError, or False on newer Pythons).
            if not plain or not looked:
                if not Path(entry.path).is_file():
                    continue
                looked = looked or plain
            yield prefix + entry.name


def list_files(root: Path) -> list[str]:
    """Every file under *root*, sorted."""
    return sorted(iter_files(root))
