"""Listing a repository without opening the folders a reader would leave out anyway."""

from __future__ import annotations

import os
from collections.abc import Collection, Iterator
from pathlib import Path


def paths_outside(root: Path, skip: Collection[str], *, top_only: bool = False) -> Iterator[Path]:
    """What ``root.rglob("*")`` yields, without the entries named in *skip* or anything below them.

    ``rglob`` opens every folder, so filtering its results still pays for all
    of ``node_modules``. Here a folder named in *skip* is never opened. With
    *top_only*, only entries directly in *root* are skipped. Linked folders are
    yielded but not entered, and a folder that cannot be read is passed over.

    Readers cap what they keep, so the order matters: it is ``rglob``'s on
    Python 3.12 (what is in each of a folder's subfolders, then deeper).
    """
    def look(folder: Path, skipping: bool) -> Iterator[Path]:
        try:
            with os.scandir(folder) as found:
                entries = list(found)
        except OSError:
            return
        for entry in entries:
            if skipping and entry.name in skip:
                continue
            path = folder / entry.name
            yield path
            try:
                if entry.is_dir(follow_symlinks=False):
                    below.append(path)
            except OSError:
                continue

    below: list[Path] = []
    yield from look(root, True)
    pending = [below]
    while pending:
        opened: list[list[Path]] = []
        for folder in pending.pop():
            below = []
            yield from look(folder, not top_only)
            opened.append(below)
        pending.extend(reversed(opened))
