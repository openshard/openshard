"""The question asked of the Platform before a plugin is written: does this credential belong to this organisation?"""
from __future__ import annotations

import httpx
import pytest

from openshard.adapters.connected_capture_check import BELONGS, REFUSED, UNKNOWN, check_connection

ORG = "11111111-2222-4333-8444-555555555555"


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_it_posts_an_empty_body_to_the_events_address_with_the_credential():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(url=str(request.url), auth=request.headers["Authorization"], body=request.content)
        return httpx.Response(400, json={"error": {"code": "invalid_payload"}})

    check = check_connection("https://api.example.test/", ORG, "osc_abc", client=_client(handler))
    assert seen == {"url": f"https://api.example.test/v1/orgs/{ORG}/connected-captures/events",
                    "auth": "Bearer osc_abc", "body": b"{}"}
    assert (check.outcome, check.http_status) == (BELONGS, 400)


@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_credential_the_platform_turns_away_is_refused(status):
    check = check_connection("https://api.example.test", ORG, "osc_abc",
                             client=_client(lambda request: httpx.Response(status)))
    assert (check.outcome, check.http_status) == (REFUSED, status)


@pytest.mark.parametrize("status", [200, 429, 500, 503])
def test_any_other_answer_is_unknown_never_a_refusal(status):
    check = check_connection("https://api.example.test", ORG, "osc_abc",
                             client=_client(lambda request: httpx.Response(status)))
    assert check.outcome == UNKNOWN


def test_a_platform_that_cannot_be_reached_is_unknown():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    assert check_connection("https://api.example.test", ORG, "osc_abc", client=_client(handler)).outcome == UNKNOWN
