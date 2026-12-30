from __future__ import annotations

import unittest


def _approval_request(requires_approval: bool = True, action: str = "write") -> dict:
    return {
        "source": "approval_gate",
        "requires_approval": requires_approval,
        "reason": "budget exceeded",
        "action": action,
        "proposed_files": 3,
        "budget_max_files": 2,
        "prompt": "",
        "warnings": [],
    }


def _approval_receipt(granted: bool, action: str = "write", reason: str = "") -> dict:
    return {
        "source": "approval_gate",
        "requested": True,
        "granted": granted,
        "action": action,
        "reason": reason,
    }


def _secret_scan_result(findings_count: int = 1) -> dict:
    findings = [
        {
            "kind": "anthropic_key",
            "path": "config.py",
            "line": 10,
            "redacted": "sk-ant-...XXXX",
            "severity": "Critical",
            "fingerprint": "abc123def456",
        }
    ] * findings_count
    return {
        "scanned_files_count": 5,
        "findings": findings,
        "blocked": False,
        "summary": f"{findings_count} finding(s)",
    }














class TestReceiptRendering(unittest.TestCase):




    def test_old_receipt_without_policy_decisions_renders_safely(self):
        from openshard.history.shard_contract import build_shard_receipt, render_full_shard_receipt

        entry = {
            "task": "old task",
            "status": "completed",
            "timestamp": "2025-01-01T00:00:00Z",
        }
        receipt = build_shard_receipt(entry)
        out = render_full_shard_receipt(receipt)
        self.assertNotIn("POLICY DECISIONS", out)


if __name__ == "__main__":
    unittest.main()
