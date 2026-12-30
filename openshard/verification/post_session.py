"""Post-session verification (verification v2): OpenShard re-runs approved checks itself.

An external agent's hooks can at best *report* a check's outcome
(``agent_reported``); most report none (``unknown`` / ``outcome_not_observed``).
``openshard verify`` closes that gap without trusting the agent:

    external agent completes
    -> OpenShard picks the checks to run: the repository's configured
       verification contract, else its detected test command, plus (opt-in)
       the check commands the agent was observed running
    -> each is classified by the same safety rules native runs use
       (verification/plan.py); ``blocked`` never runs, ``needs_approval``
       runs only with explicit approval, ``safe`` runs
    -> OpenShard executes them (argv, never a shell) and reads each exit code
    -> the outcome is recorded as ``directly_observed`` /
       ``openshard_executed``, bound to the commit git reports -- but only
       when the working tree was a clean commit before *and* after the run;
       otherwise it is recorded unbound (``artifact_not_bound``)

Where the result goes
---------------------
Receipts in ``runs.jsonl`` are content-hashed (history/shard_hash.py) and a
hook session's line is re-written on every fold, so a re-run is never
written into a receipt. Each run appends one *attestation* to
``.openshard/verifications.jsonl`` naming the receipt it verifies
(``receipt_id``, else ``run_id``). Readers join the latest attestation onto
the receipt at display time (``post_session_verification``); the receipt's
own ``verification`` block -- what was observed during the session -- is
never replaced, so both stay visible side by side.

Never manufactured
------------------
Exit code 0 -> ``passed``; non-zero -> ``failed``. A check that timed out or
could not start has no exit code: it is ``unknown`` with
``check_not_completed``, never ``failed`` or ``passed``. A non-zero exit whose
output shows the project could not be set up to run the check (a dependency
or binary missing, the command not found; ``setup_failure.rerun_setup_failure``)
is ``unknown`` too, with ``verifier_setup_failed`` and the reason; when the
runner had already reported every test passing, those counts are kept on the
check as partial evidence (``reported_*``), and it is still ``unknown``. A skipped check
(blocked, or needing approval that was not given) is ``skipped``. Nothing run
at all -> ``not_run``; a documentation-only commit is ``not_run`` with
``no_checks_applicable`` (no check applies, nothing is verified). Command
output is streamed to the terminal (or discarded under ``--json``) and never
stored; the attestation carries only a path-free check label, the exit code
and the duration.

This is evidence, not policy: nothing here gates, blocks or fails anything.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import subprocess
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openshard.history.verification import (
    CHECK_FAILED,
    CHECK_PASSED,
    CHECK_SKIPPED,
    CHECK_UNKNOWN,
    MODE_CI_REPORT,
    MODE_OPENSHARD_EXECUTED,
    REASON_ARTIFACT_NOT_BOUND,
    REASON_CHECK_NOT_COMPLETED,
    REASON_CHECKS_TRUNCATED,
    SOURCE_DIRECTLY_OBSERVED,
    SOURCE_INDEPENDENTLY_VERIFIED,
    STATUS_NOT_RUN,
    STATUS_PARTIAL,
    STATUS_PASSED,
    VerificationCheck,
    aggregate_status,
    build_verification,
    parse_verification_block,
)
from openshard.verification.check_command import classify_check_command
from openshard.verification.own_runner import is_own_runner
from openshard.verification.plan import (
    CommandSafety,
    VerificationCommand,
    VerificationKind,
    VerificationSource,
    classify_command_safety,
    parse_command_to_argv,
    safe_check_label,
)
from openshard.verification.setup_failure import REPORTED_RUNNERS, ReportedTests, blocked_step
from openshard.verification.weakened_tests import KIND_EDITED, KIND_WEAKENED

ATTESTATIONS_FILENAME = "verifications.jsonl"
ATTESTATION_VERSION = 1
# What an attestation line records. A re-run is OpenShard executing checks
# itself; a CI attestation is an independent CI system's verdict on one exact
# commit (verification/ci_evidence.py). Both are appended, never rewritten.
KIND_POST_SESSION = "post_session_verification"
KIND_CI = "ci_verification"
ATTESTATION_KINDS: frozenset[str] = frozenset({KIND_POST_SESSION, KIND_CI})
MAX_EVIDENCE = 20  # newest attestations joined onto one receipt
MAX_PLANNED_CHECKS = 8
DEFAULT_TIMEOUT_SECONDS = 600.0
# The project could not be set up to run a check (setup_failure.py uses the same token).
REASON_VERIFIER_SETUP_FAILED = "verifier_setup_failed"
# The commit changed documentation only, so no check applies and none ran. The
# status stays ``not_run`` (never passed or verified); this token says why.
REASON_NO_CHECKS_APPLICABLE = "no_checks_applicable"
# A test command exited 0 but its own summary shows no test passed, or some failed (``tests_ran``).
REASON_HOLLOW_PASS = "hollow_pass"
# The change weakened the tests it was checked by, independent of permission to run commands (``weakened_tests``).
REASON_TESTS_WEAKENED = "tests_weakened"
# The tests as they were before the change fail on the changed code (``original_tests``).
REASON_ORIGINAL_TESTS_FAILED = "original_tests_failed"
ORIGINALS_NOT_RUN = "The original tests could not be run on this change"
NO_CHECKS_DOCS_ONLY = "No checks needed: documentation-only change"

ORIGIN_CONTRACT = "contract"  # the repository's configured verification contract
ORIGIN_DETECTED = "detected"  # the test command OpenShard detects for the repository
ORIGIN_OBSERVED = "observed"  # a check command the agent was observed running (opt-in)
ORIGIN_CHANGE = "change"  # selected from what the verified commit changed (verification/change_checks.py)
ORIGIN_GUARD = "guard"  # a team guard whose scope the change touched (openshard/guards/)

# Read-only checkers a contract may name without extra approval. The shared
# plan.py allowlist is left untouched (it also governs native runs); these
# are only honoured here, and never with a flag that rewrites files.
_READ_ONLY_CHECKERS: tuple[tuple[str, ...], ...] = (
    ("ruff", "check"),
    ("python", "-m", "ruff", "check"),
    ("ruff", "format", "--check"),
    ("mypy",),
    ("python", "-m", "mypy"),
    ("flake8",),
    ("pylint",),
    ("black", "--check"),
    ("tsc", "--noemit"),
    ("go", "vet"),
)
_WRITING_FLAGS = frozenset({"--fix", "--unsafe-fixes", "--write", "-w", "--fix-only"})

# ``<Tool>: <command>`` -- the shape hook capture stores for a shell command
# (adapters/claude_hooks.summarize_command). Longer names were capped there.
_OBSERVED_NAME_RE = re.compile(r"^[A-Za-z_][\w.-]{0,40}: (?P<cmd>.+)$")
_OBSERVED_COMMAND_CAP = 100  # claude_hooks._COMMAND_CAP: a command this long may be truncated
_TEST_RE = re.compile(
    r"(?:^|\s)(?:pytest|py\.test|(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?test|go\s+test|cargo\s+test|jest|vitest|"
    r"mocha|unittest|rspec|dotnet\s+test|mvn\s+test|tox|nox)(?:\s|$)",
    re.IGNORECASE,
)
_TYPECHECK_RE = re.compile(r"(?:^|\s)(?:mypy|tsc|pyright)(?:\s|$)", re.IGNORECASE)
_LINT_RE = re.compile(r"(?:^|\s)(?:ruff|flake8|pylint|eslint|black|isort|gofmt|golangci-lint|clippy|vet)(?:\s|$)",
                      re.IGNORECASE)


@dataclass
class PlannedCheck:
    name: str  # path-free display label
    argv: list[str]
    kind: str  # history/verification.py CHECK_KINDS
    origin: str
    safety: str  # safe | needs_approval | blocked
    reason: str
    cwd: str = ""  # repo-relative directory the check runs in ("" = root)
    why: str = ""  # why change-aware selection chose it
    timeout_s: float | None = None


@dataclass
class CheckRun:
    check: PlannedCheck
    status: str  # passed | failed | skipped | unknown
    exit_code: int | None = None
    duration_seconds: float | None = None
    note: str = ""
    hollow: bool = False  # exited 0 but the runner's own summary shows no pass; ``note`` says why
    setup_failed: bool = False  # the project could not be set up to run it; ``note`` says why
    # With ``setup_failed``: what the runner's own summary reported before setup failed (all passing).
    reported: ReportedTests | None = None
    started_at: str | None = None  # wall-clock UTC stamp when OpenShard started the process
    # sha256 and size of everything the check printed (stdout and stderr, as read). Proof the
    # check ran and what it said, without keeping a byte of it. None when not read in full.
    output_sha256: str | None = None
    output_bytes: int | None = None
    failed_tests: tuple[str, ...] = ()  # names only, from the runner's own summary (failed_tests.py)


class OutputDigest:
    """A running sha256 over a check's whole output; ``complete`` only once the pipe was read to its end."""

    def __init__(self) -> None:
        self._hash = hashlib.sha256()
        self.size = 0
        self.complete = False

    def update(self, chunk: bytes) -> None:
        self._hash.update(chunk)
        self.size += len(chunk)

    def hexdigest(self) -> str | None:
        return self._hash.hexdigest() if self.complete else None


@dataclass
class TreeState:
    head: str | None
    dirty: bool | None  # tracked or untracked changes; None: git could not tell
    tracked_dirty: bool | None = None  # tracked changes only
    tree: str | None = None  # HEAD's tree object id (what a clean checkout at HEAD contains)


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


def _kind_for(argv: list[str]) -> str:
    text = " ".join(argv)
    if _TEST_RE.search(text):
        return "test"
    if _TYPECHECK_RE.search(text):
        return "typecheck"
    if _LINT_RE.search(text):
        return "lint"
    return "test" if is_own_runner(argv) or classify_check_command(shlex.join(argv)).kind == "test" else "other"


def _classify(argv: list[str], source: VerificationSource) -> tuple[str, str]:
    safety, reason = classify_command_safety(argv, source)
    if safety == CommandSafety.needs_approval:
        lowered = [t.lower() for t in argv]
        writes = any(t in _WRITING_FLAGS or t.startswith("--fix=") for t in lowered)
        for prefix in _READ_ONLY_CHECKERS:
            if not writes and len(lowered) >= len(prefix) and tuple(lowered[: len(prefix)]) == prefix:
                return CommandSafety.safe.value, f"read-only checker: {' '.join(prefix)}"
    return safety.value, reason


def _planned(argv: list[str], origin: str, source: VerificationSource) -> PlannedCheck:
    safety, reason = _classify(argv, source)
    cmd = VerificationCommand(
        name="", argv=argv, kind=VerificationKind.unknown, source=source,
        safety=CommandSafety(safety), reason=reason,
    )
    return PlannedCheck(
        name=safe_check_label(cmd) or "check", argv=argv, kind=_kind_for(argv),
        origin=origin, safety=safety, reason=reason,
    )


def _contract_argvs(config: dict) -> list[list[str]]:
    """``verification_commands`` (a list of commands) or the older single ``verification_command``."""
    raw: Any = config.get("verification_commands")
    if raw is None:
        single = config.get("verification_command")
        raw = [single] if single else []
    if isinstance(raw, str):
        raw = [raw]
    out: list[list[str]] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if isinstance(item, str) and item.strip():
            out.append(parse_command_to_argv(item.strip()))
        elif isinstance(item, list) and item and all(isinstance(t, str) for t in item):
            out.append(list(item))
    return out


def observed_check_commands(entry: dict) -> list[str]:
    """Check command texts a receipt says the agent ran, when they are safe to re-read.

    Only names in the ``<Tool>: <command>`` shape qualify; a redacted name, or
    one long enough that capture may have truncated it, is never re-run
    (running a truncated command would verify something the agent never ran).
    """
    from openshard.history.verification import derive_verification

    out: list[str] = []
    for check in derive_verification(entry).checks:
        match = _OBSERVED_NAME_RE.match(check.name)
        if not match or check.kind not in ("test", "lint"):
            continue
        command = match.group("cmd").strip()
        if not command or len(command) >= _OBSERVED_COMMAND_CAP or "redact" in command.lower():
            continue
        if command not in out:
            out.append(command)
    return out


def plan_checks(
    repo_root: Path, config: dict, entry: dict | None, *, include_observed: bool = False,
) -> list[PlannedCheck]:
    """The checks ``openshard verify`` would run, in order, de-duplicated by argv."""
    planned: list[PlannedCheck] = []
    seen: set[tuple[str, ...]] = set()

    def add(argv: list[str], origin: str, source: VerificationSource) -> None:
        key = tuple(argv)
        if argv and key not in seen and len(planned) < MAX_PLANNED_CHECKS:
            seen.add(key)
            planned.append(_planned(argv, origin, source))

    for argv in _contract_argvs(config):
        add(argv, ORIGIN_CONTRACT, VerificationSource.config)
    if not planned:
        try:
            from openshard.analysis.repo import detect_test_command
            from openshard.verification.find_tests import has_python_tests

            detected = detect_test_command(repo_root)
            if detected is None and has_python_tests(repo_root):
                detected = "python -m pytest"
        except Exception:
            detected = None
        if detected:
            add(parse_command_to_argv(detected), ORIGIN_DETECTED, VerificationSource.detected)
    if include_observed and entry is not None:
        for command in observed_check_commands(entry):
            add(parse_command_to_argv(command), ORIGIN_OBSERVED, VerificationSource.user)
    return planned


def plan_commit_checks(
    repo_root: Path, config: dict, entry: dict | None, commit: str, base: str | None,
) -> list[PlannedCheck]:
    """The checks for verifying one exact *commit*.

    The repository's configured contract still wins: when it names commands,
    those are the required checks. Otherwise the checks come from what the
    change touched (``change_checks.select_checks``). A documentation-only
    change plans nothing (``docs_only_commit``); any other change that calls
    for no check (an unknown stack) falls back to the repository's detected
    test command. A change-selected check is OpenShard's own command built
    from a fixed script name, so it is ``safe`` unless the shared rules block
    it or the change rewrote that check's own definition (``needs_approval``).
    """
    return plan_commit(repo_root, config, entry, commit, base)[0]


_KEEP_FIRST = {"test": 0, "typecheck": 1, "build": 2, "lint": 3}


def docs_only_commit(repo_root: Path, config: dict, commit: str, base: str | None) -> bool:
    """Whether verifying *commit* needs no check: it changed documentation only and no contract is configured.

    A configured contract always runs. When git cannot list the change it is
    not docs-only, so the normal selection applies. Never raises.
    """
    if _contract_argvs(config):
        return False
    from openshard.verification.change_checks import changed_paths, docs_only

    try:
        return docs_only(changed_paths(repo_root, base, commit))
    except Exception:
        return False


def plan_commit(
    repo_root: Path, config: dict, entry: dict | None, commit: str, base: str | None,
) -> tuple[list[PlannedCheck], bool]:
    """``plan_commit_checks`` plus whether selected checks were dropped to stay within ``MAX_PLANNED_CHECKS``.

    When the change calls for more checks than the cap, tests are kept first,
    then typecheck, build and lint, so a cap can never leave a change
    "verified" by lint alone; the caller records the run as incomplete.
    """
    guards, guards_incomplete = _guard_checks(repo_root, commit, base)
    if _contract_argvs(config):
        return (plan_checks(repo_root, config, entry) + guards,
                len(_contract_argvs(config)) > MAX_PLANNED_CHECKS or guards_incomplete)
    if docs_only_commit(repo_root, config, commit, base):
        return guards, guards_incomplete
    from openshard.verification.change_checks import select_checks, suite_exists

    try:
        selected = select_checks(repo_root, commit, base)
    except Exception:
        selected = []
    truncated = len(selected) > MAX_PLANNED_CHECKS
    if truncated:
        kept = sorted(range(len(selected)), key=lambda i: (_KEEP_FIRST.get(selected[i].kind, 4), i))[:MAX_PLANNED_CHECKS]
        selected = [selected[i] for i in sorted(kept)]
    planned: list[PlannedCheck] = []
    for check in selected:
        argv = list(check.argv)
        shared, shared_reason = classify_command_safety(argv, VerificationSource.detected)
        if shared == CommandSafety.blocked:
            safety, reason = CommandSafety.blocked.value, shared_reason
        elif check.safety_override:
            safety, reason = check.safety_override, check.override_reason
        else:
            safety, reason = CommandSafety.safe.value, "selected by OpenShard for this change"
        planned.append(PlannedCheck(
            name=check.label, argv=argv, kind=check.kind, origin=ORIGIN_CHANGE, safety=safety,
            reason=reason, cwd=check.cwd, why=check.why,
        ))
    if not planned:
        planned = plan_checks(repo_root, {}, entry)
        if any(c.argv[1:3] == ["-m", "pytest"] for c in planned) and not suite_exists(repo_root, commit):
            planned = []
    return planned + guards, truncated or guards_incomplete


def _guard_checks(repo_root: Path, commit: str, base: str | None) -> tuple[list[PlannedCheck], bool]:
    """The team guards *commit* calls for (``openshard/guards``), and whether that list is incomplete.

    Guards run in addition to the contract or change-selected checks, never
    instead of them. When guards exist but could not all be planned, the run
    is recorded as incomplete rather than verified without them.
    """
    from openshard.guards.plan import plan_guard_checks
    from openshard.verification.change_checks import changed_paths

    try:
        changed = changed_paths(repo_root, base, commit)
    except Exception:
        changed = None
    plan = plan_guard_checks(repo_root, commit, base, changed)
    return plan.checks, plan.truncated or plan.failed or bool(plan.errors)


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


Runner = Callable[..., Any]


def tree_state(repo_root: Path) -> TreeState:
    from openshard.util.git import run_git

    head = run_git(repo_root, ["rev-parse", "HEAD"])
    status = run_git(repo_root, ["status", "--porcelain", "--untracked-files=normal"])
    head_sha = head.strip().lower() if head and re.fullmatch(r"[0-9a-fA-F]{40,64}", head.strip()) else None
    dirty: bool | None = None
    tracked_dirty: bool | None = None
    if status is not None:
        # OpenShard's own state never makes the tree "dirty" for binding purposes.
        lines = [ln for ln in status.splitlines() if ln.strip() and ".openshard/" not in ln.replace("\\", "/")]
        dirty = bool(lines)
        tracked_dirty = any(not ln.startswith("??") for ln in lines)
    return TreeState(head=head_sha, dirty=dirty, tracked_dirty=tracked_dirty,
                     tree=commit_tree(repo_root, head_sha) if head_sha else None)


def commit_tree(repo_root: Path, sha: str) -> str | None:
    """The tree object id of commit *sha*, or None when git cannot tell.

    Two commits with the same tree have identical content, so evidence bound
    to one also describes the other (a squash merge, a rebased or amended
    commit); lookups that use this say so (``match: tree``).
    """
    from openshard.util.git import run_git

    out = (run_git(repo_root, ["rev-parse", "--verify", "--quiet", f"{sha}^{{tree}}"]) or "").strip().lower()
    return out if re.fullmatch(r"[0-9a-f]{40,64}", out) else None


# What a check must never inherit: the live agent session and workspace it was
# started from, and the Platform connection. The automatic re-check is started
# by the capture service, which Claude Code launched with CLAUDE_PROJECT_DIR set
# to the real workspace; a checked project's tests that run Openshard hooks would
# otherwise record fake Receipts into that workspace, under the live session.
_SESSION_ENV = frozenset({
    "CLAUDE_PROJECT_DIR", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_REMOTE_SESSION_ID",
    "OPENSHARD_TASK_ID", "OPENSHARD_PARENT_TASK_ID", "OPENSHARD_CORRELATION_CONTEXT", "OPENSHARD_CAPTURE_PORT",
    "OPENSHARD_SESSION_HOME",
})
_SESSION_ENV_PREFIXES = ("OPENSHARD_CONNECTED_", "OPENSHARD_PLATFORM_", "OPENSHARD_REMOTE_", "OPENSHARD_GATE_")


def check_environment(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The environment a check runs in: OpenShard's own, plus *extra*, minus what must not cross over.

    A venv's ``python.exe`` on Windows sets ``__PYVENV_LAUNCHER__``; a child
    interpreter that inherits it adopts *that* venv's site-packages. A
    project's own ``.venv`` Python would then test against OpenShard's
    packages instead of the project's -- so the hint never crosses over.
    Nor does the live session, workspace or Platform connection
    (``_SESSION_ENV``), and a check never starts another automatic re-check.
    """
    import os

    env = {k: v for k, v in os.environ.items()
           if k != "__PYVENV_LAUNCHER__" and k not in _SESSION_ENV and not k.startswith(_SESSION_ENV_PREFIXES)}
    env["OPENSHARD_NO_AUTO_VERIFY"] = "1"
    # Bytecode a repository tracks by accident would change as the check runs,
    # and a passing run would no longer be tied to its commit.
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(extra or {})
    return env


def _kill_tree(proc: subprocess.Popen) -> None:
    """Stop *proc* and everything it started (a check is often ``pnpm.cmd`` -> node -> vitest workers)."""
    import os
    import signal
    import sys

    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],  # noqa: S603,S607 - fixed argv
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=30, check=False)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
        proc.wait(timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass


def run_process_tree(argv: list[str], *, cwd: Path, timeout: float, check: bool = False, **kwargs: Any) -> Any:
    """``subprocess.run`` for checks, except that a timeout stops the whole process tree, not just its head.

    Output is never captured here (it is streamed or discarded), so waiting
    cannot deadlock on a full pipe. Raises ``TimeoutExpired`` like ``run``.
    """
    import sys

    if sys.platform == "win32":
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(argv, cwd=cwd, **kwargs)  # noqa: S603 - argv list, no shell
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        raise
    return proc


OUTPUT_HEAD_BYTES = 16_000
OUTPUT_TAIL_BYTES = 48_000


def run_check_process(argv: list[str], *, cwd: Path, timeout: float, echo: bool,
                      env: dict[str, str] | None = None,
                      digest: OutputDigest | None = None) -> tuple[Any, str]:
    """``run_process_tree`` with output read through a pipe: ``(process, bounded output)``.

    Output is echoed to the terminal as it arrives when *echo*, and the first
    ``OUTPUT_HEAD_BYTES`` and last ``OUTPUT_TAIL_BYTES`` are kept only so the
    caller can tell "could not run" from "failed"; it is never stored.
    *digest*, when given, hashes every byte read and is marked complete only
    when the pipe reached its end. Raises ``TimeoutExpired`` like ``run``.
    """
    import os
    import sys
    import threading

    kwargs: dict[str, Any] = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "env": env}
    if not echo:
        kwargs["stdin"] = subprocess.DEVNULL
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
    else:
        kwargs["start_new_session"] = True
    head = bytearray()
    tail = bytearray()
    proc = subprocess.Popen(argv, cwd=cwd, **kwargs)  # noqa: S603 - argv list, no shell

    def pump() -> None:
        out = getattr(sys.stdout, "buffer", None)
        if proc.stdout is None:
            return
        fd = proc.stdout.fileno()
        try:
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    if digest is not None:
                        digest.complete = True
                    return
                if digest is not None:
                    digest.update(chunk)
                if echo:
                    try:
                        if out is not None:
                            out.write(chunk)
                        else:
                            sys.stdout.write(chunk.decode("utf-8", "replace"))
                        sys.stdout.flush()
                    except (OSError, ValueError):
                        pass
                room = OUTPUT_HEAD_BYTES - len(head)
                if room > 0:
                    head.extend(chunk[:room])
                    chunk = chunk[room:]
                tail.extend(chunk)
                if len(tail) > OUTPUT_TAIL_BYTES:
                    del tail[: len(tail) - OUTPUT_TAIL_BYTES]
        except (OSError, ValueError):
            return

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        reader.join(timeout=5)
        raise
    # A process the check left running may hold the pipe open; never wait on it for long.
    reader.join(timeout=10)
    if not reader.is_alive() and proc.stdout is not None:
        proc.stdout.close()
    return proc, (bytes(head) + bytes(tail)).decode("utf-8", "replace")


def _setup_failed_run(check: PlannedCheck, code: int, duration: float, setup: str, output: str | None,
                      *, started_at: str | None = None) -> CheckRun:
    """An ``unknown`` check whose project could not be set up, keeping any all-passing test counts it reported."""
    from openshard.verification.setup_failure import (
        reported_test_results,
        rerun_partial_reason,
        rerun_setup_reason,
    )

    reported = reported_test_results(output)
    note = rerun_partial_reason(reported, setup) if reported else rerun_setup_reason(setup)
    return CheckRun(check, CHECK_UNKNOWN, exit_code=code, duration_seconds=duration, note=note,
                    setup_failed=True, reported=reported, started_at=started_at)


def run_checks(
    planned: list[PlannedCheck],
    repo_root: Path,
    *,
    approve: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    stream: bool = True,
    runner: Runner | None = None,
    on_start: Callable[[PlannedCheck], None] | None = None,
    env: dict[str, str] | None = None,
) -> list[CheckRun]:
    """Run each planned check that its safety class allows. Never raises.

    *env* adds variables to the inherited environment (an isolated copy's
    ``PYTHONPATH``). A check runs in ``repo_root / check.cwd``. A custom
    *runner* may return an object with a ``stdout`` string, which is read the
    same way as a real check's output.
    """
    from openshard.verification.commit_checkout import resolve_tool
    from openshard.verification.failed_tests import failing_test_ids
    from openshard.verification.setup_failure import rerun_setup_failure
    from openshard.verification.tests_ran import not_a_pass

    results: list[CheckRun] = []
    for check in planned:
        if check.safety == CommandSafety.blocked.value:
            results.append(CheckRun(check, CHECK_SKIPPED, note=f"blocked: {check.reason}"))
            continue
        if check.safety == CommandSafety.needs_approval.value and not approve:
            results.append(CheckRun(check, CHECK_SKIPPED, note="needs approval (re-run with --approve)"))
            continue
        argv = resolve_tool(check.argv) if runner is None else list(check.argv)
        if argv is None:
            results.append(CheckRun(check, CHECK_UNKNOWN, note="executable not found; not run"))
            continue
        cwd = repo_root / check.cwd if check.cwd else repo_root
        limit = min(timeout, check.timeout_s) if check.timeout_s is not None else timeout
        if check.origin == ORIGIN_GUARD and not cwd.resolve().is_relative_to(repo_root.resolve()):
            results.append(CheckRun(check, CHECK_SKIPPED, note="guard directory outside repository"))
            continue
        if not cwd.is_dir():
            results.append(CheckRun(check, CHECK_UNKNOWN, note="its directory does not exist at this commit"))
            continue
        if on_start is not None:
            on_start(check)
        io: dict[str, Any] = {} if stream else {
            "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
        }
        io["env"] = check_environment(env)
        started_at = _now()
        started = time.monotonic()
        output: str | None = None
        digest = OutputDigest()
        try:
            if runner is None:
                proc, output = run_check_process(argv, cwd=cwd, timeout=limit, echo=stream, env=io["env"],
                                                 digest=digest)
            else:
                proc = runner(argv, cwd=cwd, timeout=limit, check=False, **io)
                raw_out = getattr(proc, "stdout", None)
                output = raw_out if isinstance(raw_out, str) else None
                if output is not None:
                    digest.update(output.encode("utf-8"))
                    digest.complete = True
        except subprocess.TimeoutExpired:
            results.append(CheckRun(
                check, CHECK_UNKNOWN, duration_seconds=round(time.monotonic() - started, 2),
                note=f"timed out after {limit:g}s; no exit code", started_at=started_at,
            ))
            continue
        except OSError as exc:
            results.append(CheckRun(check, CHECK_UNKNOWN, note=f"could not start ({type(exc).__name__})",
                                    started_at=started_at))
            continue
        code = getattr(proc, "returncode", None)
        duration = round(time.monotonic() - started, 2)
        if not isinstance(code, int) or isinstance(code, bool):
            results.append(CheckRun(check, CHECK_UNKNOWN, duration_seconds=duration, note="no exit code",
                                    started_at=started_at))
            continue
        setup = rerun_setup_failure(code, output) if code != 0 else None
        if setup is not None:
            # The project could not be set up to run it: no verdict on the change.
            results.append(_setup_failed_run(check, code, duration, setup, output, started_at=started_at))
            continue
        hollow = not_a_pass(output) if code == 0 and check.kind == "test" else None
        if hollow is not None:
            results.append(CheckRun(check, CHECK_UNKNOWN, exit_code=code, duration_seconds=duration, note=hollow,
                                    started_at=started_at, hollow=True))
            continue
        results.append(CheckRun(
            check, CHECK_PASSED if code == 0 else CHECK_FAILED, exit_code=code, duration_seconds=duration,
            started_at=started_at, output_sha256=digest.hexdigest(),
            output_bytes=digest.size if digest.complete else None,
            failed_tests=tuple(failing_test_ids(output)) if code else (),
        ))
    return results


# ---------------------------------------------------------------------------
# Attestation
# ---------------------------------------------------------------------------


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _optional(key: str, value: dict | None) -> dict:
    return {key: value} if value else {}


def _earned(status: str, results: list[CheckRun], test_changes: dict | None, original: dict | None,
            incomplete: list[str]) -> str:
    """*status*, held back when no test really passed, the change weakened its own tests, or the originals fail."""
    if any(r.hollow for r in results):
        incomplete.append(REASON_HOLLOW_PASS)
    if status != STATUS_PASSED:
        return status
    held = []
    if (test_changes or {}).get("kind") == KIND_WEAKENED:
        held.append(REASON_TESTS_WEAKENED)
    if (original or {}).get("status") == "failed":
        held.append(REASON_ORIGINAL_TESTS_FAILED)
    incomplete.extend(held)
    return STATUS_PARTIAL if held else status


def _held_reason(reason: str, incomplete: list[str], test_changes: dict | None, original: dict | None) -> str:
    if (original or {}).get("status") == "not_run":
        reason = f"{reason} {ORIGINALS_NOT_RUN}."
    if REASON_ORIGINAL_TESTS_FAILED in incomplete:
        reason = f"The tests as they were before this change fail on the new code. {reason}"
    if REASON_TESTS_WEAKENED in incomplete:
        reason = f"This change weakened its own tests: {(test_changes or {}).get('message')}. {reason}"
    return reason


def build_attestation(
    entry: dict | None,
    results: list[CheckRun],
    *,
    before: TreeState,
    after: TreeState,
    started_at: str,
    completed_at: str,
    commit: str | None = None,
    checkout: dict | None = None,
    truncated: bool = False,
    snapshot: dict | None = None,
    no_checks_applicable: bool = False,
    test_changes: dict | None = None,
    original_tests: dict | None = None,
    tests_compared: bool = False,
) -> dict:
    """One ``verifications.jsonl`` line: what OpenShard ran, saw, and against which tree.

    With *commit* (``openshard verify --commit``) the result binds only when
    the tree that ran was exactly that commit; *checkout* says where it ran.
    With *snapshot* (``snapshot_run``: a copy of uncommitted changes) the
    result is never bound to a commit, however clean the copy was: nobody
    merges a snapshot. Its ``tree`` and ``base`` are recorded as they are.
    *no_checks_applicable* (a documentation-only commit, nothing planned)
    records ``not_run`` with ``no_checks_applicable``: nothing ran, so nothing
    is bound or verified. *test_changes* keeps a would-be pass
    ``partial`` when the change weakened its own tests; so does
    *original_tests* when the tests as they were before the change fail on it.
    *tests_compared* says both were looked at (a run of a commit or a snapshot
    always looks), so a pass can answer an earlier one that was held back.
    """
    checks = [_attested_check(r) for r in results]
    incomplete: list[str] = []
    if no_checks_applicable and not results:
        incomplete.append(REASON_NO_CHECKS_APPLICABLE)
    # Bound only when what ran was exactly a commit: no change of any kind
    # before the run (an untracked file could be under test), and afterwards
    # the same HEAD with no *tracked* change. Untracked files a check itself
    # writes (caches, reports) do not change what was tested.
    after_tracked = after.tracked_dirty if after.tracked_dirty is not None else after.dirty
    bound = (
        before.head is not None
        and before.dirty is False
        and after_tracked is False
        and after.head == before.head
        and (commit is None or before.head.startswith(commit.lower()))
        and snapshot is None
    )
    if not bound:
        incomplete.append(REASON_ARTIFACT_NOT_BOUND)
    if any(r.status == CHECK_UNKNOWN for r in results):
        incomplete.append(REASON_CHECK_NOT_COMPLETED)
    if any(r.setup_failed for r in results):
        incomplete.append(REASON_VERIFIER_SETUP_FAILED)
    status = _commit_verdict(aggregate_status(checks) if checks else STATUS_NOT_RUN, results,
                             commit=commit, truncated=truncated, incomplete=incomplete)
    status = _earned(status, results, test_changes, original_tests, incomplete)
    durations = [r.duration_seconds for r in results if r.duration_seconds is not None]
    ran = [r for r in results if r.status != CHECK_SKIPPED]
    reason = _attestation_reason(results, bound, before, snapshot=snapshot is not None,
                                 no_checks_applicable=no_checks_applicable)
    reason = _held_reason(reason, incomplete, test_changes, original_tests)
    block = build_verification(
        source=SOURCE_DIRECTLY_OBSERVED,
        observation_mode=MODE_OPENSHARD_EXECUTED,
        checks=[c.to_dict() for c in checks],
        status=status,
        started_at=started_at,
        completed_at=completed_at,
        duration_seconds=round(sum(durations), 2) if durations else None,
        exit_code=ran[0].exit_code if len(ran) == 1 else None,
        artifact_sha=before.head if bound else None,
        reason=reason,
        incomplete_reasons=incomplete,
    )
    entry = entry or {}
    return {
        "version": ATTESTATION_VERSION,
        "attestation_id": f"vat_{uuid.uuid4().hex}",
        "kind": KIND_POST_SESSION,
        "created_at": completed_at,
        "receipt_id": entry.get("receipt_id") if isinstance(entry.get("receipt_id"), str) else None,
        "run_id": entry.get("run_id") if isinstance(entry.get("run_id"), str) else None,
        "shard_id": entry.get("shard_id") if isinstance(entry.get("shard_id"), str) else None,
        "executor": entry.get("executor") if isinstance(entry.get("executor"), str) else None,
        "tree": {
            "head": before.head, "dirty": before.dirty,
            "head_after": after.head, "dirty_after": after.dirty, "tracked_dirty_after": after.tracked_dirty,
        },
        "checks": [_check_row(r) for r in results],
        **({"commit": commit.lower()} if commit else {}),
        # The tree of the bound commit, so the result still names the content after a squash or rewrite.
        **({"tree_oid": before.tree} if bound and before.tree else {}),
        **({"checkout": checkout} if checkout else {}),
        **_snapshot_fields(snapshot),
        **_optional("test_changes", test_changes),
        **_optional("original_tests", original_tests),
        **({"tests_compared": True} if tests_compared else {}),
        "raw_output_stored": False,
        "verification": block,
    }


def _snapshot_fields(snapshot: dict | None) -> dict:
    """The attestation's ``snapshot`` entry (its ``tree`` and ``base``) when the run checked a copy of uncommitted changes."""
    if not snapshot:
        return {}
    return {"snapshot": {k: snapshot[k] for k in ("tree", "base") if isinstance(snapshot.get(k), str)}}


def _attestation_reason(results: list[CheckRun], bound: bool, before: TreeState, *, snapshot: bool,
                        no_checks_applicable: bool) -> str:
    """The attestation's reason: a documentation-only commit that planned nothing says so; otherwise ``_reason``."""
    if no_checks_applicable and not results:
        return f"{NO_CHECKS_DOCS_ONLY}; OpenShard ran nothing."
    return _reason(results, bound, before, snapshot=snapshot)


def _attested_check(r: CheckRun) -> VerificationCheck:
    """The verification-block check for *r*: outcome, timing, and setup failure with any reported counts."""
    check = VerificationCheck(name=r.check.name, status=r.status, kind=r.check.kind, exit_code=r.exit_code,
                              duration_seconds=r.duration_seconds, started_at=r.started_at,
                              output_sha256=r.output_sha256, output_bytes=r.output_bytes,
                              origin=ORIGIN_GUARD if r.check.origin == ORIGIN_GUARD else None)
    if r.setup_failed:
        # Unknown, never failed: the exit code belongs to the setup (VerificationCheck.to_dict keeps the rule).
        check.setup_failed = True
        if r.reported is not None:
            check.reported_runner = r.reported.runner
            check.reported_passed = r.reported.passed
            check.reported_failed = r.reported.failed
            check.reported_skipped = r.reported.skipped
    return check


def _check_row(r: CheckRun) -> dict:
    """One attestation ``checks`` row: label, origin, safety, note, and any reported test counts."""
    row: dict[str, Any] = {"name": r.check.name, "origin": r.check.origin, "safety": r.check.safety,
                           "note": r.note[:200]}
    if r.check.why:
        row["why"] = r.check.why[:200]
    if r.check.cwd:
        row["cwd"] = r.check.cwd
    if r.setup_failed and r.reported is not None:
        # Counts from the runner's own summary, never its output; the check itself stays ``unknown``.
        row.update(reported_runner=r.reported.runner, reported_passed=r.reported.passed,
                   reported_failed=r.reported.failed, reported_skipped=r.reported.skipped)
    return row


def _reported_tests(item: dict) -> dict | None:
    """The first re-run check's well-formed, all-passing ``reported_*`` counts, or None."""
    rows = item.get("checks")
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("reported_runner") not in REPORTED_RUNNERS:
            continue
        counts = [n for n in (row.get(k) for k in ("reported_passed", "reported_failed", "reported_skipped"))
                  if isinstance(n, int) and not isinstance(n, bool) and n >= 0]
        if len(counts) == 3 and counts[0] > 0 and counts[1] == 0:
            return {"runner": row["reported_runner"], "passed": counts[0], "failed": 0, "skipped": counts[2]}
    return None


def _commit_verdict(status: str, results: list[CheckRun], *, commit: str | None, truncated: bool,
                    incomplete: list[str]) -> str:
    """A commit is verified only by every check its change called for.

    A check dropped by the cap, or skipped (blocked, or needing approval
    because the change rewrote it), leaves a would-be pass ``partial`` and the
    evidence incomplete. Appends to *incomplete*; returns the status.
    """
    skipped = commit is not None and any(r.status == CHECK_SKIPPED for r in results)
    if truncated:
        incomplete.append(REASON_CHECKS_TRUNCATED)
    if skipped:
        incomplete.append(REASON_CHECK_NOT_COMPLETED)
    return STATUS_PARTIAL if status == STATUS_PASSED and (truncated or skipped) else status


def _reason(results: list[CheckRun], bound: bool, before: TreeState, *, snapshot: bool = False) -> str:
    if not results:
        return "OpenShard found no approved check to run."
    ran = sum(1 for r in results if r.status in (CHECK_PASSED, CHECK_FAILED))
    setup = next((r for r in results if r.setup_failed), None)
    if setup is not None:
        # The first such reason leads: it is why the outcome is unknown.
        lead = setup.note.rstrip(".") + "."
        if ran == 0:
            return lead
        return f"{lead} OpenShard read the exit codes of {ran} of {len(results)} check(s)."
    parts = [f"OpenShard ran {ran} of {len(results)} check(s) and read their exit codes"]
    if bound:
        parts.append(f"on clean commit {before.head[:12] if before.head else ''}")
    elif snapshot:
        parts.append("on a private copy of the uncommitted changes (not bound to a commit)")
    elif before.dirty:
        parts.append("on a working tree with uncommitted changes (not bound to a commit)")
    else:
        parts.append("(not bound to a commit)")
    return " ".join(parts) + "."


def attestations_path(repo_root: Path) -> Path:
    return repo_root / ".openshard" / ATTESTATIONS_FILENAME


def record_attestation(repo_root: Path, attestation: dict) -> Path:
    from openshard.history.jsonl_store import append_jsonl

    path = attestations_path(repo_root)
    append_jsonl(path, attestation)
    # A sealed Receipt whose projection this changes gets a chained re-seal
    # (docs/signing.md). Never raises, never blocks the write.
    try:
        from openshard.history.receipt_signing import reseal_after_attestation

        reseal_after_attestation(path.parent, attestation)
    except Exception:  # signing is never allowed to fail the attestation it follows
        pass
    return path


_PLAIN_REF = re.compile(r"[A-Za-z0-9_:.+-]+")


def _plain_ref(entry: dict | None) -> str | None:
    """The one id an attestation can name *entry* by, when JSON spells it only as itself or with ``\\u``."""
    ref = (entry.get("receipt_id") or entry.get("run_id")) if entry is not None else None
    return ref if isinstance(ref, str) and _PLAIN_REF.fullmatch(ref) else None


def load_attestations(history_dir: Path, entry: dict | None = None) -> list[dict]:
    """Every well-formed attestation next to ``runs.jsonl`` (*history_dir* is ``.openshard``). Never raises.

    With *entry*, those that cannot name it may be left out, unparsed: what
    ``evidence_for_entry`` and the other per-entry readers pick is the same.
    """
    path = history_dir / ATTESTATIONS_FILENAME
    ref = _plain_ref(entry)
    out: list[dict] = []
    try:
        if not path.is_file():
            return out
        with path.open("r", encoding="utf-8") as fh:
            for raw in fh:
                if ref is not None and ref not in raw and "\\u" not in raw:
                    continue
                try:
                    item = json.loads(raw)
                except (json.JSONDecodeError, ValueError):
                    continue
                if isinstance(item, dict) and item.get("kind") in ATTESTATION_KINDS:
                    out.append(item)
    except OSError:
        return out
    return out


def commit_attested(attestations: list[dict], entry: dict, commit: str) -> bool:
    """Whether an OpenShard re-run of exactly *commit* is already recorded for *entry*."""
    sha = commit.lower()
    return any(
        isinstance(item, dict) and item.get("kind") == KIND_POST_SESSION
        and item.get("commit") == sha and _names_entry(entry, item)
        for item in attestations
    )


def _names_entry(entry: dict, item: dict) -> bool:
    rid = entry.get("receipt_id") if isinstance(entry.get("receipt_id"), str) else None
    run_id = entry.get("run_id") if isinstance(entry.get("run_id"), str) else None
    return bool((rid and item.get("receipt_id") == rid) or (not rid and run_id and item.get("run_id") == run_id))


def evidence_for_entry(entry: dict, attestations: list[dict]) -> list[dict]:
    """Every attestation naming *entry* (by ``receipt_id``, else ``run_id``), oldest first, validated.

    This is the Shard's later-evidence history: each ``openshard verify``
    re-run and each CI verdict, in the order they were recorded. Nothing is
    merged or dropped except beyond the newest ``MAX_EVIDENCE``.
    """
    matched = [item for item in attestations if isinstance(item, dict) and _names_entry(entry, item)]
    return [summarize_attestation(item) for item in matched[-MAX_EVIDENCE:]]


class AttestationIndex:
    """*attestations* by the id they name, for joining them onto a whole listing.

    ``evidence_for_entry`` reads every attestation given to it, and automatic
    re-runs leave about one per Receipt. Give it ``naming(entry)`` instead of
    the full list: a superset of what names *entry*, in recorded order, so it
    still decides and its answer is the same. A list changed later needs a new
    index.
    """

    def __init__(self, attestations: list[dict]) -> None:
        self._by_id: dict[tuple[str, str], list[dict]] = {}
        for item in attestations:
            if not isinstance(item, dict):
                continue
            for key in ("receipt_id", "run_id"):
                if isinstance(item.get(key), str):
                    self._by_id.setdefault((key, item[key]), []).append(item)

    def naming(self, entry: dict) -> list[dict]:
        """The attestations that may name *entry*: by its ``receipt_id``, else its ``run_id``."""
        for key in ("receipt_id", "run_id"):
            value = entry.get(key)
            if isinstance(value, str) and value:
                return self._by_id.get((key, value), [])
        return []


def latest_for_entry(entry: dict, attestations: list[dict]) -> dict | None:
    """The later evidence recorded for *entry*, or None when there is none.

    The top-level ``attestation_id`` / ``created_at`` / ``verification`` are
    the newest OpenShard re-run (None when only CI evidence exists);
    ``evidence`` is the full history from ``evidence_for_entry``.
    """
    evidence = evidence_for_entry(entry, attestations)
    if not evidence:
        return None
    reruns = [item for item in evidence if item.get("kind") == KIND_POST_SESSION]
    latest = reruns[-1] if reruns else {
        "attestation_id": None, "created_at": None, "kind": None, "verification": None,
    }
    return {**latest, "evidence": evidence}


_CI_TOKEN_RE = re.compile(r"^[a-z_]{1,48}$")


def summarize_attestation(item: dict) -> dict:
    """The receipt-facing projection of an attestation; its block is re-validated on read."""
    ev = parse_verification_block(item.get("verification"))
    kind = KIND_CI if item.get("kind") == KIND_CI else KIND_POST_SESSION
    if kind == KIND_CI:
        # A CI verdict counts only as an independent report bound to a commit.
        if (
            ev.source != SOURCE_INDEPENDENTLY_VERIFIED
            or ev.observation_mode != MODE_CI_REPORT
            or not ev.artifact_sha
        ):
            ev.status = "unknown"
            ev.mark_incomplete("malformed_verification_block")
    elif ev.source != SOURCE_DIRECTLY_OBSERVED or ev.observation_mode != MODE_OPENSHARD_EXECUTED:
        # Only an OpenShard-executed block can be surfaced as a re-run; anything
        # else in this file is unreadable, never promoted.
        ev.status = "unknown"
        ev.mark_incomplete("malformed_verification_block")
    summary: dict[str, Any] = {
        "attestation_id": item.get("attestation_id") if isinstance(item.get("attestation_id"), str) else None,
        "created_at": item.get("created_at") if isinstance(item.get("created_at"), str) else None,
        "kind": kind,
        "verification": ev.to_dict(),
    }
    if kind == KIND_CI:
        raw_ci = item.get("ci")
        ci: dict = raw_ci if isinstance(raw_ci, dict) else {}
        summary["ci"] = {
            key: ci.get(key) if isinstance(ci.get(key), str) and _CI_TOKEN_RE.match(ci[key]) else None
            for key in ("provider", "binding", "outcome")
        }
    elif ev.status == "unknown" and REASON_VERIFIER_SETUP_FAILED in ev.incomplete_reasons:
        # Partial evidence beside an unknown outcome: never part of the verdict
        # and not sent to the Platform (``sync/evidence.py`` projects named keys only).
        reported = _reported_tests(item)
        if reported is not None:
            summary["reported_tests"] = reported
    if kind == KIND_POST_SESSION and isinstance(item.get("test_changes"), dict):
        summary["test_changes"] = _test_changes_summary(item["test_changes"])
    if kind == KIND_POST_SESSION and isinstance(item.get("original_tests"), dict):
        summary["original_tests"] = _original_tests_summary(item["original_tests"])
    if kind == KIND_POST_SESSION and ev.status == STATUS_PASSED and not _compared_tests(item, summary):
        summary["tests_compared"] = False
    return summary


def _compared_tests(item: dict, summary: dict) -> bool:
    """Whether this run asked what the change did to its tests, and got an answer."""
    asked = item.get("tests_compared") is True or bool(item.get("commit")) or isinstance(item.get("snapshot"), dict)
    return asked and (summary.get("original_tests") or {}).get("status") != "not_run"


def _original_tests_summary(raw: dict) -> dict:
    """The recorded ``original_tests`` with its status and test names re-checked on read."""
    from openshard.verification.failed_tests import MAX_FAILED_TESTS, safe_test_id
    from openshard.verification.original_tests import NOT_RUN, STATUSES

    names = raw.get("failed_tests")
    safe = [t for t in map(safe_test_id, names if isinstance(names, list) else []) if t]
    return {"status": raw["status"] if raw.get("status") in STATUSES else NOT_RUN, "failed_tests": safe[:MAX_FAILED_TESTS]}


def _test_changes_summary(raw: dict) -> dict:
    """The recorded ``test_changes`` with its text and paths re-checked on read."""
    from openshard.history.receipt_evidence import unsafe_text

    message = raw.get("message")
    safe = isinstance(message, str) and not unsafe_text(message)
    return {"kind": KIND_EDITED if raw.get("kind") == KIND_EDITED else KIND_WEAKENED,
            "message": message[:300] if safe and isinstance(message, str) else "the tests changed"}


def result_detail(result: CheckRun) -> str:
    """The CLI's parenthetical for one check: its exit code, else its note; both when setup failed."""
    if result.setup_failed or result.hollow:
        return result.note + (f"; exit {result.exit_code}" if result.exit_code is not None else "")
    return f"exit {result.exit_code}" if result.exit_code is not None else result.note


def _setup_failed_text(reported: object, reason: object) -> str:
    """``partial — 69/69 tests passed (vitest); Electron step couldn't run``, else the plain could-not-run text."""
    if not isinstance(reported, dict):
        return "Could not run (project setup failed)"
    passed, failed, skipped = reported.get("passed"), reported.get("failed"), reported.get("skipped")
    extra = f", {skipped} skipped" if skipped else ""
    step = blocked_step(reason if isinstance(reason, str) else None)
    return (f"partial — {passed}/{(passed or 0) + (failed or 0)} tests passed{extra} ({reported.get('runner')}); "
            f"{step} couldn't run")


def display_heading(summary: dict | None) -> str:
    """The label before ``display_line``: never "Re-verified" for a re-run that had nothing to check."""
    v = (summary or {}).get("verification") or {}
    if REASON_NO_CHECKS_APPLICABLE in (v.get("incomplete_reasons") or []):
        return "Re-check"
    return "Re-verified"


def timeout_hint(results: list[CheckRun], timeout: float) -> str | None:
    """Plain words for a check stopped by the time limit, naming ``--timeout``; None when none timed out."""
    timed_out = [r.check.name for r in results if r.status == CHECK_UNKNOWN and r.note.startswith("timed out")]
    if not timed_out:
        return None
    names = ", ".join(timed_out[:3]) + (f" and {len(timed_out) - 3} more" if len(timed_out) > 3 else "")
    were = "were" if len(timed_out) > 1 else "was"
    return (f"{names} timed out after {timeout:g}s and {were} stopped, so the outcome is unknown "
            f"(not passed, not failed). To allow longer, re-run with --timeout SECONDS "
            f"(for example --timeout {max(timeout * 3, 1800):g}).")


def display_line(summary: dict) -> str:
    """``2/2 passed @ 1a2b3c4d5e6f (OpenShard re-run)`` -- one receipt row."""
    v = summary.get("verification") or {}
    status = v.get("status")
    attempted = v.get("checks_attempted") or 0
    passed = v.get("checks_passed") or 0
    if status == STATUS_NOT_RUN and REASON_NO_CHECKS_APPLICABLE in (v.get("incomplete_reasons") or []):
        return f"{NO_CHECKS_DOCS_ONLY} (nothing run; not verified)"
    if status == STATUS_NOT_RUN:
        text = "Nothing run"
    elif status == "unknown" and REASON_VERIFIER_SETUP_FAILED in (v.get("incomplete_reasons") or []):
        text = _setup_failed_text(summary.get("reported_tests"), v.get("reason"))
    elif status in ("passed", "failed", "partial") and attempted:
        text = f"{passed}/{attempted} passed"
        if status == "partial" and REASON_TESTS_WEAKENED in (v.get("incomplete_reasons") or []):
            text += ", but the change weakened its own tests"
        elif status == "partial" and REASON_ORIGINAL_TESTS_FAILED in (v.get("incomplete_reasons") or []):
            text += ", but the tests as they were before the change fail"
        elif status == "partial":
            text += ", rest not completed"
    elif REASON_HOLLOW_PASS in (v.get("incomplete_reasons") or []):
        text = "The test command proved nothing"
    else:
        text = "Outcome unknown"
    sha = v.get("artifact_sha")
    text += f" @ {sha[:12]}" if isinstance(sha, str) and sha else " (not bound to a commit)"
    return f"{text} (OpenShard re-run)"


__all__ = [
    "ATTESTATIONS_FILENAME",
    "ATTESTATION_KINDS",
    "KIND_CI",
    "KIND_POST_SESSION",
    "AttestationIndex",
    "CheckRun",
    "PlannedCheck",
    "NO_CHECKS_DOCS_ONLY",
    "REASON_NO_CHECKS_APPLICABLE",
    "REASON_HOLLOW_PASS",
    "REASON_TESTS_WEAKENED",
    "REASON_VERIFIER_SETUP_FAILED",
    "TreeState",
    "attestations_path",
    "build_attestation",
    "commit_tree",
    "display_heading",
    "display_line",
    "docs_only_commit",
    "evidence_for_entry",
    "latest_for_entry",
    "load_attestations",
    "observed_check_commands",
    "plan_checks",
    "record_attestation",
    "result_detail",
    "run_checks",
    "summarize_attestation",
    "timeout_hint",
    "tree_state",
]
