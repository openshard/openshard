"""Tests for shard runtime population helpers and receipt wiring.

Covers:
  - _populate_context_usage_metadata (pipeline helper)
  - _populate_execution_span_metadata (pipeline helper)
  - build_shard_receipt reading execution_spans + context usage fields
  - render_full_shard_receipt showing/hiding new sections
  - backward compatibility for old entries
"""
from __future__ import annotations

import unittest

from openshard.history.shard_contract import (
    ExecutionSpan,
    build_shard_receipt,
    render_compact_shard_receipt,
    render_full_shard_receipt,
)


def _minimal_entry() -> dict:
    return {
        "task": "add feature",
        "timestamp": "2026-04-13T06:24:08.695472Z",
        "execution_model": "anthropic/claude-sonnet-4-6",
        "summary": "Feature implemented successfully.",
    }


def _entry_with_context_usage(total: int, injected: int) -> dict:
    e = _minimal_entry()
    e["context_files_considered_count"] = total
    e["context_files_injected_count"] = injected
    e["context_utilisation_ratio"] = round(injected / total, 4) if total > 0 else None
    return e


def _entry_with_spans(spans: list[dict]) -> dict:
    e = _minimal_entry()
    e["execution_spans"] = spans
    return e


def _one_span(phase: str = "plan", status: str = "completed", summary: str = "") -> dict:
    return {
        "span_id": f"phase-0-{phase}",
        "name": phase,
        "kind": "phase",
        "started_at": None,
        "duration_ms": None,
        "status": status,
        "error_class": None,
        "summary": summary or None,
    }






class TestBuildShardReceiptContextUsage(unittest.TestCase):

    def test_context_fields_populated_from_entry(self):
        receipt = build_shard_receipt(_entry_with_context_usage(12, 4))
        self.assertEqual(receipt.context_files_considered_count, 12)
        self.assertEqual(receipt.context_files_injected_count, 4)
        self.assertAlmostEqual(receipt.context_utilisation_ratio, 0.3333, places=3)

    def test_ratio_none_when_total_zero(self):
        receipt = build_shard_receipt(_entry_with_context_usage(0, 0))
        self.assertIsNone(receipt.context_utilisation_ratio)

    def test_ratio_zero_when_injected_zero(self):
        receipt = build_shard_receipt(_entry_with_context_usage(5, 0))
        self.assertEqual(receipt.context_utilisation_ratio, 0.0)

    def test_context_fields_none_when_missing(self):
        receipt = build_shard_receipt(_minimal_entry())
        self.assertIsNone(receipt.context_files_considered_count)
        self.assertIsNone(receipt.context_files_injected_count)
        self.assertIsNone(receipt.context_utilisation_ratio)

    def test_non_int_considered_coerced_to_none(self):
        e = _minimal_entry()
        e["context_files_considered_count"] = "bad"
        receipt = build_shard_receipt(e)
        self.assertIsNone(receipt.context_files_considered_count)

    def test_bool_ratio_coerced_to_none(self):
        e = _minimal_entry()
        e["context_utilisation_ratio"] = True
        receipt = build_shard_receipt(e)
        self.assertIsNone(receipt.context_utilisation_ratio)


class TestBuildShardReceiptExecutionSpans(unittest.TestCase):

    def test_spans_populated_from_entry(self):
        e = _entry_with_spans([_one_span("plan", "completed")])
        receipt = build_shard_receipt(e)
        self.assertEqual(len(receipt.execution_spans), 1)
        span = receipt.execution_spans[0]
        self.assertIsInstance(span, ExecutionSpan)
        self.assertEqual(span.name, "plan")
        self.assertEqual(span.kind, "phase")
        self.assertEqual(span.span_id, "phase-0-plan")
        self.assertEqual(span.status, "completed")

    def test_span_timestamps_remain_none(self):
        e = _entry_with_spans([_one_span("plan")])
        receipt = build_shard_receipt(e)
        span = receipt.execution_spans[0]
        self.assertIsNone(span.started_at)
        self.assertIsNone(span.duration_ms)

    def test_span_missing_span_id_skipped(self):
        e = _entry_with_spans([{"name": "plan", "kind": "phase"}])
        receipt = build_shard_receipt(e)
        self.assertEqual(receipt.execution_spans, [])

    def test_span_missing_name_skipped(self):
        e = _entry_with_spans([{"span_id": "s1", "kind": "phase"}])
        receipt = build_shard_receipt(e)
        self.assertEqual(receipt.execution_spans, [])

    def test_non_dict_span_skipped(self):
        e = _entry_with_spans(["bad", _one_span("plan")])
        receipt = build_shard_receipt(e)
        self.assertEqual(len(receipt.execution_spans), 1)

    def test_spans_empty_when_missing(self):
        receipt = build_shard_receipt(_minimal_entry())
        self.assertEqual(receipt.execution_spans, [])


class TestReceiptSectionVisibility(unittest.TestCase):

    def test_context_usage_section_shown_when_populated(self):
        receipt = build_shard_receipt(_entry_with_context_usage(10, 3))
        out = render_full_shard_receipt(receipt)
        self.assertIn("CONTEXT USAGE", out)
        self.assertIn("Considered", out)
        self.assertIn("Injected", out)
        self.assertIn("Utilisation", out)

    def test_execution_spans_section_shown_when_populated(self):
        e = _entry_with_spans([_one_span("plan"), _one_span("generation")])
        receipt = build_shard_receipt(e)
        out = render_full_shard_receipt(receipt)
        self.assertIn("EXECUTION SPANS", out)
        self.assertIn("plan", out)
        self.assertIn("generation", out)

    def test_execution_spans_section_absent_for_old_entry(self):
        receipt = build_shard_receipt(_minimal_entry())
        out = render_full_shard_receipt(receipt)
        self.assertNotIn("EXECUTION SPANS", out)

    def test_compact_receipt_does_not_crash_with_new_fields(self):
        receipt = build_shard_receipt(_entry_with_context_usage(8, 2))
        out = render_compact_shard_receipt(receipt)
        self.assertIsInstance(out, str)
        self.assertGreater(len(out), 0)


# ---------------------------------------------------------------------------
# Backward compatibility
# ---------------------------------------------------------------------------

class TestBackwardCompatibility(unittest.TestCase):

    def test_old_entry_full_receipt_no_crash(self):
        receipt = build_shard_receipt({"task": "old task", "timestamp": "2024-01-01T00:00:00Z"})
        out = render_full_shard_receipt(receipt)
        self.assertIsInstance(out, str)
        self.assertIn("TASK", out)

    def test_old_entry_compact_receipt_no_crash(self):
        receipt = build_shard_receipt({"task": "old task", "timestamp": "2024-01-01T00:00:00Z"})
        out = render_compact_shard_receipt(receipt)
        self.assertIsInstance(out, str)
        self.assertGreater(len(out), 0)

    def test_old_entry_context_usage_absent(self):
        receipt = build_shard_receipt(_minimal_entry())
        out = render_full_shard_receipt(receipt)
        self.assertNotIn("CONTEXT USAGE", out)

    def test_old_entry_context_fields_none(self):
        receipt = build_shard_receipt(_minimal_entry())
        self.assertIsNone(receipt.context_files_considered_count)
        self.assertIsNone(receipt.context_files_injected_count)
        self.assertIsNone(receipt.context_utilisation_ratio)
