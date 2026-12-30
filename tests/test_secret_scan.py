"""Tests for openshard/security/secret_scan.py and its receipt integration."""
from __future__ import annotations

import unittest
from dataclasses import asdict
from pathlib import Path

from openshard.security.secret_scan import (
    _fingerprint,
    _redact,
    scrub_text_for_secrets,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write(tmp_path: Path, name: str, content: str) -> Path:
    p = tmp_path / name
    p.write_text(content, encoding="utf-8")
    return p




# ---------------------------------------------------------------------------
# Pattern detection
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Placeholder suppression
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Redaction and fingerprint
# ---------------------------------------------------------------------------

class TestRedactionAndFingerprint(unittest.TestCase):


    def test_redact_long_value_shows_prefix_suffix(self):
        val = "AKIAIOSFODNN7EXAMPLE"
        redacted = _redact(val)
        self.assertTrue(redacted.startswith(val[:4]))
        self.assertTrue(redacted.endswith(val[-4:]))
        self.assertIn("...", redacted)
        self.assertNotEqual(redacted, val)

    def test_redact_short_value_returns_stars(self):
        redacted = _redact("abc")
        self.assertEqual(redacted, "***")

    def test_fingerprint_stable_same_input(self):
        fp1 = _fingerprint("AKIAIOSFODNN7EXAMPLE")
        fp2 = _fingerprint("AKIAIOSFODNN7EXAMPLE")
        self.assertEqual(fp1, fp2)

    def test_fingerprint_differs_for_different_input(self):
        fp1 = _fingerprint("AKIAIOSFODNN7EXAMPLE")
        fp2 = _fingerprint("AKIAIOSFODNN7EXAMPLF")
        self.assertNotEqual(fp1, fp2)


# ---------------------------------------------------------------------------
# Scanner file behaviour
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Noisy path helper
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Receipt integration
# ---------------------------------------------------------------------------

class TestReceiptIntegration(unittest.TestCase):

    def _entry_with_scan_result(self) -> dict:
        return {
            "task": "add feature",
            "timestamp": "2026-04-13T06:24:08.695472Z",
            "execution_model": "anthropic/claude-sonnet-4-6",
            "summary": "Feature implemented.",
            "secret_scan_result": {
                "scanned_files_count": 2,
                "blocked": False,
                "summary": "1 potential secret detected in 2 scanned files",
                "findings": [
                    {
                        "kind": "aws_access_key_id",
                        "path": "config/.env",
                        "line": 4,
                        "redacted": "AKIA...MPLE",
                        "severity": "Critical",
                        "fingerprint": "abc123def456",
                    }
                ],
            },
        }

    def test_evidence_capsule_summary_safe(self):
        from openshard.history.shard_contract import build_shard_receipt
        receipt = build_shard_receipt(self._entry_with_scan_result())
        secret_caps = [c for c in receipt.evidence_capsules if c.kind == "secret_scan"]
        self.assertEqual(len(secret_caps), 1)
        cap = secret_caps[0]
        # Summary must not contain a real key — only the redacted form or kind name
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE", cap.summary)

    def test_evidence_capsule_fields_populated(self):
        from openshard.history.shard_contract import build_shard_receipt
        receipt = build_shard_receipt(self._entry_with_scan_result())
        secret_caps = [c for c in receipt.evidence_capsules if c.kind == "secret_scan"]
        self.assertEqual(len(secret_caps), 1)
        cap = secret_caps[0]
        self.assertEqual(cap.capsule_id, "abc123def456")
        self.assertEqual(cap.source, "secret_scanner")
        self.assertEqual(cap.path, "config/.env")
        self.assertEqual(cap.line, 4)
        self.assertEqual(cap.severity, "Critical")

    def test_full_receipt_no_raw_secret(self):
        from openshard.history.shard_contract import build_shard_receipt, render_full_shard_receipt
        raw_secret = "AKIAIOSFODNN7EXAMPLE"
        receipt = build_shard_receipt(self._entry_with_scan_result())
        rendered = render_full_shard_receipt(receipt)
        self.assertNotIn(raw_secret, rendered)

    def test_old_receipt_without_scan_renders_safely(self):
        from openshard.history.shard_contract import (
            build_shard_receipt,
            render_compact_shard_receipt,
            render_full_shard_receipt,
        )
        entry = {
            "task": "old task",
            "timestamp": "2025-01-01T00:00:00Z",
            "execution_model": "anthropic/claude-sonnet-4-6",
            "summary": "Done.",
        }
        receipt = build_shard_receipt(entry)
        # Must not crash; must not show an empty EVIDENCE CAPSULES section
        full = render_full_shard_receipt(receipt)
        compact = render_compact_shard_receipt(receipt)
        self.assertIsInstance(full, str)
        self.assertIsInstance(compact, str)
        # No empty evidence capsules section should appear
        self.assertNotIn("EVIDENCE CAPSULES\n\n", full)

    def test_compact_receipt_shows_secrets_row_when_findings(self):
        from openshard.history.shard_contract import (
            build_shard_receipt,
            render_compact_shard_receipt,
        )
        receipt = build_shard_receipt(self._entry_with_scan_result())
        compact = render_compact_shard_receipt(receipt)
        self.assertIn("Secrets", compact)
        self.assertIn("finding", compact)

    def test_compact_receipt_no_secrets_row_when_clean(self):
        from openshard.history.shard_contract import (
            build_shard_receipt,
            render_compact_shard_receipt,
        )
        entry = {
            "task": "clean task",
            "timestamp": "2026-04-13T06:24:08.695472Z",
            "execution_model": "anthropic/claude-sonnet-4-6",
            "summary": "Done.",
        }
        receipt = build_shard_receipt(entry)
        compact = render_compact_shard_receipt(receipt)
        self.assertNotIn("Secrets", compact)

    def test_existing_evidence_capsules_preserved(self):
        from openshard.history.shard_contract import build_shard_receipt
        entry = self._entry_with_scan_result()
        entry["evidence_capsules"] = [
            {
                "capsule_id": "existing-cap-1",
                "kind": "iac_violation",
                "summary": "Missing resource tag",
                "source": "tflint",
                "path": "main.tf",
                "line": 10,
                "severity": "medium",
            }
        ]
        receipt = build_shard_receipt(entry)
        kinds = [c.kind for c in receipt.evidence_capsules]
        self.assertIn("iac_violation", kinds)
        self.assertIn("secret_scan", kinds)

    def test_compact_receipt_wording_honest(self):
        from openshard.history.shard_contract import (
            build_shard_receipt,
            render_compact_shard_receipt,
        )
        receipt = build_shard_receipt(self._entry_with_scan_result())
        compact = render_compact_shard_receipt(receipt)
        # Must not imply blocking or model protection
        self.assertNotIn("blocked", compact.lower())
        self.assertNotIn("prevented", compact.lower())
        self.assertIn("see full receipt", compact.lower())


# ---------------------------------------------------------------------------
# Pre-context scrubbing (scrub_text_for_secrets)
# ---------------------------------------------------------------------------

class TestScrubTextForSecrets(unittest.TestCase):

    def test_empty_text_unchanged_no_findings(self):
        scrubbed, result = scrub_text_for_secrets("")
        self.assertEqual(scrubbed, "")
        self.assertEqual(result.findings, [])
        self.assertFalse(result.omitted)

    def test_none_text_does_not_crash(self):
        scrubbed, result = scrub_text_for_secrets(None)  # type: ignore[arg-type]
        self.assertIsNone(scrubbed)
        self.assertEqual(result.findings, [])

    def test_aws_key_scrubbed_out_of_text(self):
        raw = "AKIA1234567890ABCDEF"
        text = f"here is a key {raw} in context"
        scrubbed, result = scrub_text_for_secrets(text, source_label="<model-context>")
        self.assertNotIn(raw, scrubbed)
        self.assertIn(_redact(raw), scrubbed)
        self.assertEqual(len(result.findings), 1)
        self.assertEqual(result.findings[0].kind, "aws_access_key_id")
        self.assertEqual(result.findings[0].path, "<model-context>")
        # No filesystem path leaks into evidence
        self.assertNotIn("/", result.findings[0].path or "")
        self.assertNotIn("\\", result.findings[0].path or "")

    def test_placeholder_not_scrubbed(self):
        text = 'api_key = "${MY_SECRET_TOKEN}"\npassword = "changeme"\nkey = var.my_token'
        scrubbed, result = scrub_text_for_secrets(text)
        self.assertEqual(result.findings, [])
        self.assertEqual(scrubbed.splitlines(), text.splitlines())

    def test_generic_assignment_keeps_key_text(self):
        raw = "realvalue1234567890"
        text = f'api_key = "{raw}"'
        scrubbed, result = scrub_text_for_secrets(text)
        self.assertNotIn(raw, scrubbed)
        self.assertIn("api_key", scrubbed)  # key text retained
        self.assertIn(_redact(raw), scrubbed)
        self.assertEqual(len(result.findings), 1)

    def test_duplicate_secret_single_finding(self):
        raw = "AKIA1234567890ABCDEF"
        text = f"{raw}\nand again {raw}"
        scrubbed, result = scrub_text_for_secrets(text)
        # Deduped to one finding by fingerprint...
        self.assertEqual(len(result.findings), 1)
        # ...but every occurrence is still scrubbed.
        self.assertNotIn(raw, scrubbed)

    def test_multiple_secrets_on_single_line(self):
        aws = "AKIA1234567890ABCDEF"
        gh = "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZabcd"
        text = f"export AWS={aws} GH={gh} done"
        scrubbed, result = scrub_text_for_secrets(text)
        # Both raw values absent
        self.assertNotIn(aws, scrubbed)
        self.assertNotIn(gh, scrubbed)
        # Both redacted forms present
        self.assertIn(_redact(aws), scrubbed)
        self.assertIn(_redact(gh), scrubbed)
        # Line stays readable / structurally intact
        self.assertTrue(scrubbed.startswith("export AWS="))
        self.assertIn(" GH=", scrubbed)
        self.assertTrue(scrubbed.endswith(" done"))
        self.assertEqual(len(result.findings), 2)
        # Serialized result leaks no raw secret
        blob = repr(asdict(result))
        self.assertNotIn(aws, blob)
        self.assertNotIn(gh, blob)

    def test_oversized_text_is_omitted_not_returned_raw(self):
        raw = "AKIA1234567890ABCDEF"
        text = raw + ("x" * 50)
        scrubbed, result = scrub_text_for_secrets(text, max_chars=10)
        # The raw oversized text is never returned/injected.
        self.assertNotIn(text, scrubbed)
        self.assertNotIn(raw, scrubbed)
        self.assertTrue(result.omitted)
        self.assertEqual(result.findings, [])
        # Summary carries none of the raw context.
        self.assertNotIn(raw, result.summary)

    def test_serialized_result_has_no_raw_secret(self):
        raw = "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef"
        _, result = scrub_text_for_secrets(f"ANTHROPIC_API_KEY={raw}")
        self.assertNotIn(raw, repr(asdict(result)))


# ---------------------------------------------------------------------------
# Pre-context findings flow into the receipt evidence (merge in pipeline shape)
# ---------------------------------------------------------------------------

class TestPreContextEvidenceIntegration(unittest.TestCase):

    def test_pre_context_finding_becomes_evidence_capsule(self):
        from openshard.history.shard_contract import (
            build_shard_receipt,
            render_full_shard_receipt,
        )
        raw = "AKIA1234567890ABCDEF"
        _, result = scrub_text_for_secrets(
            f"key={raw}", source_label="<model-context>"
        )
        # Mirrors what run/pipeline.py serialises into the entry.
        entry = {
            "task": "do work",
            "timestamp": "2026-04-13T06:24:08.695472Z",
            "execution_model": "anthropic/claude-sonnet-4-6",
            "summary": "Done.",
            "secret_scan_result": asdict(result),
        }
        receipt = build_shard_receipt(entry)
        secret_caps = [c for c in receipt.evidence_capsules if c.kind == "secret_scan"]
        self.assertEqual(len(secret_caps), 1)
        self.assertEqual(secret_caps[0].path, "<model-context>")
        # Rendered receipt never contains the raw secret.
        self.assertNotIn(raw, render_full_shard_receipt(receipt))
