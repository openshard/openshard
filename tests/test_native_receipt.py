from __future__ import annotations

import unittest
from types import SimpleNamespace

from openshard.cli.run_output import render_review_fallback_memo, render_review_tldr_memo
from openshard.history.shard_contract import (
    ShardFinding,
    _display_model_name,
    render_compact_shard_receipt,
)


def _ns(**kwargs):
    return SimpleNamespace(**kwargs)


def _report(**kwargs):
    defaults = dict(
        used_native_context=True,
        observed_tools=[],
        selected_skills=[],
        plan_intent=None,
        plan_risk=None,
        evidence_items=0,
        snippet_files=0,
        verification_attempted=False,
        verification_passed=False,
        verification_retried=False,
        diff_files=[],
        added_lines=0,
        removed_lines=0,
        warnings=[],
    )
    defaults.update(kwargs)
    return _ns(**defaults)


def _meta(**kwargs):
    defaults = dict(
        final_report=None,
        diff_review=None,
        approval_receipt=None,
    )
    defaults.update(kwargs)
    return _ns(**defaults)




def _nine_findings() -> list[ShardFinding]:
    return [
        ShardFinding(severity="Critical", message="Database allows public network access"),
        ShardFinding(severity="Critical", message="Customer document bucket may be publicly readable"),
        ShardFinding(severity="Critical", message="Live API key appears committed in terraform.tfvars"),
        ShardFinding(severity="High", message="IAM permissions are too broad"),
        ShardFinding(severity="High", message="Secrets are passed as plain environment variables"),
        ShardFinding(severity="High", message="Backups are disabled"),
        ShardFinding(severity="High", message="SSL is not enforced on database connections"),
        ShardFinding(severity="Medium", message="Deletion protection is disabled"),
        ShardFinding(severity="Medium", message="CI security checks are missing"),
    ]




class TestRenderReviewTldrMemo(unittest.TestCase):

    def test_9_findings_says_9_issues(self):
        memo = render_review_tldr_memo(_nine_findings(), [])
        # 4 High findings exceed the cap of 3, so 1 is hidden → two-count format.
        self.assertIn("9 raw findings recorded", memo)

    def test_groups_by_severity(self):
        memo = render_review_tldr_memo(_nine_findings(), [])
        self.assertIn("Critical", memo)
        self.assertIn("High", memo)
        self.assertIn("Medium", memo)

    def test_critical_before_high(self):
        memo = render_review_tldr_memo(_nine_findings(), [])
        self.assertLess(memo.index("Critical"), memo.index("High"))

    def test_finding_messages_present(self):
        memo = render_review_tldr_memo(_nine_findings(), [])
        self.assertIn("Database allows public network access", memo)
        self.assertIn("IAM permissions are too broad", memo)
        self.assertIn("CI security checks are missing", memo)

    def test_files_created_section(self):
        files = [_ns(path="review/ASSESSMENT.md"), _ns(path="review/checklist.md")]
        memo = render_review_tldr_memo(_nine_findings(), files)
        self.assertIn("Files created", memo)
        self.assertIn("review/ASSESSMENT.md", memo)
        self.assertIn("review/checklist.md", memo)

    def test_no_files_omits_section(self):
        memo = render_review_tldr_memo(_nine_findings(), [])
        self.assertNotIn("Files created", memo)

    def test_empty_findings_returns_empty_string(self):
        self.assertEqual(render_review_tldr_memo([], []), "")

    def test_singular_issue_wording(self):
        findings = [ShardFinding(severity="Critical", message="One problem")]
        memo = render_review_tldr_memo(findings, [])
        self.assertIn("1 issue", memo)
        self.assertNotIn("1 issues", memo)




class TestModelDisplayFullName(unittest.TestCase):

    def test_short_slug_without_prefix(self):
        self.assertEqual(_display_model_name("claude-sonnet-4-6"), "Claude Sonnet 4.6")

    def test_short_slug_dot_form(self):
        self.assertEqual(_display_model_name("claude-sonnet-4.6"), "Claude Sonnet 4.6")

    def test_full_slug_with_provider(self):
        self.assertEqual(_display_model_name("anthropic/claude-sonnet-4-6"), "Claude Sonnet 4.6")

    def test_opus_short_slug(self):
        self.assertEqual(_display_model_name("claude-opus-4-7"), "Claude Opus 4.7")

    def test_haiku_short_slug(self):
        self.assertEqual(_display_model_name("claude-haiku-4-5"), "Claude Haiku 4.5")




class TestNoInternalWording(unittest.TestCase):

    def test_render_review_memo_no_internal_wording(self):
        memo = render_review_tldr_memo(_nine_findings(), [])
        self.assertNotIn("native-loop-candidate", memo)
        self.assertNotIn("form factor", memo)
        self.assertNotIn("deep-run", memo)





class TestReviewFallbackMemo(unittest.TestCase):
    """render_review_fallback_memo — shown when no structured findings captured."""

    def test_basic_content(self):
        memo = render_review_fallback_memo([])
        self.assertIn("completed the review", memo)
        self.assertIn("findings", memo.lower())

    def test_no_structured_findings_wording_in_default(self):
        memo = render_review_fallback_memo([])
        self.assertNotIn("Structured findings were not captured", memo)

    def test_diagnostic_shown_with_include_diagnostic(self):
        # diagnostic only shows when files are present; empty-files path always explains
        files = [_ns(path="review/ASSESSMENT.md")]
        memo = render_review_fallback_memo(files, include_diagnostic=True)
        self.assertIn("Structured findings were not captured", memo)

    def test_files_section_when_files_present(self):
        files = [_ns(path="review/ASSESSMENT.md"), _ns(path="review/checklist.md")]
        memo = render_review_fallback_memo(files)
        self.assertIn("Files created", memo)
        self.assertIn("review/ASSESSMENT.md", memo)
        self.assertIn("review/checklist.md", memo)

    def test_no_files_section_when_empty(self):
        memo = render_review_fallback_memo([])
        self.assertNotIn("Files created", memo)

    def test_no_structured_findings_text_in_output(self):
        memo = render_review_fallback_memo([])
        self.assertNotIn("STRUCTURED_FINDINGS", memo)

    def test_no_files_does_not_mention_generated_review_files(self):
        memo = render_review_fallback_memo([])
        self.assertNotIn("generated review files", memo)

    def test_no_files_mentions_no_structured_findings_captured(self):
        memo = render_review_fallback_memo([])
        self.assertIn("no structured findings were captured", memo)

    def test_files_present_mentions_generated_review_files(self):
        files = [_ns(path="review/ASSESSMENT.md")]
        memo = render_review_fallback_memo(files)
        self.assertIn("generated review files", memo)




def _render_last(entry: dict, detail: str = "default") -> str:
    import click
    from click.testing import CliRunner

    from openshard.cli.main import _render_log_entry

    @click.command()
    def cmd():
        _render_log_entry(entry, detail)

    return CliRunner().invoke(cmd).output


class TestLastReviewMemo(unittest.TestCase):
    """_render_log_entry shows review memo + 'Review complete' when findings stored."""

    def _entry(self, findings=None, files_detail=None):
        return {
            "task": "Review Terraform security",
            "timestamp": "2026-05-22T10:00:00Z",
            "summary": "Some raw summary text.",
            "findings": findings or [],
            "files_detail": files_detail or [],
            "stage_runs": [],
            "routing_model": "anthropic/claude-sonnet-4-6",
            "routing_rationale": "",
        }

    def test_review_complete_shown_when_findings_present(self):
        entry = self._entry(findings=[{"severity": "Critical", "message": "Public bucket"}])
        out = _render_last(entry)
        self.assertIn("Review complete", out)

    def test_done_not_shown_when_findings_present(self):
        entry = self._entry(findings=[{"severity": "High", "message": "Overly broad IAM role"}])
        out = _render_last(entry)
        self.assertNotIn("\nDone", out)

    def test_memo_groups_by_severity(self):
        entry = self._entry(findings=[
            {"severity": "Critical", "message": "Public bucket"},
            {"severity": "High", "message": "Broad IAM role"},
        ])
        out = _render_last(entry)
        self.assertIn("Critical", out)
        self.assertIn("High", out)
        self.assertIn("Public bucket", out)

    def test_files_created_section_in_memo(self):
        entry = self._entry(
            findings=[{"severity": "Medium", "message": "Missing encryption"}],
            files_detail=[{"path": "review/ASSESSMENT.md"}, {"path": "review/checklist.md"}],
        )
        out = _render_last(entry)
        self.assertIn("Files created", out)
        self.assertIn("review/ASSESSMENT.md", out)

    def test_no_findings_shows_done(self):
        entry = self._entry(findings=[])
        out = _render_last(entry)
        self.assertIn("Done", out)
        self.assertNotIn("Review complete", out)

    def test_structured_findings_json_not_in_output(self):
        entry = self._entry(findings=[{"severity": "Critical", "message": "Bad thing"}])
        out = _render_last(entry)
        self.assertNotIn("STRUCTURED_FINDINGS", out)










class TestReviewTaskRiskIsNotCoercedAtDisplay(unittest.TestCase):
    """v0.4.4: the receipt shows the *recorded* risk. The former display-time
    floor (review task + missing/Low -> High) silently turned one fact into
    another and is gone."""

    def _entry(self, is_review_task: bool, risk_level: str | None) -> dict:
        entry: dict = {
            "task": "production-iac-hardening",
            "timestamp": "2026-05-22T10:00:00Z",
            "summary": "Review completed.",
            "findings": [],
        }
        if is_review_task:
            entry["is_review_task"] = True
        if risk_level is not None:
            entry["form_factor"] = {"risk_level": risk_level}
        return entry

    def test_review_task_low_risk_stays_low(self):
        from openshard.history.shard_contract import build_shard_receipt
        receipt = build_shard_receipt(self._entry(is_review_task=True, risk_level="low"))
        self.assertEqual(receipt.risk, "Low")

    def test_review_task_no_form_factor_stays_not_recorded(self):
        from openshard.history.shard_contract import build_shard_receipt
        receipt = build_shard_receipt(self._entry(is_review_task=True, risk_level=None))
        self.assertEqual(receipt.risk, "Not recorded")

    def test_review_task_already_high_stays_high(self):
        from openshard.history.shard_contract import build_shard_receipt
        receipt = build_shard_receipt(self._entry(is_review_task=True, risk_level="high"))
        self.assertEqual(receipt.risk, "High")

    def test_non_review_task_low_stays_low(self):
        from openshard.history.shard_contract import build_shard_receipt
        receipt = build_shard_receipt(self._entry(is_review_task=False, risk_level="low"))
        self.assertEqual(receipt.risk, "Low")

    def test_review_task_recorded_low_risk_shown_in_compact_receipt(self):
        from openshard.history.shard_contract import (
            build_shard_receipt,
        )
        receipt = build_shard_receipt(self._entry(is_review_task=True, risk_level="low"))
        rendered = render_compact_shard_receipt(receipt)
        risk_line = rendered.split("Risk", 1)[-1].split("\n")[0]
        self.assertIn("Low", risk_line)
        self.assertNotIn("High", risk_line)




def _debug_kwargs(**overrides):
    defaults = dict(
        effective_executor="native",
        selected_workflow="auto",
        opencode_explicit=False,
        task="Review this config STRUCTURED_FINDINGS: [] After completing your analysis",
        exec_result_summary="Found 2 issues.\nCritical\n- Bad thing\n",
        exec_result_files_count=0,
        exec_result_notes=[],
        usage_info=None,
        extraction_source="STRUCTURED_FINDINGS",
        findings_count=2,
    )
    defaults.update(overrides)
    return defaults





# ---------------------------------------------------------------------------
# Fix 2: Shard ID consistency — stored shard_id is single source of truth
# ---------------------------------------------------------------------------

class TestShardIdConsistency(unittest.TestCase):

    def _minimal_entry(self, **extra):
        base = {
            "timestamp": "2026-05-25T12:00:00Z",
            "task": "explain the pipeline",
            "execution_model": "mock-model",
            "retry_triggered": False,
            "duration_seconds": 1.0,
            "files_created": 0,
            "files_updated": 0,
            "files_deleted": 0,
            "verification_attempted": False,
            "verification_passed": None,
            "summary": "Explanation of the pipeline.",
        }
        base.update(extra)
        return base

    def test_stored_shard_id_preferred_over_computed(self):
        """build_shard_receipt uses entry['shard_id'] rather than re-computing from index."""
        from openshard.history.shard_contract import build_shard_receipt
        entry = self._minimal_entry(shard_id="shard-20260525-0020")
        receipt = build_shard_receipt(entry)
        self.assertEqual(receipt.shard_id, "shard-20260525-0020")
        self.assertNotEqual(receipt.shard_id, "shard-20260525-0001")

    def test_fallback_to_computed_when_shard_id_not_stored(self):
        """When no stored shard_id, build_shard_receipt falls back to _make_shard_id(ts, index)."""
        from openshard.history.shard_contract import _make_shard_id, build_shard_receipt
        entry = self._minimal_entry()
        receipt = build_shard_receipt(entry, index=4)
        expected = _make_shard_id("2026-05-25T12:00:00Z", 4)
        self.assertEqual(receipt.shard_id, expected)
        self.assertEqual(receipt.shard_id, "shard-20260525-0005")



class TestReadOnlyEvidence(unittest.TestCase):

    def _entry_with_files_detail(self, **extra):
        base = {
            "timestamp": "2026-05-25T12:00:00Z",
            "task": "Review this Terraform repo. Do not apply changes.",
            "execution_model": "mock-model",
            "retry_triggered": False,
            "duration_seconds": 1.0,
            "files_created": 0,
            "files_updated": 0,
            "files_deleted": 0,
            "verification_attempted": False,
            "verification_passed": None,
            "summary": "Production readiness review complete.",
            "files_detail": [
                {"path": "TERRAFORM_PRODUCTION_READINESS_REVIEW.md", "change_type": "create", "summary": "review"},
            ],
        }
        base.update(extra)
        return base

    def test_zero_change_run_clears_files_touched(self):
        """files_touched must be empty for a run with files_created/updated/deleted all 0."""
        from openshard.history.shard_contract import build_shard_receipt
        entry = self._entry_with_files_detail()
        receipt = build_shard_receipt(entry)
        self.assertEqual(receipt.files_touched, [])
        touched_paths = [e.path for e in receipt.file_evidence if "changed" in e.roles]
        self.assertNotIn(
            "TERRAFORM_PRODUCTION_READINESS_REVIEW.md",
            touched_paths,
            "Generated report file must not appear as changed evidence for a zero-change run",
        )

    def test_nonzero_change_run_preserves_files_touched(self):
        """When files were actually changed, files_touched is preserved."""
        from openshard.history.shard_contract import build_shard_receipt
        entry = self._entry_with_files_detail(files_created=1)
        receipt = build_shard_receipt(entry)
        self.assertIn("TERRAFORM_PRODUCTION_READINESS_REVIEW.md", receipt.files_touched)

    def test_missing_counters_with_diff_review_preserves_files_touched(self):
        """Entries without explicit change counters must still use diff_review fallback."""
        from openshard.history.shard_contract import build_shard_receipt
        entry = {
            "timestamp": "2026-05-25T12:00:00Z",
            "task": "old entry without counters",
            "execution_model": "mock-model",
            "retry_triggered": False,
            "duration_seconds": 1.0,
            "verification_attempted": False,
            "verification_passed": None,
            "summary": "done",
            "diff_review": {"changed_files": ["src/main.py", "src/utils.py"]},
        }
        receipt = build_shard_receipt(entry)
        self.assertIn("src/main.py", receipt.files_touched)
        self.assertIn("src/utils.py", receipt.files_touched)

    def test_inspected_files_appear_in_evidence_when_no_changed_files(self):
        """file_context.paths must appear in evidence with 'inspected' role for read-only runs."""
        from openshard.history.shard_contract import build_shard_receipt
        entry = {
            "timestamp": "2026-05-25T12:00:00Z",
            "task": "Review this Terraform repo. Do not apply changes.",
            "execution_model": "mock-model",
            "retry_triggered": False,
            "duration_seconds": 1.0,
            "files_created": 0,
            "files_updated": 0,
            "files_deleted": 0,
            "verification_attempted": False,
            "verification_passed": None,
            "summary": "Production readiness review complete.",
            "file_context": {"paths": ["main.tf", "outputs.tf"], "files_read": 2},
        }
        receipt = build_shard_receipt(entry)
        evidence_paths = [e.path for e in receipt.file_evidence]
        self.assertIn("main.tf", evidence_paths)
        self.assertIn("outputs.tf", evidence_paths)
        for e in receipt.file_evidence:
            if e.path in ("main.tf", "outputs.tf"):
                self.assertIn("inspected", e.roles)
