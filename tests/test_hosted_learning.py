"""Hosted hook boundaries against a fake HTTP transport; no providers are called."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from openshard.history.receipt_evidence import learning_block
from openshard.sync.config import PlatformLink

REPOSITORY = "github.com/acme/shop"
RECEIPTS = ["rcpt_" + "a" * 32, "rcpt_" + "b" * 32]
LINK = PlatformLink("https://platform.example", "11111111-1111-1111-1111-111111111111", "osk_fake_test_key", None, "env")


def packet():
    return {
        "schema_version": "openshard.learning-context.v1", "repository": REPOSITORY,
        "source": "hosted_receipts", "status": "used",
        "generated_at": datetime.now(UTC).isoformat(), "snapshot_id": "hl_" + "a" * 24,
        "scope": {"loaded_receipts": 2, "matched_receipts": 2, "truncated": False, "freshness_days": 90},
        "signals_considered": 1,
        "signals": [{"signal_id": "ls_" + "a" * 12, "kind": "verified_check_history", "check": "pytest tests/test_layout.py", "passed": 1, "failed": 1, "samples": 2, "receipt_ids": RECEIPTS}],
    }


@pytest.fixture
def linked(tmp_path, monkeypatch):
    from openshard.history import repo_identity
    from openshard.sync import config

    monkeypatch.setattr(repo_identity, "capture_repo_identity", lambda root: REPOSITORY)
    monkeypatch.setattr(config, "resolve_link", lambda env: LINK)
    return tmp_path


























def test_old_learning_projection_does_not_gain_hosted_fields():
    raw = {"status": "used", "used": True, "snapshot": {"status": "available"}, "supporting_receipt_ids": RECEIPTS}
    projected = learning_block({"learning": raw})
    assert "supporting_receipt_ids" not in projected
    assert "source" not in projected["snapshot"]
