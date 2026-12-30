from __future__ import annotations

import pytest

from openshard.policy.file_mutation import evaluate_file_write


@pytest.mark.parametrize("rel,expected", [
    ("src/app.py", "allow"),
    ("README.md", "allow"),
    (".env", "deny"),
    (".ENV", "deny"),
    (".env ", "deny"),
    ("id_rsa.", "deny"),
    (".env:stream", "deny"),
    ("sub /pyproject.toml.", "ask"),
    ("Pyproject.TOML", "ask"),
    ("sub\\.env", "deny"),
    ("config/.env.local", "deny"),
    ("certs/server.pem", "deny"),
    (".openshard/runs.jsonl", "deny"),
    (".git/config", "deny"),
    (".github/workflows/ci.yml", "ask"),
    ("pyproject.toml", "ask"),
    ("Dockerfile", "ask"),
])
def test_evaluate_file_write(rel, expected):
    assert evaluate_file_write(rel).decision == expected


def test_organisation_write_rules_only_tighten_builtin_policy():
    assert evaluate_file_write("src/app.py", blocked_patterns=("src/**",)).decision == "deny"
    ask = evaluate_file_write("docs/runbook.md", approval_patterns=("docs/**",))
    assert ask.decision == "ask"
    assert ask.source == "organisation_policy"
    # Organisation approval cannot loosen a built-in secret-path deny.
    assert evaluate_file_write(".env", approval_patterns=(".env",)).decision == "deny"








def _sandbox(tmp_path, files):
    sb = tmp_path / "sb"
    for rel, text in files.items():
        p = sb / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return sb










