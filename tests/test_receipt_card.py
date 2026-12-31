"""The Receipt v2 card ``openshard last`` prints: verdict rules, rows, warnings and plain output."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.history import receipt_card as rc
from openshard.history.shard_contract import build_shard_receipt
from openshard.verification import live

COMMIT = "2aac90a5909a64326d9e594752bccef4636957d3"
OTHER = "f" * 40


def _entry(**changes) -> dict:
    return {
        "receipt_id": "rcpt_f34644127e56b8f1f34644127e56b8f1", "task": "Add a discount function", "timestamp": "2026-12-21T12:29:09Z",
        "executor": "claude_code", "files_updated": 2, "duration_seconds": 14760.0,
        "files_detail": [{"path": "src/shop.py", "change_type": "update"}, {"path": "tests/test_shop.py", "change_type": "update"}],
        **changes,
    }


def _block(status: str, source: str = "agent_reported", mode: str = "hook_tool_event", **extra) -> dict:
    passed = {"passed": 1, "failed": 0}.get(status)
    return {
        "version": 1, "status": status, "source": source, "observation_mode": mode, "checks_attempted": 1,
        "checks_passed": passed, "checks_failed": None if passed is None else 1 - passed,
        "checks": [{"name": "pytest", "kind": "test", "status": status}], "complete": True, **extra,
    }


def _rerun(status: str, sha: str | None = COMMIT) -> dict:
    block = _block(status, "directly_observed", "openshard_executed", artifact_sha=sha)
    item = {"kind": "post_session_verification", "created_at": "2026-12-21T12:30:00Z", "verification": block}
    return {**item, "evidence": [item]}


def _receipt(entry: dict | None = None, post: dict | None = None, commit: str | None = COMMIT, **attrs):
    receipt = build_shard_receipt(entry or _entry(), index=0, post_session_verification=post)
    receipt.recorded_evidence = {**(receipt.recorded_evidence or {}), "commit": commit}
    receipt.capture_completeness = {"status": "complete"}
    for name, value in attrs.items():
        setattr(receipt, name, value)
    return receipt


def _text(receipt, **kwargs) -> str:
    return rc.plain_text(rc.build_card(receipt, **kwargs))


class TestVerdict:
    @pytest.mark.parametrize(("receipt", "label", "reason"), [
        (_receipt(), rc.NEEDS_REVIEW, "No checks recorded"),
        (_receipt(_entry(verification=_block("passed"))), rc.NEEDS_REVIEW, "Only the agent says the checks passed"),
        (_receipt(_entry(verification=_block("unknown"))), rc.NEEDS_REVIEW, "Work recorded · test results not captured"),
        (_receipt(_entry(verification=_block("failed"))), rc.FAILED, "A check failed"),
        (_receipt(post=_rerun("passed")), rc.VERIFIED, "Checks passed · 1/1 check"),
        (_receipt(_entry(verification=_block("passed")), _rerun("failed")), rc.FAILED, "A check failed"),
        # A pass is about one commit: another commit, or none yet, is not this work verified.
        (_receipt(post=_rerun("passed", OTHER)), rc.NEEDS_REVIEW, "Checks passed on a different commit"),
        (_receipt(post=_rerun("passed", None)), rc.NEEDS_REVIEW, "Checks passed on a re-run · not tied to the commit"),
        (_receipt(post=_rerun("passed", None), commit=None), rc.NEEDS_REVIEW, "Checks passed on a re-run · no commit recorded"),
        # The commit came after the session: say which one was checked, never that there is none.
        (_receipt(post=_rerun("passed"), commit=None), rc.NEEDS_REVIEW, f"Checks passed on commit {COMMIT[:7]} · not tied to this session"),
        (_receipt(post=_rerun("passed"), capture_completeness={"status": "incomplete", "reasons": []}), rc.NEEDS_REVIEW,
         "Checks verified · some session evidence was not captured"),
        (_receipt(post=_rerun("passed"), integrity_status="mismatch"), rc.FAILED, "A record does not match its checksum"),
        (_receipt(approval="Required"), rc.AWAITING_APPROVAL, "Waiting on an approver"),
        (_receipt(post=_rerun("passed"), approval="Required → Denied"), rc.BLOCKED, "Approval denied"),
        (_receipt(task_completion="In progress"), rc.IN_PROGRESS, "The agent has not finished this turn"),
    ])
    def test_label_and_reason(self, receipt, label, reason):
        assert rc.verdict_of(receipt) == rc.Verdict(label, reason)

    def test_a_receipt_without_a_commit_never_says_the_work_is_not_committed(self):
        text = _text(_receipt(post=_rerun("passed"), commit=None))
        assert "no commit recorded" in text
        assert "no commit yet" not in text and "not committed" not in text

    def test_the_verdict_is_the_last_thing_said_about_the_work(self):
        text = _text(_receipt(post=_rerun("passed")))
        assert text.index("COST") < text.index("✓ VERIFIED") < text.index("openshard last --more")


class TestCheckingNow:
    def test_only_a_receipt_still_waiting_for_an_answer_says_so(self):
        assert rc.verdict_of(_receipt(), checking=True).label == rc.CHECKING
        assert rc.verdict_of(_receipt(_entry(verification=_block("failed"))), checking=True).label == rc.FAILED
        assert rc.verdict_of(_receipt(post=_rerun("passed")), checking=True).label == rc.VERIFIED

    @pytest.fixture
    def waiting(self, tmp_path: Path, monkeypatch) -> tuple[Path, dict]:
        """A finished turn that changed files, whose re-run capture is holding back for the quiet period."""
        import subprocess

        from openshard.verification import settle

        monkeypatch.delenv("OPENSHARD_NO_AUTO_VERIFY", raising=False)
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
        entry = _entry(capture={"session_id": "s1", "agent": "claude", "receipt_scope": "turn", "turn_sealed_at": "2026-12-21T12:29:20Z"})
        settle.note_sealed_turn(tmp_path, entry, has_commit=False)
        return tmp_path, entry

    def test_asking_starts_the_waiting_check_once(self, waiting):
        root, entry = waiting
        started: list[list[str]] = []

        def spawn(argv, _cwd):
            started.append(argv)
            return True

        assert live.start_waiting_check(root, entry, spawner=spawn)
        assert not live.start_waiting_check(root, entry, spawner=spawn)
        assert len(started) == 1 and "--snapshot" in started[0]
        assert live.check_in_progress(root, entry)

    def test_nothing_starts_when_checks_are_off_or_the_receipt_is_another(self, waiting, monkeypatch):
        root, entry = waiting
        assert not live.start_waiting_check(root, {**entry, "receipt_id": "rcpt_" + "0" * 32}, spawner=lambda *_: True)
        monkeypatch.setenv("OPENSHARD_NO_AUTO_VERIFY", "1")
        assert not live.start_waiting_check(root, entry, spawner=lambda *_: True)

    def test_idle_is_not_checking(self, tmp_path):
        assert not live.check_in_progress(tmp_path, _entry())


class TestRows:
    def test_a_proof_card_reads_in_the_approved_order(self):
        text = _text(_receipt())
        order = ["PROOF RECEIPT", "Receipt #F3464412", "Agent", "Files modified", "↳ shop.py · test_shop.py",
                 "Lines changed", "Duration", "Tests", "PR ", "\nPROOF", "Tamper check", "Tests checked by",
                 "\nCONTROL", "Rollback", "\nCOST"]
        places = [text.index(word) for word in order]
        assert places == sorted(places)
        assert "4h 06m" in text

    def test_unknown_is_said_and_never_zero(self):
        text = _text(_receipt())
        assert "not captured yet" in text and "Not recorded" in text and "tokens not recorded" in text
        assert "$0" not in text and "+0" not in text

    def test_every_line_fits_the_card(self):
        long = _entry(task="word " * 60, files_detail=[{"path": f"{'x' * 50}{i}.py", "change_type": "update"} for i in range(9)],
                      files_updated=9)
        receipt = _receipt(long, branch="feature/" + "y" * 90, owner="z" * 80)
        assert max(len(line) for line in _text(receipt).splitlines()) <= rc.WIDTH

    @pytest.mark.parametrize("columns", [40, 47, 60, 200])
    def test_the_card_fits_the_window(self, columns):
        receipt = _receipt(_entry(verification=_block("passed")), _rerun("failed"), branch="feature/" + "y" * 90)
        text = _text(receipt, columns=columns)
        widest = max(len(line) for line in text.splitlines())
        assert widest == min(columns, rc.WIDTH)
        assert "FAILED" in text and "Tests checked by" in text and "Rollback" in text

    def test_an_estimate_is_marked_and_a_bill_is_not(self):
        usage = {"cost": {"usd": 6.56, "status": "estimated"}, "tokens": {"input": 188, "output": 81_000, "cache_read": 12_300_000}}
        receipt = _receipt(usage=usage)
        text = _text(receipt)
        assert "COST · AT API RATES" in text and "~$6.56" in text and "188 in · 81k out · 12.3M cached" in text
        receipt.recorded_evidence["billing_basis"] = "api_billed"
        text = _text(receipt)
        assert "~$" not in text and "$6.56" in text and "billed to your API key" in text

    def test_control_and_routing_get_their_own_card(self):
        assert "CONTROL RECEIPT" in _text(_receipt(approval="Required → Granted"))
        routed = _receipt(model_stages=[("Planner", "Opus 5.5"), ("Executor", "Haiku 5.5")])
        routed.shard = type("S", (), {"origin": "openshard_routed"})()
        text = _text(routed)
        assert "ROUTING RECEIPT" in text and "MODELS ROUTED · 2" in text and "Planner → Executor" in text


class TestWarnings:
    def test_an_ordinary_receipt_has_none(self):
        assert "LOOK AT" not in _text(_receipt(post=_rerun("passed")))

    def test_a_failure_the_agent_called_a_pass_is_named(self):
        text = _text(_receipt(_entry(verification=_block("passed")), _rerun("failed")))
        assert "LOOK AT" in text and "Failed: pytest" in text and "The agent said the checks passed" in text

    def test_missing_evidence_prompts_off_and_unsafe_content_are_never_dropped(self):
        receipt = _receipt(capture_completeness={"status": "incomplete", "reasons": [{"kind": "x", "detail": "2 events were lost"}]})
        receipt.recorded_evidence["runtime_configuration"] = {"permission_mode": "bypassPermissions"}
        text = " ".join(_text(receipt, unsafe_findings=1).split())
        assert "2 events were lost" in text and "permission prompts turned off" in text and "should never store" in text

    def test_a_broken_seal_is_shown(self):
        assert "Invalid (record changed" in _text(_receipt(), signature="Invalid (record changed after it was sealed)")
        assert "Signature" not in _text(_receipt(), signature="Not signed")


class TestCommand:
    @pytest.fixture
    def repo(self, tmp_path: Path, monkeypatch) -> Path:
        (tmp_path / ".openshard").mkdir()
        (tmp_path / ".openshard" / "runs.jsonl").write_text(json.dumps(_entry()) + "\n", encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        return tmp_path

    def test_default_is_the_card_and_piped_output_has_no_colour(self, repo):
        out = CliRunner().invoke(cli, ["last"], catch_exceptions=False).output
        assert "OPENSHARD" in out and "NEEDS REVIEW" in out and "\x1b[" not in out
        assert len(out.splitlines()) < 50

    def test_more_keeps_the_detail(self, repo):
        out = CliRunner().invoke(cli, ["last", "--more"], catch_exceptions=False).output
        assert "PROOF RECEIPT" not in out and "Verified" in out and "Proof: " in out

    def test_colour_only_where_it_is_wanted(self, monkeypatch):
        from openshard.cli import receipt_card as painter

        monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
        monkeypatch.setenv("TERM", "xterm")
        monkeypatch.delenv("NO_COLOR", raising=False)
        assert painter._wants_colour()
        monkeypatch.setenv("NO_COLOR", "1")
        assert not painter._wants_colour()

    def test_no_words_are_printed_in_plain_blue_or_dark_red(self):
        """Both are close to invisible on black in the default Mac, iTerm2 and Windows colours."""
        from openshard.cli import receipt_card as painter

        receipt = _receipt(_entry(verification=_block("failed")))
        receipt.recorded_evidence["pr_url"] = "https://github.com/a/b/pull/1"
        painted = "\n".join(painter._paint(line) for line in rc.build_card(receipt))
        assert "\x1b[34m" not in painted and "\x1b[31m" not in painted and "\x1b[91m" in painted

    def test_a_terminal_without_unicode_gets_plain_ascii(self):
        assert rc.plain_text(rc.build_card(_receipt()), unicode_ok=False).isascii()


@pytest.mark.parametrize(("n", "text"), [(188, "188"), (3600, "3.6k"), (81_000, "81k"), (12_300_000, "12.3M"), (999_999, "1M")])
def test_compact_count(n, text):
    assert rc.compact_count(n) == text


@pytest.mark.parametrize(("usd", "text"), [(0.0375, "~$0.0375"), (0.146, "~$0.146"), (0.56, "~$0.56"), (6.555, "~$6.55"), (0.0, "~$0.00")])
def test_money(usd, text):
    assert rc.money(usd, True) == text
