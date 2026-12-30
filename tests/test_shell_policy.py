from __future__ import annotations

from unittest.mock import MagicMock

import click
import pytest
from click.testing import CliRunner

from openshard.history.native_steps import NativeStepEvent
from openshard.verification.plan import (
    CommandSafety,
    VerificationCommand,
    VerificationKind,
    VerificationPlan,
    VerificationSource,
    classify_command_safety,
)


def _make_cmd(
    argv: list[str],
    safety: CommandSafety,
    reason: str = "",
) -> VerificationCommand:
    return VerificationCommand(
        name="tests" if safety == CommandSafety.safe else "verification",
        argv=argv,
        kind=VerificationKind.test,
        source=VerificationSource.detected,
        safety=safety,
        reason=reason or f"safety={safety.value}",
    )


def _safe_plan(argv: list[str] | None = None) -> VerificationPlan:
    argv = argv or ["python", "-m", "pytest"]
    return VerificationPlan(commands=[
        _make_cmd(argv, CommandSafety.safe, "matches safe prefix: python -m pytest"),
    ])


def _blocked_plan(argv: list[str] | None = None) -> VerificationPlan:
    argv = argv or ["rm", "-rf", "."]
    return VerificationPlan(commands=[
        _make_cmd(argv, CommandSafety.blocked, "blocked executable: 'rm'"),
    ])


def _proc(returncode: int = 0, stdout: str = "") -> MagicMock:
    p = MagicMock()
    p.returncode = returncode
    p.stdout = stdout
    return p


def _render(entry: dict, detail: str = "more") -> str:
    from openshard.cli.main import _render_log_entry

    @click.command()
    def cmd():
        _render_log_entry(entry, detail)

    return CliRunner().invoke(cmd).output


def _native_entry_with_policy(
    safe: int = 1,
    approval: int = 0,
    blocked: int = 0,
    vplan_cmds: list[dict] | None = None,
) -> dict:
    """Minimal run history entry that triggers native command policy rendering."""
    cpp = {
        "safe_count": safe,
        "needs_approval_count": approval,
        "blocked_count": blocked,
        "command_classes": ["safe"] if safe else ["blocked"] if blocked else [],
        "warnings": [],
        "command_records": [
            {
                "command": "python -m pytest tests/",
                "classification": "safe",
                "decision_reason": "matches safe prefix: python -m pytest",
                "raw_content_stored": False,
            }
        ] if safe else [],
    }
    entry: dict = {
        "task": "test task",
        "workflow": "native",
        "command_policy_preview": cpp,
    }
    if vplan_cmds is not None:
        entry["verification_plan"] = vplan_cmds
    return entry


@pytest.mark.parametrize(
    "argv",
    [
        ["npm", "run", "test"],
        ["npm", "run", "lint"],
        ["npm", "run", "typecheck"],
        ["git", "status"],
        ["git", "diff"],
        ["git", "diff", "--stat"],
        ["git", "rev-parse", "HEAD"],
        ["grep", "foo", "."],
        ["rg", "pattern", "src/"],
    ],
)
def test_safe_commands_allowed(argv: list[str]) -> None:
    safety, reason = classify_command_safety(argv, VerificationSource.detected)
    assert safety == CommandSafety.safe, (
        f"Expected safe for {argv!r}, got {safety!r}: {reason}"
    )


@pytest.mark.parametrize(
    "argv",
    [
        ["git", "push"],
        ["git", "push", "origin", "main"],
        ["git", "reset", "--hard"],
        ["git", "reset", "--hard", "HEAD~1"],
        ["git", "reset", "--mixed", "HEAD"],
        ["git", "clean", "-fd"],
        ["git", "clean", "-f"],
        ["npm", "publish"],
        ["kubectl", "apply", "-f", "deploy.yaml"],
        ["kubectl", "delete", "pod", "mypod"],
        ["terraform", "apply"],
        ["terraform", "destroy"],
        ["terraform", "import", "aws_instance.foo", "i-1234"],
        ["terraform", "state", "rm", "aws_instance.foo"],
        ["helm", "install", "myrelease", "mychart"],
        ["helm", "upgrade", "myrelease", "mychart"],
        ["helm", "uninstall", "myrelease"],
        ["ansible", "all", "-m", "ping"],
        ["ansible-playbook", "site.yml"],
        ["printenv"],
        ["docker", "push", "myimage"],
    ],
)
def test_dangerous_commands_blocked(argv: list[str]) -> None:
    safety, reason = classify_command_safety(argv, VerificationSource.detected)
    assert safety == CommandSafety.blocked, (
        f"Expected blocked for {argv!r}, got {safety!r}: {reason}"
    )


@pytest.mark.parametrize(
    "argv",
    [
        ["npm", "install"],
        ["npm", "ci"],
        ["npm", "run", "build"],
        ["pip", "install", "requests"],
        ["pip3", "install", "-r", "requirements.txt"],
        ["yarn", "install"],
        ["yarn", "add", "lodash"],
        ["git", "checkout", "main"],
        ["git", "switch", "feat/new"],
        ["git", "branch", "-d", "old-branch"],
        ["git", "merge", "develop"],
        ["git", "rebase", "main"],
        ["make"],
        ["make", "build"],
        ["terraform", "plan"],
        ["terraform", "init"],
        ["cargo", "build"],
        ["go", "build", "./..."],
    ],
)
def test_medium_risk_requires_approval(argv: list[str]) -> None:
    safety, _ = classify_command_safety(argv, VerificationSource.detected)
    assert safety == CommandSafety.needs_approval, (
        f"Expected needs_approval for {argv!r}, got {safety!r}"
    )


def test_git_reset_soft_not_blocked() -> None:
    """git reset without a destructive flag is approval-required, not blocked."""
    safety, _ = classify_command_safety(
        ["git", "reset", "HEAD~1"], VerificationSource.detected
    )
    assert safety == CommandSafety.needs_approval


def test_git_reset_keep_is_blocked() -> None:
    safety, reason = classify_command_safety(
        ["git", "reset", "--keep", "HEAD"], VerificationSource.detected
    )
    assert safety == CommandSafety.blocked
    assert "--keep" in reason


def test_grep_with_pipe_is_blocked() -> None:
    """grep safe prefix only applies when no shell metacharacters are present."""
    safety, reason = classify_command_safety(
        ["grep", "foo", ".", "|", "head"], VerificationSource.detected
    )
    assert safety == CommandSafety.blocked
    assert "metacharacter" in reason.lower() or "shell" in reason.lower()


def test_native_step_event_raw_content_always_false() -> None:
    """NativeStepEvent.__post_init__ enforces raw_content_stored=False."""
    event = NativeStepEvent(raw_content_stored=True)  # type: ignore[call-arg]
    assert event.raw_content_stored is False


def test_old_run_records_render_safely() -> None:
    """An entry with no native fields renders without crashing and no command policy block."""
    out = _render({"task": "old task"}, detail="full")
    assert "command policy" not in out


def test_default_output_clean() -> None:
    """default detail does not show [native] block or command policy."""
    entry = _native_entry_with_policy(safe=1)
    out = _render(entry, detail="default")
    assert "command policy" not in out


