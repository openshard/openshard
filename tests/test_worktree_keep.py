"""Deleting a git worktree must not delete the Receipts of the work done in it."""

import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.history import worktree_keep
from openshard.history.jsonl_store import append_jsonl
from openshard.history.store import load_history
from openshard.sync import client, outbox
from openshard.sync.config import sync_disabled
from openshard.util.trouble import recent_trouble
from openshard.verification.post_session import ATTESTATIONS_FILENAME


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args], cwd=cwd, check=True,
                   capture_output=True)


@pytest.fixture
def checkouts(tmp_path):
    main, tree = tmp_path / "main", tmp_path / "tree"
    main.mkdir()
    _git(main, "init", "-q")
    (main / ".gitignore").write_text(".openshard/\n")
    _git(main, "add", ".")
    _git(main, "commit", "-qm", "first")
    _git(main, "worktree", "add", "-q", str(tree))
    return main, tree, {"OPENSHARD_HOME": str(tmp_path / "home")}


def _record(root, name):
    append_jsonl(root / ".openshard" / "runs.jsonl", {"task": name, "receipt_id": name})


def _tick(env, *roots):
    worktree_keep.keep_worktrees(lambda: roots, env)
    return worktree_keep.deleted_worktrees(env)


def _tasks(root):
    return [e["task"] for e in load_history(root / ".openshard" / "runs.jsonl")]


def test_a_removed_worktree_leaves_an_exact_copy_of_its_history(checkouts):
    main, tree, env = checkouts
    _record(tree, "in the worktree")
    for name in worktree_keep.FILENAMES[:-1]:
        (tree / ".openshard" / name).write_text(json.dumps({"from": name}) + "\n")
    before = {name: (tree / ".openshard" / name).read_bytes() for name in worktree_keep.FILENAMES}
    assert _tick(env, main, tree) == []  # still there, so nothing to say
    _git(main, "worktree", "remove", str(tree))  # no --force: git gives no warning about ignored files
    (kept,) = _tick(env, main, tree)
    assert kept.main == main.resolve()
    assert {name: (kept.root / ".openshard" / name).read_bytes() for name in before} == before
    assert not (main / ".openshard").exists() and recent_trouble(env) == []


def test_a_folder_deleted_by_hand_counts_and_the_newest_copy_is_kept(checkouts):
    _, tree, env = checkouts
    _record(tree, "one")
    _tick(env, tree)
    _record(tree, "two")
    _tick(env, tree)
    shutil.rmtree(tree)
    (kept,) = _tick(env)
    assert _tasks(kept.root) == ["one", "two"]


def test_a_new_worktree_at_the_same_path_does_not_replace_the_old_copy(checkouts):
    main, tree, env = checkouts
    _record(tree, "first")
    _tick(env, tree)
    _git(main, "worktree", "remove", str(tree))
    _git(main, "worktree", "add", "-q", "-b", "again", str(tree))
    _record(tree, "second")
    (kept,) = _tick(env, tree)
    assert _tasks(kept.root) == ["first"]
    _git(main, "worktree", "remove", str(tree))
    assert sorted(_tasks(k.root)[0] for k in _tick(env, tree)) == ["first", "second"]


@pytest.mark.parametrize("how", ["moved", "locked"])
def test_a_worktree_that_still_exists_elsewhere_is_not_called_deleted(checkouts, how):
    main, tree, env = checkouts
    _record(tree, "one")
    _tick(env, tree)
    if how == "moved":
        _git(main, "worktree", "move", str(tree), str(tree.with_name("elsewhere")))
    else:
        _git(main, "worktree", "lock", str(tree))
        shutil.rmtree(tree)
    assert _tick(env, tree) == []


def test_an_ordinary_checkout_is_not_copied(checkouts):
    main, _, env = checkouts
    _record(main, "one")
    _tick(env, main)
    assert not (Path(env["OPENSHARD_HOME"]) / worktree_keep.DIRNAME).exists()


@pytest.fixture
def flushed(checkouts, monkeypatch):
    """Run the service's timer once more after its worktree is gone; what it would send from."""
    main, tree, env = checkouts
    sent = []
    monkeypatch.setattr(client, "run_due_all", lambda _repos: 0)
    monkeypatch.setattr(client, "resolve_link", lambda _env: object())
    # The suite pins the repository config; these tests are about the real one.
    monkeypatch.setattr(client, "_repo_config_override", None)
    monkeypatch.setattr(client, "flush_if_changed",
                        lambda root, *_a, **_k: sent.append(root) if sync_disabled(env, client._repo_config(root)) is None
                        else None)
    stop = threading.Event()
    stop.set()

    def run():
        _record(tree, "one")
        client.sync_periodically(stop, repos=lambda: [tree], env=env)
        sent.clear()
        shutil.rmtree(tree)
        client.sync_periodically(stop, repos=lambda: [tree], env=env)
        return sent

    return run


def test_what_was_not_sent_yet_is_sent_from_the_copy(checkouts, flushed):
    (sent,) = flushed()
    assert _tasks(sent) == ["one"]


@pytest.mark.parametrize("where", [".openshard/config.yml", "config.yml", "main"])
def test_sync_switched_off_stays_off_for_the_copy(checkouts, flushed, where):
    main, tree, _ = checkouts
    path = main / "config.yml" if where == "main" else tree / where
    path.parent.mkdir(exist_ok=True)
    path.write_text("platform:\n  sync: false\n")
    assert flushed() == []


def test_the_copy_is_made_without_a_platform_link(checkouts, monkeypatch):
    _, tree, env = checkouts
    monkeypatch.setattr(client, "resolve_link", lambda _env: None)
    stop = threading.Event()
    stop.set()
    _record(tree, "one")
    client.sync_periodically(stop, repos=lambda: [tree], env=env)
    shutil.rmtree(tree)
    assert len(worktree_keep.deleted_worktrees(env)) == 1


def test_history_in_the_main_checkout_says_where_it_is(checkouts, monkeypatch):
    main, tree, env = checkouts
    monkeypatch.setenv("OPENSHARD_HOME", env["OPENSHARD_HOME"])
    monkeypatch.chdir(main)
    _record(tree, "one")
    _tick(env, tree)
    assert "deleted worktree" not in CliRunner().invoke(cli, ["history"]).output
    shutil.rmtree(tree)
    (kept,) = _tick(env)
    assert str(kept.root) in CliRunner().invoke(cli, ["history"]).output  # with no history of its own
    _record(main, "two")
    shown = CliRunner().invoke(cli, ["history"]).output
    assert "Work from a deleted worktree is kept" in shown and "one" not in shown.split("Work from")[0]
    monkeypatch.chdir(kept.root)
    assert "1 of 1 Shard" in CliRunner().invoke(cli, ["history"]).output


def test_a_damaged_copy_is_noted_and_the_rest_still_work(checkouts):
    _, tree, env = checkouts
    _record(tree, "one")
    _tick(env, tree)
    bad = Path(env["OPENSHARD_HOME"]) / worktree_keep.DIRNAME / "bad"
    bad.mkdir()
    (bad / worktree_keep.ORIGIN_FILENAME).write_text("{")
    shutil.rmtree(tree)
    assert len(_tick(env)) == 1
    assert recent_trouble(env)[0]["kind"] == "capture"


def test_names_match_the_files_their_owners_write():
    assert {ATTESTATIONS_FILENAME, outbox.OUTBOX_FILENAME} <= set(worktree_keep.FILENAMES)
