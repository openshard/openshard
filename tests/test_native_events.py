"""Tests for OSN (OpenShard Native) canonical Event embedding (Migration 6)."""

from __future__ import annotations

import unittest

from openshard.history.shard_contract import build_shard_receipt

# ---------------------------------------------------------------------------
# Shared helpers (mirrors tests/test_event_receipt_wiring.py)
# ---------------------------------------------------------------------------


def _assert_no_unsafe(text: str) -> None:
    for needle in (
        "C:\\", "C:/", "/Users/", "/home/", "/etc/",
        "sk-", "AKIA", "api_key=", "password=", "secret=",
    ):
        assert needle.lower() not in text.lower(), (
            f"unsafe substring {needle!r} leaked in: {text!r}"
        )


def _entry(**extra) -> dict:
    base = {
        "run_id": "2026-06-01T00:00:00Z",
        "timestamp": "2026-06-01T00:00:00Z",
        "shard_id": "shard-20260601-0001",
        "attempt_number": 1,
        "executor": "native",
    }
    base.update(extra)
    return base




def _tool_trace() -> list[dict]:
    return [
        {"tool": "read_file", "ok": True, "approved": True, "output_chars": 120, "error": None},
        {"tool": "run_verification", "ok": False, "approved": True, "output_chars": 0, "error": "exit 1"},
    ]


# ---------------------------------------------------------------------------
# Unit tests: _build_native_events
# ---------------------------------------------------------------------------




# ---------------------------------------------------------------------------
# Integration: _log_run wiring
# ---------------------------------------------------------------------------


class _FakeFile:
    def __init__(self, sink: list[str]):
        self._sink = sink

    def write(self, s: str) -> int:
        self._sink.append(s)
        return len(s)

    def flush(self) -> None:
        pass

    def fileno(self) -> int:
        return 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass








# ---------------------------------------------------------------------------
# No duplicates: events_for_run must not double-count an embedded-events entry
# ---------------------------------------------------------------------------




# ---------------------------------------------------------------------------
# Legacy native entries (no "events" key) still project via Migration 3
# ---------------------------------------------------------------------------


class TestLegacyNativeEntryStillProjects(unittest.TestCase):
    def test_legacy_native_entry_without_events_key_builds_receipt(self):
        entry = {
            "executor": "native",
            "workflow": "native",
            "task": "legacy native task",
            "timestamp": "2025-01-01T00:00:00Z",
            "run_id": "2025-01-01T00:00:00Z",
            "shard_id": "shard-20250101-0001",
        }
        self.assertNotIn("events", entry)
        receipt = build_shard_receipt(entry)
        # No timeline/checkpoints/steps fixtures on disk -> no events, but
        # this must not raise and must not fabricate any.
        self.assertEqual(receipt.events, [])


# ---------------------------------------------------------------------------
# Receipt / CLI see the exact embedded native events, unchanged
# ---------------------------------------------------------------------------




if __name__ == "__main__":
    unittest.main()
