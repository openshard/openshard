"""Codex estimates must never spill across threads, receipts or counter boundaries."""
import json
from io import BytesIO
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from openshard.adapters import codex_thread_usage as lookup
from openshard.cli import usage_cmd
from openshard.history.usage_evidence import effective_usage, load_usage_attestations
from tests.test_openai_usage import THREAD, entry, notification, reconcile_app_server_usage


def response():
    group = dict(inputTokens=100, cachedInputTokens=70, netNewInputTokens=30, outputTokens=10, totalTokens=110)
    return {"threadId": THREAD, "estimatedUsageUsdMicros": 4321, "groups": [group, group.copy()]}


def test_lookup_requests_only_selected_thread_and_closes(monkeypatch):
    stream = BytesIO()
    proc = MagicMock(stdin=stream, stdout=BytesIO(
        (json.dumps({"id": 1, "result": {}}) + "\n" + json.dumps({
            "id": 2, "result": {"summary": {"totalTokens": 9999}, "threadUsage": response()},
        }) + "\n").encode()
    ))
    proc.poll.return_value = None
    proc.__enter__.return_value = proc
    monkeypatch.setattr(lookup.shutil, "which", lambda _: __file__)
    monkeypatch.setattr(lookup.subprocess, "Popen", lambda *a, **kw: proc)
    assert lookup._read(THREAD) == response()
    requests = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert [r["method"] for r in requests] == ["initialize", "initialized", "account/usage/read"]
    assert requests[-1]["params"] == {"threadId": THREAD}
    proc.kill.assert_called_once()


def test_cli_estimates_are_idempotent_and_measured_usage_wins(monkeypatch, tmp_path):
    row = entry()
    monkeypatch.setattr(usage_cmd, "_history", lambda: (tmp_path, [row]))
    monkeypatch.setattr(lookup, "_read", lambda _: response())
    run = CliRunner()
    for _ in range(2):
        result = run.invoke(usage_cmd.usage_group, ["reconcile", "codex", "--json"])
        assert result.exit_code == 0, result.output
    saved = load_usage_attestations(tmp_path / ".openshard")
    assert len(saved) == 1
    usage = effective_usage(row, saved)
    tokens = usage["tokens"]
    assert tokens["status"] == "estimated"
    assert (tokens["total"], tokens["input"], tokens["cache_read"], tokens["output"]) == (220, 60, 140, 20)
    assert usage["cost"]["usd"] == 0.004321 and usage["cost"]["kind"] == "runtime_estimate"
    reconcile_app_server_usage(tmp_path, [row], notification())
    assert effective_usage(row, load_usage_attestations(tmp_path / ".openshard"))["tokens"]["total"] == 5300
    monkeypatch.setattr(lookup, "_read", lambda _: pytest.fail("already measured"))
    assert lookup.reconcile_thread(tmp_path, [row], row).outcome == "unavailable"


@pytest.mark.parametrize("patch", [
    {"threadId": "other"}, {"groups": []}, {"estimatedUsageUsdMicros": True},
    {"groups": [{}]}, {"groups": [{**response()["groups"][0], "totalTokens": 180}]},
    {"groups": [{**response()["groups"][0], "cachedInputTokens": 101}]},
])
def test_unusable_reply_writes_nothing(patch, tmp_path, monkeypatch):
    monkeypatch.setattr(lookup, "_read", lambda _: {**response(), **patch})
    row = entry()
    assert lookup.reconcile_thread(tmp_path, [row], row).outcome == "unavailable"
    assert not (tmp_path / ".openshard").exists()


def test_unbound_and_ambiguous_skip_network(tmp_path, monkeypatch):
    monkeypatch.setattr(lookup, "_read", lambda _: pytest.fail("must not query Codex"))
    row = entry()
    assert lookup.reconcile_thread(tmp_path, [], {}).outcome == "no_match"
    assert lookup.reconcile_thread(tmp_path, [row, row], row).outcome == "ambiguous"


def test_account_response_and_auth_failures_never_create_usage(tmp_path, monkeypatch):
    row = entry()
    for reply in [{"summary": {"totalTokens": 123}}, {"error": {"message": "private"}}]:
        monkeypatch.setattr(lookup, "_read", lambda _, reply=reply: reply)
        result = lookup.reconcile_thread(tmp_path, [row], row)
        assert result.outcome == "unavailable" and "private" not in result.detail
    assert not (tmp_path / ".openshard").exists()
