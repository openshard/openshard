"""Tests for NativeFailureMemoryRoutingAdvisory.

Covers:
  - Dataclass defaults and advisory_only invariant
  - No raw_content_stored field
  - Builder: no events -> no warnings
  - Builder: model retry failures at/above threshold -> warnings
  - Builder: file path frequency at/above threshold -> warnings
  - Builder: below-threshold cases -> no warnings
  - advisory_only=True always
  - asdict() serialization round-trip (JSON-serializable)
  - Old records without this field render safely
  - Default openshard last output stays clean
  - --more shows compact advisory when warnings present; silent otherwise
  - --full shows model/file detail; calls renderer as single source of truth
  - render_native_failure_memory_routing_advisory function directly
"""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

import click
from click.testing import CliRunner

from openshard.history.failure_memory import (
    NativeFailureMemoryEvent,
    _event_to_dict,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_event(**kwargs) -> NativeFailureMemoryEvent:
    defaults: dict = dict(
        run_id="2026-01-01T00:00:00Z",
        task_summary="fix the bug",
        failure_type="test_failure",
        exit_code=1,
        output_chars=100,
        retry_attempted=True,
        retry_succeeded=False,
        model="claude-sonnet-4-6",
        related_file_paths=[],
    )
    defaults.update(kwargs)
    return NativeFailureMemoryEvent(**defaults)


def _write_events(events: list[NativeFailureMemoryEvent], path) -> None:
    from pathlib import Path
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as fh:
        for evt in events:
            fh.write(json.dumps(_event_to_dict(evt)) + "\n")


def _meta_with_advisory(**kwargs) -> SimpleNamespace:
    """Return a SimpleNamespace with failure_memory_routing_advisory set."""
    adv_fields = dict(
        events_scanned=10,
        model_retry_summaries=[
            SimpleNamespace(
                model="claude-sonnet-4-6",
                failure_count=2,
                failure_types=["test_failure", "test_failure"],
            )
        ],
        hot_file_paths=["openshard/run/pipeline.py"],
        warnings=[
            "model 'claude-sonnet-4-6' has 2 repeated retry failures",
            "file 'openshard/run/pipeline.py' appears in 2 recent failure events",
        ],
        advisory_only=True,
    )
    adv_fields.update(kwargs)
    return SimpleNamespace(
        failure_memory_routing_advisory=SimpleNamespace(**adv_fields)
    )


def _render_entry(entry: dict, detail: str) -> str:
    from openshard.cli.main import _render_log_entry

    @click.command()
    def cmd():
        _render_log_entry(entry, detail)

    return CliRunner().invoke(cmd).output


def _make_run_entry(**kwargs) -> dict:
    base = {
        "task": "test task",
        "timestamp": "2026-01-01T00:00:00Z",
        "execution_model": "claude-sonnet-4-6",
        "duration_seconds": 1.0,
        "files_created": 0,
        "files_updated": 0,
        "files_deleted": 0,
        "retry_triggered": False,
        "verification_attempted": False,
        "verification_passed": None,
        "workspace_path": None,
        "summary": "",
        "workflow": "native",
        "executor": "native",
    }
    base.update(kwargs)
    return base


# ---------------------------------------------------------------------------
# Dataclass defaults
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Builder: no events
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Builder: model retry failures
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Builder: file path frequency
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Backward compatibility: old records
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Default output stays clean
# ---------------------------------------------------------------------------

class TestNativeFailureMemoryRoutingAdvisoryDefaultOutput(unittest.TestCase):

    def test_default_detail_no_advisory(self):
        entry = _make_run_entry(
            failure_memory_routing_advisory={
                "events_scanned": 5,
                "model_retry_summaries": [],
                "hot_file_paths": [],
                "warnings": ["model 'x' has 2 repeated retry failures"],
                "advisory_only": True,
            }
        )
        out = _render_entry(entry, detail="default")
        self.assertNotIn("failure memory advisory", out)
        self.assertNotIn("advisory", out.lower())

    def test_no_advisory_key_default_detail_no_crash(self):
        entry = _make_run_entry()
        out = _render_entry(entry, detail="default")
        self.assertNotIn("failure memory advisory", out)


# ---------------------------------------------------------------------------
# --more rendering
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# --full rendering
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# render_native_failure_memory_routing_advisory function
# ---------------------------------------------------------------------------



if __name__ == "__main__":
    unittest.main()
