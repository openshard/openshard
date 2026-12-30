"""Native Run Checkpoints v0 — comprehensive tests.

Covers:
  - NativeRunCheckpointEvent dataclass invariants
  - Serialization round-trip
  - Append-only JSONL logging and load helpers
  - raw_content_stored always False (triple enforcement)
  - Path protection
  - Rendering: --more / --full
  - CLI: checkpoints, resume-last
  - Pipeline integration
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock

import click
from click.testing import CliRunner

from openshard.analysis.repo import RepoFacts
from openshard.history.run_checkpoints import (
    NativeRunCheckpointEvent,
    _dict_to_event,
    _event_to_dict,
    load_run_checkpoint_events,
)


def _make_event(**kwargs) -> NativeRunCheckpointEvent:
    defaults: dict = dict(
        run_id="2026-01-01T00:00:00Z",
        workflow="native",
        executor="native",
        stage="plan",
        status="passed",
    )
    defaults.update(kwargs)
    return NativeRunCheckpointEvent(**defaults)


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


def _render(entry: dict, detail: str = "more") -> str:
    from openshard.cli.main import _render_log_entry

    @click.command()
    def cmd():
        _render_log_entry(entry, detail)

    return CliRunner().invoke(cmd).output


class TestNativeRunCheckpointEventDataclass(TestCase):

    def test_post_init_enforces_raw_content_stored_false(self):
        evt = NativeRunCheckpointEvent(raw_content_stored=True)  # type: ignore[call-arg]
        self.assertIs(evt.raw_content_stored, False)

    def test_event_id_is_unique(self):
        a = NativeRunCheckpointEvent()
        b = NativeRunCheckpointEvent()
        self.assertNotEqual(a.event_id, b.event_id)

    def test_event_id_is_nonempty(self):
        evt = NativeRunCheckpointEvent()
        self.assertTrue(evt.event_id)

    def test_timestamp_matches_iso_format(self):
        evt = NativeRunCheckpointEvent()
        self.assertRegex(evt.timestamp, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_files_list_default_is_independent(self):
        a = NativeRunCheckpointEvent()
        b = NativeRunCheckpointEvent()
        a.files.append("foo.py")
        self.assertEqual(b.files, [])


class TestSerialization(TestCase):

    def _full_event(self) -> NativeRunCheckpointEvent:
        return NativeRunCheckpointEvent(
            run_id="run-abc",
            workflow="native",
            executor="native",
            stage="verify",
            status="passed",
            workspace_path="/tmp/ws",
            sandbox_path="/tmp/ws",
            files=["src/foo.py", "src/bar.py"],
            verification_status="passed",
            retry_used=True,
            reason="",
        )

    def test_all_required_keys_present_in_dict(self):
        d = _event_to_dict(self._full_event())
        for key in [
            "schema_version", "event_id", "run_id", "timestamp", "workflow",
            "executor", "stage", "status", "workspace_path", "sandbox_path",
            "files", "verification_status", "retry_used", "reason", "raw_content_stored",
        ]:
            self.assertIn(key, d, f"Missing key: {key}")

    def test_raw_content_stored_always_false_in_dict(self):
        d = _event_to_dict(self._full_event())
        self.assertIs(d["raw_content_stored"], False)

    def test_dict_to_event_ignores_stored_true(self):
        d = _event_to_dict(self._full_event())
        d["raw_content_stored"] = True
        restored = _dict_to_event(d)
        self.assertIs(restored.raw_content_stored, False)

    def test_round_trip_preserves_stage_status_files(self):
        evt = self._full_event()
        restored = _dict_to_event(_event_to_dict(evt))
        self.assertEqual(restored.stage, evt.stage)
        self.assertEqual(restored.status, evt.status)
        self.assertEqual(restored.files, evt.files)
        self.assertEqual(restored.verification_status, evt.verification_status)
        self.assertEqual(restored.retry_used, evt.retry_used)
        self.assertEqual(restored.run_id, evt.run_id)

    def test_schema_version_preserved(self):
        d = _event_to_dict(NativeRunCheckpointEvent())
        self.assertEqual(d["schema_version"], 1)


class TestLogging(TestCase):

    def setUp(self):
        self._runner = CliRunner()
        self._td = self._runner.isolated_filesystem()
        self._td.__enter__()
        self._path = Path(".openshard") / "run_checkpoints.jsonl"

    def tearDown(self):
        self._td.__exit__(None, None, None)

    def test_missing_file_returns_empty_list(self):
        self.assertEqual(load_run_checkpoint_events(), [])


    def test_malformed_lines_skipped(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps(_event_to_dict(_make_event(stage="plan"))) + "\n")
            fh.write("not-valid-json\n")
            fh.write("\n")
            fh.write(json.dumps(_event_to_dict(_make_event(stage="generate"))) + "\n")
        events = load_run_checkpoint_events()
        self.assertEqual(len(events), 2)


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

    def test_event_to_dict_always_false(self):
        d = _event_to_dict(NativeRunCheckpointEvent())
        self.assertFalse(d["raw_content_stored"])


    def test_loaded_event_always_false_even_if_disk_has_true(self):
        path = Path(".openshard") / "run_checkpoints.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        d = _event_to_dict(_make_event())
        d["raw_content_stored"] = True
        with path.open("w") as fh:
            fh.write(json.dumps(d) + "\n")
        events = load_run_checkpoint_events()
        self.assertFalse(events[0].raw_content_stored)


class TestPrintRunCheckpointsBlock(TestCase):

    def setUp(self):
        self._runner = CliRunner()
        self._td = self._runner.isolated_filesystem()
        self._td.__enter__()

    def tearDown(self):
        self._td.__exit__(None, None, None)


    def test_native_run_no_checkpoints_renders_nothing(self):
        run_id = "2026-01-01T00:00:00Z"
        entry = _make_run_entry(timestamp=run_id, workflow="native")
        out = _render(entry, detail="more")
        self.assertNotIn("[checkpoints]", out)


# ---------------------------------------------------------------------------
# Pipeline integration
# ---------------------------------------------------------------------------

_DEFAULT_CONFIG_CP = {"approval_mode": "smart"}

_PYTHON_REPO_CP = RepoFacts(
    languages=["python"],
    package_files=[],
    framework=None,
    test_command="python -m pytest",
    risky_paths=[],
    changed_files=[],
)


def _make_manager_mock_cp():
    m = MagicMock()
    inv = MagicMock()
    inv.models = []
    m.get_inventory.return_value = inv
    m.providers = {"openrouter": MagicMock()}
    return m


