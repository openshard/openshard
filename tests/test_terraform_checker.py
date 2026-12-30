"""Tests for openshard.review.terraform_checker — deterministic Terraform static analysis."""

from __future__ import annotations

import textwrap
import unittest
from pathlib import Path

from openshard.history.shard_contract import ShardFinding


def _write_tf(tmp_path: Path, name: str, content: str) -> Path:
    p = tmp_path / name
    p.write_text(textwrap.dedent(content), encoding="utf-8")
    return p






















class TestFindingsRenderInReceipt(unittest.TestCase):
    """Findings produced by the static checker render correctly in the receipt."""


    def test_memo_says_found_x_issues(self):
        from openshard.cli.run_output import render_review_tldr_memo
        findings = [
            ShardFinding(severity="Critical", message="Wildcard CIDR", path="sg.tf", line=3),
            ShardFinding(severity="High", message="Encryption off", path="db.tf", line=8),
            ShardFinding(severity="Medium", message="Missing tags", path="ec2.tf", line=1),
        ]
        memo = render_review_tldr_memo(findings, [])
        self.assertIn("Found 3 issues worth addressing.", memo)
        self.assertIn("Critical", memo)
        self.assertIn("High", memo)
        self.assertIn("Medium", memo)




class TestGoldenDemoOutput(unittest.TestCase):
    """Recording-ready demo output for /pack production-iac-hardening on a GCP repo."""

    # DocuVault-style deliberately flawed GCP Terraform fixture
    _GCP_FLAWED_TF = """
        terraform {
          backend "local" {}
        }

        resource "google_project_iam_member" "api_admin" {
          project = "docuvault-prod"
          role    = "roles/editor"
          member  = "serviceAccount:api@docuvault-prod.iam.gserviceaccount.com"
        }

        resource "google_sql_database_instance" "docuvault_db" {
          name             = "docuvault-db"
          database_version = "POSTGRES_14"
          region           = "us-central1"
          settings {
            tier = "db-g1-small"
            ip_configuration {
              authorized_networks {
                value = "0.0.0.0/0"
              }
            }
            deletion_protection = false
          }
        }

        resource "google_secret_manager_secret_version" "db_password" {
          secret      = google_secret_manager_secret.db_password.id
          secret_data = "SuperSecretPassword123!"
        }

        resource "google_cloud_run_v2_service" "api" {
          name     = "docuvault-api"
          location = "us-central1"
          ingress  = "INGRESS_TRAFFIC_ALL"
          template { containers { image = "gcr.io/docuvault/api" } }
        }

        resource "google_storage_bucket" "documents" {
          name                     = "docuvault-documents"
          location                 = "US"
          public_access_prevention = "inherited"
        }

        resource "google_sql_database" "docuvault" {
          name     = "docuvault"
          instance = google_sql_database_instance.docuvault_db.name
        }

        resource "google_service_account" "api_sa" {
          account_id   = "api-service-account"
          display_name = "API Service Account"
        }

        resource "google_storage_bucket" "audit_logs" {
          name     = "docuvault-audit-logs"
          location = "US"
        }
    """




    # ── Basic finding shape ──────────────────────────────────────────────────



    # ── Memo content ────────────────────────────────────────────────────────








    # ── Compact receipt ──────────────────────────────────────────────────────




    # ── /last default rendering ──────────────────────────────────────────────





    # ── Phase 2 polish acceptance tests ─────────────────────────────────────

    def test_no_duplicate_medium_header(self):
        """When metadata noise AND substantive Medium findings coexist, only one Medium header."""
        from openshard.cli.run_output import render_review_tldr_memo
        findings = [
            ShardFinding(severity="Critical", message="IAM role too broad — use least privilege"),
            ShardFinding(severity="Medium", message="TLS 1.0 enabled — disable in favor of TLS 1.2+"),
            ShardFinding(severity="Medium", message="Resource google_storage_bucket.x has no labels block — add owner and environment labels"),
            ShardFinding(severity="Medium", message="Resource google_compute_instance.y has no labels block — add owner and environment labels"),
        ]
        memo = render_review_tldr_memo(findings, [])
        count = memo.count("\nMedium\n")
        self.assertLessEqual(count, 1, f"'Medium' header appeared {count} times — expected exactly 1:\n{memo}")





    def test_sandbox_off_in_last_receipt(self):
        """build_shard_receipt() with read_only form_factor → receipt.sandbox == 'Off'."""
        from openshard.history.shard_contract import build_shard_receipt
        entry = {
            "task": "review",
            "is_review_task": True,
            "form_factor": {"read_only": True},
        }
        receipt = build_shard_receipt(entry, 1)
        self.assertEqual(receipt.sandbox, "Off", f"Expected sandbox='Off', got {receipt.sandbox!r}")

    def test_sandbox_off_in_last_receipt_via_is_review_task(self):
        """build_shard_receipt() with is_review_task=True (no read_only flag) → sandbox 'Off'.

        Pack runs may not classify as read_only by text heuristic but have is_review_task logged.
        """
        from openshard.history.shard_contract import build_shard_receipt
        entry = {
            "task": "/pack production-iac-hardening",
            "is_review_task": True,
        }
        receipt = build_shard_receipt(entry, 1)
        self.assertEqual(receipt.sandbox, "Off", f"Expected sandbox='Off' for review task, got {receipt.sandbox!r}")









if __name__ == "__main__":
    unittest.main()
