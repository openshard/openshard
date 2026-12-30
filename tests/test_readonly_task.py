from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from openshard.analysis.repo import RepoFacts

_DEFAULT_CONFIG = {"approval_mode": "smart"}

_SAFE_REPO = RepoFacts(
    languages=["python"], package_files=[], framework=None,
    test_command=None, risky_paths=[], changed_files=[],
)


def _empty_plan():
    from openshard.verification.plan import VerificationPlan
    return VerificationPlan(commands=[])


def _fake_result_no_files():
    r = MagicMock()
    r.usage = None
    r.files = []
    r.summary = "This file handles the CLI entry point for OpenShard."
    r.notes = []
    return r




def _make_generator_mock(result=None):
    g = MagicMock()
    g.generate.return_value = result if result is not None else _fake_result_no_files()
    g.model = "mock-model"
    g.fixer_model = "mock-fixer"
    return g


def _make_manager_mock():
    m = MagicMock()
    inv = MagicMock()
    inv.models = []
    m.get_inventory.return_value = inv
    m.providers = {"openrouter": MagicMock()}
    return m










# ---------------------------------------------------------------------------
# Helpers for fast-path tests (tier dispatch needs a real model entry)
# ---------------------------------------------------------------------------







# ---------------------------------------------------------------------------
# Workflow fast path: read-only tasks default to direct (no stage_runs)
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# SF task (STRUCTURED_FINDINGS) pipeline integration tests
# ---------------------------------------------------------------------------

_SF_TASK = (
    "Review this code for security issues.\n\n"
    'STRUCTURED_FINDINGS: [{"severity": "Critical", "message": "test"}]'
)








# ---------------------------------------------------------------------------
# Pipeline integration: inline read-only instruction enforcement
# ---------------------------------------------------------------------------

_VALIDATION_PROMPT = (
    "Review this Terraform repo for production readiness. "
    "Focus on security, deletion protection, networking risk, secrets, and 2am operability. "
    "Do not apply changes."
)








# ---------------------------------------------------------------------------
# Domain gating regression tests (integration)
# ---------------------------------------------------------------------------

# Sentinel finding injected by the mock — must NOT appear for non-IaC reviews.
_SENTINEL_FINDING_MSG = "google_project_iam_binding_sentinel"
_FORBIDDEN_STRINGS = (
    _SENTINEL_FINDING_MSG,
    "google_project_iam",
    "deletion_protection",
    "terraform fmt",
    "terraform validate",
    "tflint",
    "missing ownership",
    "missing environment",
)

_CICD_PROMPT = (
    "Review this repo's CI/CD setup. Identify fragile workflow steps, missing "
    "validation, unsafe secrets usage, and checks that should run before deployment. "
    "Do not apply changes."
)
_AUTH_PROMPT = (
    "Investigate the auth-related code paths and identify likely risks or missing "
    "checks. Do not apply changes unless the issue is obvious and low-risk."
)
_README_PROMPT = (
    "Review the README and onboarding flow for a new developer. Identify what is "
    "unclear, missing, or misleading. Do not apply changes."
)
_TEST_COVERAGE_PROMPT = (
    "Find the highest-value missing tests in this repo and propose a small safe "
    "implementation plan. Do not write files yet."
)
_TERRAFORM_PROMPT = (
    "Perform a Terraform production readiness review. Do not apply changes."
)






class TestDomainEvidenceAccuracy(unittest.TestCase):
    """Evidence files must be labelled correctly and internal dirs must be excluded."""


    def test_readme_shown_as_inspected_not_created(self):
        """When domain files are passed with is_evidence=True, output says 'Files inspected'."""
        from openshard.cli.run_output import render_review_fallback_memo
        out = render_review_fallback_memo(["README.md"], is_evidence=True)
        self.assertIn("Files inspected", out)
        self.assertNotIn("Files created", out)
        self.assertNotIn("generated review files", out)

    def test_tests_domain_no_files_message(self):
        """When no test files are found, output uses the tests-specific no-files message."""
        from openshard.review.domain_files import no_files_message
        msg = no_files_message("tests")
        self.assertIn("No test files", msg)
