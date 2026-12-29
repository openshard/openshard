"""Console-script entrypoint for the ``openshard`` command.

Split out of :mod:`openshard.cli.main` so the two latency-sensitive Claude
Code capture commands -- ``openshard hooks claude`` and ``openshard hooks
claude-status`` -- never pay the cost of importing the full CLI.

Why this exists
----------------
``openshard.cli.main`` is a single Click app; building it eagerly imports
the run pipeline, provider clients (``httpx`` and friends), the planning
generator, and the evals runner -- none of which the hook/status-line
commands touch. On this project's dev machine that import alone measured
~900ms, and Claude Code spawns a *fresh process* for every hook and every
status-line render, with ``Stop``/``SessionEnd`` hooks and the status line
run *synchronously* (Claude Code waits on them). That makes the unrelated
import cost fully visible to the user on every turn.

This module recognizes the exact, fixed argv shapes those two commands use
and dispatches straight to :mod:`openshard.adapters.claude_capture_client`
(which forwards to the warm capture service, falling back to
:mod:`openshard.adapters.claude_hooks` in-process only when no service can
be reached), importing nothing else. Anything that is not an exact match -- including
``--help``, unknown flags, or any other subcommand -- falls straight
through to the real Click app (``openshard.cli.main:cli``), completely
unchanged. The fast path is a pure latency optimization: every behavior it
implements (stdin parsing, exit code, stdout/stderr discipline) mirrors the
Click commands in ``cli/main.py`` exactly, and the slow path is always
available as a fallback for anything the fast path does not recognize.
"""

from __future__ import annotations

import sys


def _harden_stdio_encoding() -> None:
    """Make ``stdout``/``stderr`` tolerant of encoding errors.

    The CLI writes a handful of Unicode glyphs (arrows, checkmarks, dashes)
    in normal output. On Windows, the console code page (or a redirected/
    piped stdout with no explicit encoding) is often not UTF-8, and a plain
    ``print``/``click.echo`` of those glyphs raises ``UnicodeEncodeError``
    and kills the process mid-run. Reconfiguring the streams with
    ``errors="replace"`` leaves the encoding itself untouched -- UTF-8
    terminals keep rendering the real glyphs -- but any character the
    stream can't encode is substituted instead of raising, so output on a
    narrow encoding is degraded, never fatal.

    This is a single output-boundary fix rather than hunting down and
    replacing every Unicode glyph call site by hand.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(errors="replace")
        except Exception:
            pass


def _parse_hooks_claude_argv(rest: list[str]) -> str | None | bool:
    """Return the ``--event`` override for ``hooks claude`` *rest* argv.

    Returns ``None`` if there is no override (still a fast-path match), or
    ``False`` (a sentinel, not a valid override) if *rest* does not match
    the exact syntax the real Click command accepts -- callers must fall
    through to the full CLI in that case.
    """
    if not rest:
        return None
    # Mirrors the real Click option exactly: only a long ``--event`` flag is
    # defined there (no short form), so that is all the fast path accepts.
    if len(rest) == 2 and rest[0] == "--event":
        return rest[1]
    if len(rest) == 1 and rest[0].startswith("--event="):
        return rest[0].split("=", 1)[1]
    return False


def _parse_hooks_codex_argv(rest: list[str]) -> tuple[str | None, bool] | None:
    """``(event_override, spawn)`` for ``hooks codex`` *rest* argv, or None to fall through.

    Accepts exactly what the Click command does: an optional ``--no-spawn``
    flag and an optional ``--event`` value, in either order.
    """
    spawn = True
    event: str | None = None
    args = list(rest)
    while args:
        head = args.pop(0)
        if head == "--no-spawn":
            spawn = False
        elif head == "--event" and args:
            event = args.pop(0)
        elif head.startswith("--event="):
            event = head.split("=", 1)[1]
        else:
            return None
    return event, spawn


def _run_codex_hook(rest: list[str]) -> bool:
    """``hooks codex``: every Codex event pays a process start, so it stays on the fast path to keep that small."""
    user_scope = rest[:2] == ["--scope", "user"]
    parsed = _parse_hooks_codex_argv(rest[2:] if user_scope else rest)
    if parsed is None:
        return False
    import os

    if user_scope:
        from openshard.adapters.codex_user_hooks import run_codex_user_hook

        run_codex_user_hook(sys.stdin, env=os.environ, event_override=parsed[0], spawn=parsed[1])
        return True
    from openshard.adapters.claude_capture_client import run_hook_via_service

    run_hook_via_service(  # type: ignore[arg-type]
        sys.stdin, env=os.environ, event_override=parsed[0], agent="codex", spawn=parsed[1],
    )
    return True


def _try_answering_hook(argv: list[str]) -> bool:
    """The hooks whose output the agent reads: learned context, and the organisation's rules."""
    if len(argv) in (3, 4) and argv[:2] == ["learn", "hook"] and argv[2] in ("claude", "codex") and (len(argv) == 3 or argv[3] == "--hosted"):
        from openshard.learning.external import emit_hook

        emit_hook(sys.stdin, sys.stdout, argv[2], hosted=len(argv) == 4)
        return True
    if len(argv) == 3 and argv[:2] == ["control", "hook"] and argv[2] in ("claude", "codex"):
        from openshard.adapters.agent_control import run_hook

        run_hook(sys.stdin, sys.stdout, agent=argv[2])
        return True
    return False


def _try_fast_path(argv: list[str]) -> bool:
    """Handle *argv* without importing ``openshard.cli.main``. Returns True if handled."""
    if len(argv) < 2:
        return False
    if _try_answering_hook(argv):
        return True
    if argv[0] == "capture" and argv[1] == "serve" and len(argv) == 2:
        # The capture service itself (spawned detached by the client). It is
        # long-running, but skipping the full CLI import still shortens the
        # window between "service not running" and "service healthy".
        import os

        from openshard.adapters.claude_capture_service import serve

        raise SystemExit(serve(env=os.environ))
    if argv == ["remote", "flush", "--background"]:
        # The detached remote-capture flusher, started from the hook path:
        # skip the full CLI import so it costs little and drains quickly.
        from openshard.remote.collector import run_background_flusher

        run_background_flusher()
        return True
    if argv[0] != "hooks":
        return False
    sub, rest = argv[1], argv[2:]

    if sub == "claude":
        event_override = _parse_hooks_claude_argv(rest)
        if event_override is False:
            return False
        import os

        if os.environ.get("OPENSHARD_REPO_HOOK"):
            from openshard.adapters.claude_user_hooks import main_checkout_delivers

            if main_checkout_delivers(os.environ):
                return True
        from openshard.adapters.claude_capture_client import run_hook_via_service

        run_hook_via_service(sys.stdin, env=os.environ, event_override=event_override)  # type: ignore[arg-type]
        return True

    if sub == "claude-watchdog":
        if rest:
            return False
        import os

        from openshard.adapters.claude_capture_client import run_claude_watchdog

        run_claude_watchdog(sys.stdin, env=os.environ)
        return True

    if sub == "claude-status":
        if rest:
            return False
        import os

        from openshard.adapters.claude_capture_client import run_status_via_service

        sys.stdout.write(run_status_via_service(sys.stdin, env=os.environ) + "\n")
        sys.stdout.flush()
        return True

    if sub == "codex":
        return _run_codex_hook(rest)

    if sub == "cursor":
        # 0.4.2: Cursor, like Codex, only has command hooks; unlike Codex it
        # reads stdout as a decision, so the reply is written here exactly
        # as the Click command does it (see run_cursor_hook).
        parsed = _parse_hooks_codex_argv(rest)
        if parsed is None:
            return False
        import os

        from openshard.adapters.claude_capture_client import run_cursor_hook

        _label, reply = run_cursor_hook(  # type: ignore[arg-type]
            sys.stdin, env=os.environ, event_override=parsed[0], spawn=parsed[1],
        )
        sys.stdout.write(reply + "\n")
        sys.stdout.flush()
        return True

    if sub == "antigravity":
        # 0.4.7: Google Antigravity runs command hooks only (every event pays
        # a process start, so it stays on this fast path) and reads stdout as
        # a typed reply, written exactly as the Click command writes it.
        parsed = _parse_hooks_codex_argv(rest)
        if parsed is None:
            return False
        import os

        from openshard.adapters.claude_capture_client import run_antigravity_hook

        _label, reply = run_antigravity_hook(  # type: ignore[arg-type]
            sys.stdin, env=os.environ, event_override=parsed[0], spawn=parsed[1],
        )
        sys.stdout.write(reply + "\n")
        sys.stdout.flush()
        return True

    if sub == "grok-build":
        # Unreleased: Grok Build command hooks; stdout is discarded on every
        # event OpenShard subscribes to except Stop (an optional decision),
        # so the reply is always the empty object.
        parsed = _parse_hooks_codex_argv(rest)
        if parsed is None:
            return False
        import os

        from openshard.adapters.claude_capture_client import run_grok_build_hook

        _label, reply = run_grok_build_hook(  # type: ignore[arg-type]
            sys.stdin, env=os.environ, event_override=parsed[0], spawn=parsed[1],
        )
        sys.stdout.write(reply + "\n")
        sys.stdout.flush()
        return True

    if sub == "hermes":
        # 0.4.7: Hermes Agent runs shell hooks (one process start per
        # subscribed event, so this stays on the fast path) and reads stdout
        # as an optional directive; the reply is always the empty object.
        parsed = _parse_hooks_codex_argv(rest)
        if parsed is None:
            return False
        import os

        from openshard.adapters.claude_capture_client import run_hermes_hook

        _label, reply = run_hermes_hook(  # type: ignore[arg-type]
            sys.stdin, env=os.environ, event_override=parsed[0], spawn=parsed[1],
        )
        sys.stdout.write(reply + "\n")
        sys.stdout.flush()
        return True

    return False


def _try_git_hook(argv: list[str]) -> bool:
    """``hooks git-commit-msg <message file> [source] [sha]``: git's prepare-commit-msg hook. Returns True if handled.

    Only reached inside an agent session (the hook script checks first). No
    Click command exists for it: anything else falls through to the full
    CLI. Never prints, always exits 0.
    """
    if argv[:2] != ["hooks", "git-commit-msg"] or not 3 <= len(argv) <= 5:
        return False
    from openshard.adapters.agent_commit_trailer import run_git_hook

    run_git_hook(argv[2:])
    return True


def _try_commit_capture(argv: list[str]) -> bool:
    """``hooks claude-commit-capture <repo> <old head> <session> <tree>``: the detached step the commit hook starts."""
    if argv[:2] != ["hooks", "claude-commit-capture"] or len(argv) != 6:
        return False
    from pathlib import Path

    from openshard.adapters.commit_capture import run_after_commit

    run_after_commit(Path(argv[2]), argv[3], argv[4], argv[5])
    return True


# ``gc.set_threshold`` values; Python's own first one is 700, or 2,000 in newer versions.
_GC_THRESHOLDS = (50_000, 10, 10)


def _collect_garbage_less_often() -> None:
    """Look for reference cycles after 50,000 new objects rather than after a few hundred.

    A command that reads a long history makes millions of objects and keeps
    nearly all of them until it exits, so those searches found nothing and
    took up to 40% of its time. Memory is still freed as usual when its last
    reference goes; only cycles wait longer, and for a bounded number of objects.
    """
    import gc

    gc.set_threshold(*_GC_THRESHOLDS)


def _run_cli(argv: list[str]) -> None:
    """Run the full CLI. A hook command this version can't parse must not stop the agent.

    Click exits 2 on a usage error, and to Claude Code a hook that
    exits 2 means "block this". So settings written by a newer Openshard made an
    older one drop every message. Exit 1 shows the same error and blocks nothing,
    and still tells a caller that probes for a command that it is missing.
    ``control hook`` is left alone: it exists to stop things.
    """
    from openshard.cli.main import cli

    try:
        cli()
    except SystemExit as exc:
        if exc.code == 2 and (argv[:1] == ["hooks"] or argv[:2] == ["learn", "hook"]):
            raise SystemExit(1) from None
        raise


def main() -> None:
    _harden_stdio_encoding()
    if sys.argv[1:] == ["--version"]:
        # Same text as Click's version_option on the full CLI, without
        # importing it (installers, `doctor` scripts and agents ask often).
        from openshard import __version__

        sys.stdout.write(f"openshard, version {__version__}\n")
        return
    if _try_fast_path(sys.argv[1:]) or _try_git_hook(sys.argv[1:]) or _try_commit_capture(sys.argv[1:]):
        return
    _collect_garbage_less_often()
    _run_cli(sys.argv[1:])


if __name__ == "__main__":
    main()
