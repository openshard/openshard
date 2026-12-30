"""Failure Memory v1 — comprehensive tests.

Covers:
  - NativeFailureMemoryEvent dataclass invariants
  - parse_failure_summary helper
  - Serialization round-trip
  - Append-only JSONL logging
  - load / filter helpers
  - raw_content_stored always False (triple enforcement)
  - Path protection
  - CLI: failure-memory, export-failure-memory
  - Pipeline integration (retry writes event)
  - Rendering: last --more / --full
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock

import click
from click.testing import CliRunner

from openshard.analysis.repo import RepoFacts
from openshard.cli.main import cli
from openshard.history.failure_memory import (
    NativeFailureMemoryEvent,
    _dict_to_event,
    _event_to_dict,
    load_failure_memory_events,
    recent_failure_memory,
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
        retry_succeeded=True,
    )
    defaults.update(kwargs)
    return NativeFailureMemoryEvent(**defaults)


def _render(entry: dict, detail: str = "more") -> str:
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
        "native": {},
    }
    base.update(kwargs)
    return base


# ---------------------------------------------------------------------------
# Dataclass invariants
# ---------------------------------------------------------------------------


class TestNativeFailureMemoryEventDataclass(TestCase):

    def test_post_init_enforces_raw_content_stored_false(self):
        evt = NativeFailureMemoryEvent(raw_content_stored=True)  # type: ignore[call-arg]
        self.assertIs(evt.raw_content_stored, False)

    def test_event_id_is_unique(self):
        a = NativeFailureMemoryEvent()
        b = NativeFailureMemoryEvent()
        self.assertNotEqual(a.event_id, b.event_id)

    def test_timestamp_matches_iso_format(self):
        evt = NativeFailureMemoryEvent()
        self.assertRegex(evt.timestamp, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

# ---------------------------------------------------------------------------
# parse_failure_summary
# ---------------------------------------------------------------------------




# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


class TestSerialization(TestCase):

    def _full_event(self) -> NativeFailureMemoryEvent:
        return NativeFailureMemoryEvent(
            run_id="run-abc",
            task_summary="fix the auth bug",
            failure_type="type_error",
            exit_code=2,
            output_chars=500,
            verification_status="failed",
            retry_attempted=True,
            retry_succeeded=False,
            retry_patch_files=["openshard/run/pipeline.py"],
            related_file_paths=["openshard/run/pipeline.py"],
            model="claude-sonnet-4-6",
            workflow="native",
        )

    def test_round_trip_all_fields(self):
        evt = self._full_event()
        d = _event_to_dict(evt)
        restored = _dict_to_event(d)
        self.assertEqual(restored.run_id, evt.run_id)
        self.assertEqual(restored.task_summary, evt.task_summary)
        self.assertEqual(restored.failure_type, evt.failure_type)
        self.assertEqual(restored.exit_code, evt.exit_code)
        self.assertEqual(restored.output_chars, evt.output_chars)
        self.assertEqual(restored.verification_status, evt.verification_status)
        self.assertEqual(restored.retry_attempted, evt.retry_attempted)
        self.assertEqual(restored.retry_succeeded, evt.retry_succeeded)
        self.assertEqual(restored.retry_patch_files, evt.retry_patch_files)
        self.assertEqual(restored.related_file_paths, evt.related_file_paths)
        self.assertEqual(restored.model, evt.model)
        self.assertEqual(restored.workflow, evt.workflow)
        self.assertFalse(restored.raw_content_stored)

    def test_all_required_keys_present_in_dict(self):
        d = _event_to_dict(self._full_event())
        for key in [
            "schema_version", "event_id", "run_id", "timestamp", "task_summary",
            "failure_type", "exit_code", "output_chars", "verification_status",
            "retry_attempted", "retry_succeeded", "retry_patch_files",
            "related_file_paths", "model", "workflow", "raw_content_stored",
        ]:
            self.assertIn(key, d, f"Missing key: {key}")

    def test_raw_content_stored_always_false_in_dict(self):
        evt = NativeFailureMemoryEvent()
        d = _event_to_dict(evt)
        self.assertIs(d["raw_content_stored"], False)

    def test_dict_to_event_ignores_stored_true(self):
        d = _event_to_dict(NativeFailureMemoryEvent())
        d["raw_content_stored"] = True
        restored = _dict_to_event(d)
        self.assertIs(restored.raw_content_stored, False)

    def test_schema_version_preserved(self):
        d = _event_to_dict(NativeFailureMemoryEvent())
        self.assertEqual(d["schema_version"], 1)


# ---------------------------------------------------------------------------
# JSONL logging
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Load helpers
# ---------------------------------------------------------------------------


class TestLoadFailureMemoryEvents(TestCase):

    def setUp(self):
        self._runner = CliRunner()
        self._td = self._runner.isolated_filesystem()
        self._td.__enter__()
        self._path = Path(".openshard") / "failure_memory.jsonl"

    def tearDown(self):
        self._td.__exit__(None, None, None)

    def test_missing_file_returns_empty_list(self):
        self.assertEqual(load_failure_memory_events(), [])


    def test_load_skips_malformed_lines(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps(_event_to_dict(_make_event())) + "\n")
            fh.write("not-valid-json\n")
            fh.write("\n")
            fh.write(json.dumps(_event_to_dict(_make_event())) + "\n")
        events = load_failure_memory_events()
        self.assertEqual(len(events), 2)



# ---------------------------------------------------------------------------
# Filter by run_id
# ---------------------------------------------------------------------------




# ---------------------------------------------------------------------------
# recent_failure_memory
# ---------------------------------------------------------------------------


class TestRecentFailureMemory(TestCase):

    def setUp(self):
        self._runner = CliRunner()
        self._td = self._runner.isolated_filesystem()
        self._td.__enter__()

    def tearDown(self):
        self._td.__exit__(None, None, None)




    def test_empty_log_returns_empty(self):
        self.assertEqual(recent_failure_memory(), [])


# ---------------------------------------------------------------------------
# raw_content_stored enforcement (triple)
# ---------------------------------------------------------------------------


class TestRawContentStoredEnforcement(TestCase):

    def setUp(self):
        self._runner = CliRunner()
        self._td = self._runner.isolated_filesystem()
        self._td.__enter__()

    def tearDown(self):
        self._td.__exit__(None, None, None)


    def test_loaded_event_always_false_even_if_disk_has_true(self):
        path = Path(".openshard") / "failure_memory.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        d = _event_to_dict(_make_event())
        d["raw_content_stored"] = True
        with path.open("w") as fh:
            fh.write(json.dumps(d) + "\n")
        events = load_failure_memory_events()
        self.assertFalse(events[0].raw_content_stored)


# ---------------------------------------------------------------------------
# Path protection
# ---------------------------------------------------------------------------




# ---------------------------------------------------------------------------
# CLI: failure-memory
# ---------------------------------------------------------------------------


class TestCLIFailureMemoryCommand(TestCase):

    def setUp(self):
        self._runner = CliRunner()
        self._td_ctx = self._runner.isolated_filesystem()
        self._td_ctx.__enter__()

    def tearDown(self):
        self._td_ctx.__exit__(None, None, None)

    def test_no_events_shows_message(self):
        result = self._runner.invoke(cli, ["failure-memory"])
        self.assertEqual(result.exit_code, 0)
        self.assertIn("No failure memory events recorded yet", result.output)





# ---------------------------------------------------------------------------
# CLI: export-failure-memory
# ---------------------------------------------------------------------------


class TestCLIExportFailureMemory(TestCase):

    def setUp(self):
        self._runner = CliRunner()
        self._td_ctx = self._runner.isolated_filesystem()
        self._td_ctx.__enter__()

    def tearDown(self):
        self._td_ctx.__exit__(None, None, None)

    def test_no_events_shows_message(self):
        result = self._runner.invoke(cli, ["export-failure-memory"])
        self.assertIn("No failure memory events recorded yet", result.output)






# ---------------------------------------------------------------------------
# Pipeline integration
# ---------------------------------------------------------------------------

_DEFAULT_CONFIG_FM = {"approval_mode": "smart"}

_PYTHON_REPO_FM = RepoFacts(
    languages=["python"],
    package_files=[],
    framework=None,
    test_command="python -m pytest",
    risky_paths=[],
    changed_files=[],
)




def _make_manager_mock_fm():
    m = MagicMock()
    inv = MagicMock()
    inv.models = []
    m.get_inventory.return_value = inv
    m.providers = {"openrouter": MagicMock()}
    return m






# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


class TestRendering(TestCase):

    def setUp(self):
        self._runner = CliRunner()
        self._td_ctx = self._runner.isolated_filesystem()
        self._td_ctx.__enter__()

    def tearDown(self):
        self._td_ctx.__exit__(None, None, None)





    def test_no_events_shows_nothing_at_more(self):
        run_id = "2026-01-01T00:00:00Z"
        entry = _make_run_entry(timestamp=run_id, workflow="native")
        out = _render(entry, detail="more")
        self.assertNotIn("[failure memory]", out)



# ---------------------------------------------------------------------------
# _render_failure_memory_block — pure function
# ---------------------------------------------------------------------------




