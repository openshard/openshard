"""Keep a linked worktree's Receipts when the worktree is deleted.

An agent working in a ``git worktree`` records in that worktree's own
``.openshard/``. Git ignores the folder, so ``git worktree remove`` deletes the
only copy without a warning.

So while a worktree exists its history files are copied, byte for byte, to
``<OPENSHARD_HOME>/worktrees/<name>-<key>/.openshard/`` whenever they change.
That folder is an ordinary history: every command works inside it, and once
the worktree is gone Platform sync finishes sending from it, unless the
worktree or its main checkout has switched sync off.

It is not merged into the main checkout's history. A ``shard_id`` counts lines
in one history, so two unrelated tasks can share one, and merging them would
show them as attempts at the same work.

The capture service runs this on its sync timer, linked to a Platform or not.
Without the service, or for work recorded after its last tick, there is no copy.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from openshard.history.jsonl_store import history_file_lock
from openshard.history.locate import HISTORY_DIRNAME, RUNS_FILENAME
from openshard.history.receipt_seal_v2 import SALTS_FILENAME
from openshard.history.receipt_signing import SIDECAR_FILENAME
from openshard.history.usage_evidence import USAGE_FILENAME
from openshard.util.git import main_checkout_of
from openshard.util.home import openshard_home
from openshard.util.trouble import note_trouble

DIRNAME = "worktrees"
ORIGIN_FILENAME = "origin.json"
CONFIG_FILENAME = "config.yml"  # carries ``platform: {sync: false}``
# runs.jsonl last: no copy holds a Receipt without its seals and evidence.
FILENAMES = (SALTS_FILENAME, SIDECAR_FILENAME, USAGE_FILENAME, "verifications.jsonl", "sync-outbox.jsonl", RUNS_FILENAME)
_LOCK_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class KeptHistory:
    """The history of a worktree that no longer exists."""

    root: Path  # holds ``.openshard/``
    main: Path  # the checkout it was a worktree of


def keep_worktrees(repos: Callable[[], Iterable[Path]], env: dict | os._Environ | None = None) -> None:
    """Copy the changed history files of every worktree *repos()* names. Never raises."""
    try:
        for root in repos():
            _keep_noted(Path(root), env)
    except Exception as exc:
        note_trouble("capture", exc, env)


def deleted_worktrees(env: dict | os._Environ | None = None, *, main: Path | None = None) -> list[KeptHistory]:
    """The kept histories whose worktree is gone, optionally only those of checkout *main*. Never raises."""
    found: list[KeptHistory] = []
    base = Path(openshard_home(env)) / DIRNAME
    try:
        directories = sorted(d for d in base.iterdir() if d.is_dir()) if base.is_dir() else []
        wanted = main.resolve() if main is not None else None
    except OSError as exc:
        note_trouble("capture", exc, env)
        return found
    for directory in directories:
        try:
            origin = json.loads((directory / ORIGIN_FILENAME).read_text(encoding="utf-8"))
            if wanted in (None, Path(origin["main"])) and _is_gone(origin):
                found.append(KeptHistory(directory, Path(origin["main"])))
        except Exception as exc:
            note_trouble("capture", exc, env)
    return found


def kept_lines(main: Path) -> list[str]:
    """What ``openshard history`` in *main* says about its deleted worktrees."""
    kept = deleted_worktrees(main=main)
    if not kept:
        return []
    noun = "a deleted worktree" if len(kept) == 1 else f"{len(kept)} deleted worktrees"
    return [f"  Work from {noun} is kept. To see it, run `openshard history` in:", *(f"    {k.root}" for k in kept)]


def _keep_noted(root: Path, env: dict | os._Environ | None) -> None:
    try:
        _keep(root, env)
    except Exception as exc:
        note_trouble("capture", exc, env)


def _keep(root: Path, env: dict | os._Environ | None) -> None:
    marker, history = root / ".git", root / HISTORY_DIRNAME
    if not marker.is_file() or not (history / RUNS_FILENAME).is_file():
        return  # a main checkout's ``.git`` is a folder
    key = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:12]
    directory = Path(openshard_home(env)) / DIRNAME / f"{root.name}-{key}"
    copies = directory / HISTORY_DIRNAME
    config = next((p for p in (history / CONFIG_FILENAME, root / CONFIG_FILENAME) if p.is_file()), None)
    sources = [(history / name, copies / name) for name in FILENAMES]
    if config is not None:
        sources.insert(0, (config, copies / CONFIG_FILENAME))
    changed = [(source, copy) for source, copy in sources if _differs(source, copy)]
    if not changed:
        return
    main = main_checkout_of(root)
    git_dir = marker.read_text(encoding="utf-8").partition("gitdir:")[2].strip()
    if main is None or not git_dir:
        return
    if _first_receipt(copies) not in (None, _first_receipt(history)):
        _set_aside(directory)  # an earlier worktree at the same path
    copies.mkdir(mode=0o700, parents=True, exist_ok=True)
    origin = {"root": str(root.resolve()), "main": str(main), "git_dir": str((root / git_dir).resolve())}
    _write(directory / ORIGIN_FILENAME, json.dumps(origin).encode("utf-8"))
    for source, copy in changed:
        with history_file_lock(source, timeout=_LOCK_TIMEOUT_SECONDS):
            stat, data = source.stat(), source.read_bytes()
        _write(copy, data, mtime_ns=stat.st_mtime_ns)


def _differs(source: Path, copy: Path) -> bool:
    try:
        new = source.stat()
    except FileNotFoundError:
        return False
    try:
        old = copy.stat()
    except FileNotFoundError:
        return True
    return (new.st_size, new.st_mtime_ns) != (old.st_size, old.st_mtime_ns)


def _write(path: Path, data: bytes, *, mtime_ns: int | None = None) -> None:
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_bytes(data)
    if mtime_ns is not None:
        os.utime(tmp, ns=(mtime_ns, mtime_ns))
    os.replace(tmp, path)


def _first_receipt(history: Path) -> str | None:
    """The first Receipt's id: histories only grow, so it tells two worktrees apart."""
    try:
        with (history / RUNS_FILENAME).open(encoding="utf-8") as fh:
            record = json.loads(fh.readline())
    except (OSError, ValueError):
        return None
    return record.get("receipt_id") if isinstance(record, dict) else None


def _set_aside(directory: Path) -> None:
    origin = json.loads((directory / ORIGIN_FILENAME).read_text(encoding="utf-8"))
    _write(directory / ORIGIN_FILENAME, json.dumps({**origin, "replaced": True}).encode("utf-8"))
    number = 1
    while (target := directory.with_name(f"{directory.name}-{number}")).exists():
        number += 1
    os.replace(directory, target)


def _is_gone(origin: dict) -> bool:
    """Deleted, not moved: git's own record of the worktree is gone, or names a place that is."""
    if origin.get("replaced"):
        return True
    git_dir = Path(origin["git_dir"])
    if (Path(origin["root"]) / ".git").exists() or (git_dir / "locked").exists():
        return False  # ``git worktree lock`` is how a worktree on an unplugged drive is marked
    try:
        return not Path((git_dir / "gitdir").read_text(encoding="utf-8").strip()).exists()
    except FileNotFoundError:
        return True
