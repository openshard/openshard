"""Ask the Platform whether a connected-capture credential belongs to an organisation.

``openshard plugin claude`` writes a credential and an organisation id into the
plugin. When the two do not match, the Platform refuses every event a session
sends, and nothing on the machine says so. This check asks before the file is
written.

It posts an empty body to the events address. The Platform checks the
credential against the organisation first and only then reads the body, so a
credential that belongs is told its body is invalid and one that does not is
refused. Nothing is created either way.
"""
from __future__ import annotations

from dataclasses import dataclass

import httpx

BELONGS = "belongs"
REFUSED = "refused"  # the credential is not this organisation's, or was revoked
UNKNOWN = "unknown"  # the Platform could not be asked: never treated as a refusal


@dataclass(frozen=True)
class ConnectionCheck:
    outcome: str
    http_status: int | None = None


def check_connection(endpoint: str, organisation_id: str, token: str, *,
                     client: httpx.Client | None = None, timeout: float = 10.0) -> ConnectionCheck:
    """Whether *token* may add capture evidence to *organisation_id* at *endpoint*."""
    url = f"{endpoint.rstrip('/')}/v1/orgs/{organisation_id}/connected-captures/events"
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
    own = client is None
    http = client or httpx.Client(timeout=timeout)
    try:
        response = http.post(url, headers=headers, json={})
    except httpx.HTTPError:
        return ConnectionCheck(UNKNOWN)
    finally:
        if own:
            http.close()
    status = response.status_code
    if status in (401, 403, 404):
        return ConnectionCheck(REFUSED, status)
    if status in (400, 422):  # let in, then told the empty body is not a batch
        return ConnectionCheck(BELONGS, status)
    return ConnectionCheck(UNKNOWN, status)


__all__ = ["BELONGS", "REFUSED", "UNKNOWN", "ConnectionCheck", "check_connection"]
