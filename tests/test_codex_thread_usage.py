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


def test_active_thread_sync_keeps_model_effort_and_native_dollars(tmp_path, monkeypatch):
    from openshard.sync import client
    from openshard.sync.config import PlatformLink
    from openshard.sync.usage import build_usage_envelope

    data = response()
    data["nativeUsageUsdMicros"] = 123456
    for group in data["groups"]:
        group.update(model="gpt-6.3-astra", reasoningEffort="xhigh")
    read = MagicMock(return_value=data)
    monkeypatch.setattr(lookup, "_read", read)
    row = entry()
    row["capture"]["models_seen"] = []
    row.pop("execution_model")
    rid = row["receipt_id"]
    record = {"receipt_id": rid, "state": "synced", "endpoint": "fixture", "organisation_id": "org",
              "synced_at": "2026-01-01T00:00:00Z", "record_hash": "hash"}
    records = {rid: record}
    link = PlatformLink("fixture", "org", "fixture", None, "test")
    monkeypatch.setattr(client, "stored_shard_hash", lambda _: "hash")
    env = {"CODEX_THREAD_ID": THREAD, "OPENSHARD_CODEX_USAGE": "1"}

    def poll(context, rows, when=1767225600):
        client._poll_usage(tmp_path, link, rows, records, client.FlushReport(), context, when, None)

    poll({}, [row])
    poll({**env, "CODEX_THREAD_ID": "different"}, [row])
    poll(env, [row, entry("rcpt_" + "b" * 32)])
    read.assert_not_called()
    poll(env, [row])
    poll(env, [row])
    poll(env, [row], 1767235600)
    read.assert_called_once_with(THREAD)
    saved = load_usage_attestations(tmp_path / ".openshard")
    assert len(saved) == 1
    envelope = build_usage_envelope(row, saved, core_version="test")
    for block in (envelope["usage"], envelope["evidence"][0]["usage"]):
        assert block["model"]["id"] == "gpt-6.3-astra"
        assert block["model"]["effort"] == "xhigh"
        assert block["cost"]["usd"] == 0.123456
        assert block["cost"]["status"] == "reconciled"
        assert block["cost"].get("kind") != "provider_billed"
    assert "xhigh" in " ".join(usage_cmd.render_usage(rid, envelope["usage"]))


def test_groups_never_guess_one_model_or_effort():
    data = response()
    a, b = data["groups"]
    a.update(model="gpt-6.2-sol", reasoningEffort="high")
    b.update(model="gpt-6.3-astra", reasoningEffort="max")
    model = lookup._estimate(data, THREAD)["model"]
    assert model["id"] is None and len(model["models"]) == 2 and "effort" not in model
    b.update(model=a["model"])
    assert "effort" not in lookup._estimate(data, THREAD)["model"]
    a.update(reasoningEffort="private")
    b.update(reasoningEffort="private")
    assert "private" not in str(lookup._estimate(data, THREAD))
    b.pop("model")
    assert lookup._estimate(data, THREAD)["model"]["id"] is None


def test_usd_without_token_split_and_rate_fallback_are_distinct():
    data = response()
    data["groups"] = [{"model": "gpt-6.3-astra", "inputTokens": None}]
    usage = lookup._estimate(data, THREAD)
    assert usage["tokens"]["total"] is None
    assert usage["cost"]["kind"] == "runtime_estimate"
    data = response()
    del data["estimatedUsageUsdMicros"]
    for group in data["groups"]:
        group.update(model="gpt-6.3-astra", reasoningEffort="high")
    cost = lookup._estimate(data, THREAD)["cost"]
    assert cost["usd"] == pytest.approx(0.001336)
    assert cost["kind"] == "calculated_estimate"
    assert cost["rate"]["model_id"] == "gpt-6.3-astra"
    data["groups"][0]["model"] = "gpt-6.2-sol"
    assert lookup._estimate(data, THREAD)["cost"]["usd"] is None


BUCKETS = [{"startDate": "2026-12-28", "tokens": 1400}, {"startDate": "2026-12-27", "tokens": 600}]


def _account(monkeypatch, *args, reply=None):
    monkeypatch.setattr(lookup, "_ask_app_server", lambda params: reply if reply is not None else {"dailyUsageBuckets": BUCKETS})
    return CliRunner().invoke(usage_cmd.usage_group, ["account", *args])


def test_account_totals_stay_on_the_computer_without_send(monkeypatch):
    monkeypatch.setattr(usage_cmd, "_send_account_days", lambda _: pytest.fail("nothing was asked to be sent"))
    result = _account(monkeypatch)
    assert result.exit_code == 0, result.output
    assert "2,000 tokens on 2 days, 2026-12-27 to 2026-12-28." in result.output and "Not sent" in result.output
    assert "$" not in result.output


@pytest.mark.parametrize("status,text", [(200, "Sent to your organisation."), (404, "can't take account usage yet"), (401, "Not sent")])
def test_send_posts_only_dates_and_tokens(monkeypatch, status, text):
    from openshard.sync import config, transport

    posted = []
    monkeypatch.setattr(config, "resolve_sync_link", lambda: config.PlatformLink(
        endpoint="https://api.example.test", organisation_id="org-1", api_key="osk_x", source="file", linked_at=None))
    monkeypatch.setattr(transport.HttpsPlatformTransport, "_post",
                        lambda self, url, body, classify: posted.append((url, body)) or classify(status))
    result = _account(monkeypatch, "--send")
    assert text in result.output and (result.exit_code == 0) == (status == 200)
    assert posted == [("https://api.example.test/v1/orgs/org-1/account-usage", {
        "contract": "openshard.account-usage", "contract_version": "1", "provider": "openai",
        "days": [{"date": "2026-12-27", "tokens": 600}, {"date": "2026-12-28", "tokens": 1400}]})]


@pytest.mark.parametrize("reply", [
    {}, {"dailyUsageBuckets": []}, {"dailyUsageBuckets": [{"startDate": "soon", "tokens": 1}]},
    {"dailyUsageBuckets": [{"startDate": "2026-12-28", "tokens": None}]}, {"dailyUsageBuckets": ["x"]},
])
def test_an_unreadable_account_reply_is_an_error_not_zero(monkeypatch, reply):
    monkeypatch.setattr(usage_cmd, "_send_account_days", lambda _: pytest.fail("unreadable usage must not be sent"))
    result = _account(monkeypatch, "--send", reply=reply)
    assert result.exit_code == 1 and "tokens on" not in result.output


ENDS = 1_798_166_340  # 2026-12-25T02:39:00Z
WINDOW = {"usedPercent": 32, "windowDurationMins": 300, "resetsAt": ENDS}
READING = {"plan": "plus", "ends_at": "2026-12-25T02:39:00Z", "used_percent": 32}


@pytest.fixture
def limits(monkeypatch, tmp_path):
    """The limits command with a fake Codex and Platform, and its setting in a folder of its own."""
    from openshard.sync import account_limits, config, transport

    posted, state = [], {"reply": {"rateLimits": {"planType": "plus", "primary": WINDOW}}, "status": 200, "reads": 0}

    def ask(params, method):
        assert (params, method) == ({}, "account/rateLimits/read")
        state["reads"] += 1
        return state["reply"]

    link = config.PlatformLink(endpoint="https://api.example.test", organisation_id="org-1", api_key="osk_x", source="file", linked_at=None)
    monkeypatch.setattr(lookup, "_ask_app_server", ask)
    monkeypatch.setattr(config, "resolve_sync_link", lambda env=None: link)
    monkeypatch.setattr(account_limits, "resolve_sync_link", lambda env=None: link)
    monkeypatch.setattr(account_limits, "_settings_path", lambda env: tmp_path / "account-limits.json")
    monkeypatch.setattr(account_limits, "_next_read", 0.0)
    monkeypatch.setattr(transport.HttpsPlatformTransport, "_post",
                        lambda self, url, body, classify: posted.append((url, body)) or classify(state["status"]))
    state.update(posted=posted, module=account_limits, run=lambda *a: CliRunner().invoke(usage_cmd.usage_group, ["limits", *a]))
    return state


def test_limit_stays_on_the_computer_without_send(limits):
    result = limits["run"]()
    assert result.exit_code == 0, result.output
    assert "32% of the five-hour limit" in result.output and "Not sent" in result.output
    assert limits["posted"] == [] and limits["module"].send_when_due({}) is False


@pytest.mark.parametrize("status,text", [(200, "Sent to your organisation."), (404, "can't take account limits yet"), (401, "Not sent")])
def test_limit_send_posts_only_plan_percent_and_end(limits, status, text):
    limits["status"] = status
    result = limits["run"]("--send")
    assert text in result.output and (result.exit_code == 0) == (status == 200)
    assert limits["posted"] == [("https://api.example.test/v1/orgs/org-1/account-limits", {
        "contract": "openshard.account-limits", "contract_version": "1", "provider": "openai", "plan": "plus",
        "windows": [{"ends_at": "2026-12-25T02:39:00Z", "used_percent": 32}]})]


def test_auto_sends_every_ten_minutes_until_turned_off(limits):
    due = limits["module"].send_when_due
    assert limits["run"]("--auto", "on").exit_code == 0
    assert due({"OPENSHARD_PLATFORM_SYNC": "off"}) is False
    assert due({}) is True and due({}) is False and len(limits["posted"]) == 1
    limits["module"]._next_read = 0.0
    assert limits["run"]("--auto", "off").exit_code == 0
    assert due({}) is False and limits["reads"] == 1


def test_auto_survives_an_unreadable_codex(limits):
    limits["run"]("--auto", "on")
    limits["reply"] = {}
    assert limits["module"].send_when_due({}) is False and limits["posted"] == []


@pytest.mark.parametrize("found,expected", [
    ({"planType": "plus", "primary": {**WINDOW, "windowDurationMins": 10080}, "secondary": WINDOW}, READING),
    ({"planType": "A plan", "primary": WINDOW}, {**READING, "plan": None}),
    ({"primary": {**WINDOW, "windowDurationMins": 10080}}, None),
    ({"primary": {**WINDOW, "resetsAt": None}}, None),
])
def test_only_an_open_five_hour_window_is_read(limits, found, expected):
    limits["reply"] = {"rateLimits": found}
    assert lookup.read_five_hour_limit() == expected


@pytest.mark.parametrize("reply", [{}, {"rateLimits": {"primary": {**WINDOW, "usedPercent": None}}}, {"rateLimits": {"primary": {**WINDOW, "resetsAt": "soon"}}}])
def test_an_unreadable_limit_is_an_error_not_zero(limits, reply):
    limits["reply"] = reply
    assert limits["run"]("--send").exit_code == 1 and limits["posted"] == []


def test_the_sync_timer_sends_the_limit(limits, monkeypatch, tmp_path):
    from openshard.sync import client

    ticks = iter([True, False])
    monkeypatch.setattr(client, "_next_tick", lambda stop, wait: next(ticks))
    monkeypatch.setattr(client, "resolve_link", lambda env: object())
    monkeypatch.setattr(client, "flush_repos", lambda *a, **k: [])
    limits["run"]("--auto", "on")
    client.sync_periodically(MagicMock(), repos=lambda: [], env={})
    assert len(limits["posted"]) == 1
