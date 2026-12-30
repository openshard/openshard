from __future__ import annotations

import json
import unittest
from pathlib import Path

import click
from click.testing import CliRunner

from openshard.cli.main import _render_log_entry
from openshard.history.native_steps import (
    NativeStepEvent,
    _dict_to_event,
    _event_to_dict,
    load_native_step_events,
    native_step_events_for_run,
)


def _make_event(**kwargs) -> NativeStepEvent:
    defaults: dict = dict(
        run_id="2025-01-01T00:00:00Z",
        step_name="preflight",
        status="passed",
    )
    defaults.update(kwargs)
    return NativeStepEvent(**defaults)


def _write_steps(events: list[NativeStepEvent]) -> Path:
    path = Path(".openshard") / "native_steps.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for evt in events:
            fh.write(json.dumps(_event_to_dict(evt)) + "\n")
    return path


def _render(entry: dict, detail: str = "more") -> str:
    @click.command()
    def cmd():
        _render_log_entry(entry, detail)

    return CliRunner().invoke(cmd).output


def _make_run_entry(**kwargs) -> dict:
    base = {
        "task": "test task",
        "timestamp": "2025-01-01T00:00:00Z",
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


class TestNativeStepEventDataclass(unittest.TestCase):

    def test_post_init_enforces_raw_content_stored_false(self):
        evt = NativeStepEvent(raw_content_stored=True)
        self.assertIs(evt.raw_content_stored, False)

    def test_event_id_is_unique(self):
        a = NativeStepEvent()
        b = NativeStepEvent()
        self.assertNotEqual(a.event_id, b.event_id)
        self.assertTrue(len(a.event_id) > 0)

    def test_timestamp_format(self):
        evt = NativeStepEvent()
        self.assertRegex(evt.timestamp, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class TestNativeStepEventSerialization(unittest.TestCase):

    def test_round_trip_all_fields(self):
        evt = NativeStepEvent(
            run_id="run-xyz",
            step_index=3,
            step_name="verify",
            stage="verification",
            status="passed",
            summary="tests passed",
            tool_name="run_verification",
            policy_decision="allowed",
            approval_required=True,
            approval_granted=True,
            verification_status="passed",
            retry_count=1,
            duration_ms=420,
            metadata={"exit_code": 0},
        )
        d = _event_to_dict(evt)
        roundtrip = _dict_to_event(d)
        self.assertEqual(roundtrip.run_id, "run-xyz")
        self.assertEqual(roundtrip.step_index, 3)
        self.assertEqual(roundtrip.step_name, "verify")
        self.assertEqual(roundtrip.stage, "verification")
        self.assertEqual(roundtrip.status, "passed")
        self.assertEqual(roundtrip.summary, "tests passed")
        self.assertEqual(roundtrip.tool_name, "run_verification")
        self.assertEqual(roundtrip.policy_decision, "allowed")
        self.assertIs(roundtrip.approval_required, True)
        self.assertIs(roundtrip.approval_granted, True)
        self.assertEqual(roundtrip.verification_status, "passed")
        self.assertEqual(roundtrip.retry_count, 1)
        self.assertEqual(roundtrip.duration_ms, 420)
        self.assertEqual(roundtrip.metadata, {"exit_code": 0})
        self.assertIs(roundtrip.raw_content_stored, False)

    def test_all_required_keys_present(self):
        d = _event_to_dict(_make_event())
        for key in (
            "schema_version", "event_id", "run_id", "timestamp",
            "step_index", "step_name", "stage", "status", "summary",
            "tool_name", "policy_decision", "approval_required", "approval_granted",
            "verification_status", "retry_count", "duration_ms", "metadata",
            "raw_content_stored",
        ):
            self.assertIn(key, d, f"missing key: {key}")

    def test_raw_content_stored_always_false_in_dict(self):
        evt = NativeStepEvent(raw_content_stored=True)
        d = _event_to_dict(evt)
        self.assertIs(d["raw_content_stored"], False)


class TestLoadNativeStepEvents(unittest.TestCase):

    def test_load_returns_native_step_event_instances(self):
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_steps([
                _make_event(run_id="run-A", step_name="preflight", status="passed"),
                _make_event(run_id="run-A", step_name="observe", status="passed"),
            ])
            events = load_native_step_events()
            self.assertEqual(len(events), 2)
            self.assertIsInstance(events[0], NativeStepEvent)
            self.assertEqual(events[0].step_name, "preflight")
            self.assertEqual(events[1].step_name, "observe")

    def test_load_skips_malformed_lines(self):
        runner = CliRunner()
        with runner.isolated_filesystem():
            path = Path(".openshard") / "native_steps.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("w", encoding="utf-8") as fh:
                fh.write(json.dumps(_event_to_dict(_make_event(step_name="good"))) + "\n")
                fh.write("not valid json\n")
                fh.write("\n")
                fh.write(json.dumps(_event_to_dict(_make_event(step_name="also-good"))) + "\n")
            events = load_native_step_events()
            self.assertEqual(len(events), 2)
            self.assertEqual(events[0].step_name, "good")
            self.assertEqual(events[1].step_name, "also-good")

    def test_missing_file_returns_empty_list(self):
        runner = CliRunner()
        with runner.isolated_filesystem():
            result = load_native_step_events()
            self.assertEqual(result, [])


class TestFilterByRunId(unittest.TestCase):

    def test_filter_by_run_id(self):
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_steps([
                _make_event(run_id="run-A", step_name="preflight"),
                _make_event(run_id="run-A", step_name="observe"),
                _make_event(run_id="run-B", step_name="preflight"),
            ])
            a_events = native_step_events_for_run("run-A")
            self.assertEqual(len(a_events), 2)
            b_events = native_step_events_for_run("run-B")
            self.assertEqual(len(b_events), 1)
            c_events = native_step_events_for_run("run-C")
            self.assertEqual(c_events, [])

    def test_missing_file_for_run_returns_empty_list(self):
        runner = CliRunner()
        with runner.isolated_filesystem():
            result = native_step_events_for_run("run-X")
            self.assertEqual(result, [])


class TestRawContentStoredEnforcement(unittest.TestCase):

    def test_loaded_event_always_false(self):
        runner = CliRunner()
        with runner.isolated_filesystem():
            path = Path(".openshard") / "native_steps.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            record = _event_to_dict(_make_event())
            record["raw_content_stored"] = True
            path.write_text(json.dumps(record) + "\n", encoding="utf-8")
            events = load_native_step_events()
            self.assertEqual(len(events), 1)
            self.assertIs(events[0].raw_content_stored, False)


class TestStepRendering(unittest.TestCase):

    def test_default_detail_shows_no_step_events(self):
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_steps([_make_event(run_id="2025-01-01T00:00:00Z", step_name="preflight")])
            entry = _make_run_entry(timestamp="2025-01-01T00:00:00Z")
            out = _render(entry, detail="default")
            self.assertNotIn("[native steps]", out)


    def test_no_step_events_shows_nothing(self):
        runner = CliRunner()
        with runner.isolated_filesystem():
            entry = _make_run_entry(timestamp="2025-01-01T00:00:00Z")
            out = _render(entry, detail="full")
            self.assertNotIn("[native steps]", out)

    def test_non_native_run_shows_no_step_events(self):
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_steps([_make_event(run_id="2025-01-01T00:00:00Z", step_name="preflight")])
            entry = {
                "task": "test task",
                "timestamp": "2025-01-01T00:00:00Z",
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
                "workflow": "direct",
            }
            out = _render(entry, detail="full")
            self.assertNotIn("[native steps]", out)


if __name__ == "__main__":
    unittest.main()
