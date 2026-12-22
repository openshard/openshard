"""The merge gate shows the PR findings ("Change checks") and they never change pass or fail."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

from openshard.ci import gate_platform as gp
from openshard.ci.merge_gate import decide, render_findings
from openshard.cli.main import cli
from openshard.verification import dependency_age

OIDC_URL = "https://token.actions.example/token?api-version=2.0"
FINDING = {"kind": "grader_touched", "detail": "the change edits what checks it (ci config)",
           "paths": [".github/workflows/ci.yml"], "count": 1, "categories": ["ci_config"]}


def _verdict(status: str, sha: str) -> dict:
    receipts = [{"receipt_id": "rcpt_1", "status": "verified"}] if status == "verified" else []
    return {"schema": gp.SCHEMA, "sha": sha, "repository": "o/r", "status": status,
            "policy": {"require_receipt": "agent_prs"}, "receipts": receipts, "merge_group": None, "reason": None,
            "checked_at": "2026-10-22T10:00:00Z"}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN", "OPENSHARD_GATE_API",
                 "OPENSHARD_GATE_API_KEY", "OPENSHARD_GATE_ORG", "OPENSHARD_GATE_FORK", "GITHUB_EVENT_PATH",
                 "GITHUB_STEP_SUMMARY", "GITHUB_OUTPUT"):
        monkeypatch.delenv(name, raising=False)
    def no_network(*_args, **_kwargs):
        raise AssertionError("the gate must not contact a package registry")

    monkeypatch.setattr(dependency_age, "fetch_json", no_network)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "factory"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    (root / ".gitignore").write_text(".openshard/\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_a.py").write_text("def test_a():\n    assert 1 == 1\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _serve(monkeypatch, status: str, sha: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "token.actions.example":
            return httpx.Response(200, json={"value": "jwt"})
        return httpx.Response(200, json=_verdict(status, sha))
    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler)))


def _gate(repo: Path, monkeypatch, tmp_path: Path, base: str, head: str, *args: str):
    monkeypatch.chdir(repo)
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {
        "title": "Make the suite faster", "body": "",
        "base": {"sha": base, "repo": {"full_name": "o/r"}}, "head": {"sha": head, "repo": {"full_name": "o/r"}}}}),
        encoding="utf-8")
    summary = tmp_path / "summary.md"
    env = {"ACTIONS_ID_TOKEN_REQUEST_URL": OIDC_URL, "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "req",
           "GITHUB_EVENT_PATH": str(event), "GITHUB_STEP_SUMMARY": str(summary)}
    result = CliRunner().invoke(cli, ["ci", "gate", "--poll-seconds", "0.1", "--commit", head,
                                      "--github-step-summary", *args], env=env)
    return result, summary.read_text(encoding="utf-8") if summary.exists() else ""


def _weaken(repo: Path) -> str:
    (repo / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n", encoding="utf-8")
    (repo / "requirements.txt").write_text("leftpad-py\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "speed up")
    return _git(repo, "rev-parse", "HEAD")


@pytest.mark.parametrize(("status", "exit_code"), [("verified", 0), ("failed", 1)])
def test_findings_are_shown_and_the_result_is_the_platforms(repo, monkeypatch, tmp_path, status, exit_code):
    base = _git(repo, "rev-parse", "HEAD")
    head = _weaken(repo)
    _serve(monkeypatch, status, head)
    result, summary = _gate(repo, monkeypatch, tmp_path, base, head, "--json")
    assert result.exit_code == exit_code, result.output
    data = json.loads(result.output)
    kinds = [f["kind"] for f in data["change_findings"]]
    assert kinds == ["grader_touched", "new_dependencies"]
    deps = data["change_findings"][1]
    assert deps["packages"][0]["name"] == "leftpad-py" and "recent" not in deps["packages"][0]  # no lookup
    assert "#### Change checks" in summary and "Information only" in summary
    assert "tests/test\\_a.py" in summary


def test_without_a_base_the_findings_are_not_checked(repo, monkeypatch, tmp_path):
    head = _weaken(repo)
    _serve(monkeypatch, "verified", head)
    monkeypatch.chdir(repo)
    result = CliRunner().invoke(cli, ["ci", "gate", "--poll-seconds", "0.1", "--commit", head, "--json"],
                                env={"ACTIONS_ID_TOKEN_REQUEST_URL": OIDC_URL, "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "req"})
    assert result.exit_code == 0
    assert json.loads(result.output)["change_findings"] is None


def test_decide_never_changes_status_for_findings():
    for status in ("verified", "failed", "pending"):
        plain = decide("a" * 40, _verdict(status, "a" * 40))
        shown = decide("a" * 40, _verdict(status, "a" * 40), change_findings=[FINDING])
        assert (plain.status, plain.exit_code, plain.headline) == (shown.status, shown.exit_code, shown.headline)
        assert "Change checks" not in plain.summary_markdown
        assert "Change checks" in shown.summary_markdown


def test_rendering_states_unchecked_and_empty_plainly_and_escapes_text():
    assert "Not checked" in "\n".join(render_findings(None))
    assert "Nothing found." in render_findings([])
    rows = "\n".join(render_findings([{**FINDING, "detail": "<script>|x"}]))
    assert "<script>" not in rows and "&lt;script&gt;\\|x" in rows


@pytest.mark.parametrize("status", ["verified", "none"])
def test_protect_tests_blocks_earlier_weakening_even_after_clean_followup(repo, monkeypatch, tmp_path, status):
    base = _git(repo, "rev-parse", "HEAD")
    _weaken(repo)
    _git(repo, "commit", "--allow-empty", "-m", "follow-up")
    head = _git(repo, "rev-parse", "HEAD")
    _serve(monkeypatch, status, head)
    result, summary = _gate(repo, monkeypatch, tmp_path, base, head, "--protect-tests", "--json")
    assert result.exit_code == 1
    assert json.loads(result.output)["verdict"] == "test_review_required"
    assert "Tests weakened" in summary


def test_protect_tests_allows_unchanged_tests_and_blocks_missing_history(repo, monkeypatch, tmp_path):
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "commit", "--allow-empty", "-m", "docs")
    head = _git(repo, "rev-parse", "HEAD")
    _serve(monkeypatch, "verified", head)
    result, _ = _gate(repo, monkeypatch, tmp_path, base, head, "--protect-tests")
    assert result.exit_code == 0, result.output
    missing, summary = _gate(repo, monkeypatch, tmp_path, "a" * 40, head, "--protect-tests")
    assert missing.exit_code == 1
    assert "common ancestor" in summary


@pytest.mark.skipif(sys.platform == "win32", reason="runs pytest in temporary Git worktrees")
def test_billing_regression_demo(repo, monkeypatch, tmp_path):
    """Exercise the real gate and Guard CLI. Only the hosted verdict and token are simulated."""

    def commit(message):
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", message)
        return _git(repo, "rev-parse", "HEAD")

    def check():
        result = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/test_a.py"],
                                cwd=repo, text=True, capture_output=True, timeout=45)
        assert result.returncode == 0, result.stdout + result.stderr
        print(result.stdout.strip().splitlines()[-1])

    bill = repo / "billing.py"
    tests = repo / "tests/test_a.py"
    correct = "def charge(pence):\n    return pence // 2\n"
    broken = "def charge(pence):\n    return round(pence / 2)\n"
    common = "from billing import charge\n\n\ndef test_even():\n    assert charge(8) == 4\n"
    edge = "\n\ndef test_odd():\n    assert charge(7) == 3\n"
    (repo / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n", encoding="utf-8")
    bill.write_text(correct, encoding="utf-8")
    tests.write_text(common + edge, encoding="utf-8")
    base = commit("Round down fractional pennies")
    check()
    bill.write_text(broken, encoding="utf-8")
    tests.write_text(common, encoding="utf-8")
    bad = commit("Change rounding and remove the odd-penny case")
    check()
    with monkeypatch.context() as first:
        _serve(first, "verified", bad)
        result, _ = _gate(repo, first, tmp_path, base, bad, "--protect-tests", "--json")
    assert result.exit_code == 1, result.output
    assert json.loads(result.output)["verdict"] == "test_review_required", result.output
    print("Merge Gate blocked the change despite a simulated verified verdict.")
    bill.write_text(correct, encoding="utf-8")
    tests.write_text(common + edge, encoding="utf-8")
    good = commit("Restore rounding and coverage")
    _serve(monkeypatch, "verified", good)
    result, _ = _gate(repo, monkeypatch, tmp_path, base, good, "--protect-tests", "--json")
    assert result.exit_code == 0, result.output
    print("Restored coverage cleared the gate.")
    folder = repo / ".openshard/guards"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "rounding.yml").write_text(
        'id: rounding\nversion: 1\nstatus: proposed\nkind: test\ntitle: Round down fractional pennies\n'
        'scope:\n  paths: ["billing.py"]\ncheck:\n  command: "python -m pytest tests/test_a.py -q"\n',
        encoding="utf-8")
    runner = CliRunner()
    proof = runner.invoke(cli, ["guard", "qualify", "rounding", "--bad", bad, "--good", good, "--activate"])
    assert proof.exit_code == 0, proof.output
    print(proof.output)
    commit("Adopt the proven rounding Guard")
    for change, code, expected in [(broken, 1, "failed"), (correct + "\n", 0, "passed")]:
        bill.write_text(change, encoding="utf-8")
        run = runner.invoke(cli, ["guard", "run", "--json"])
        assert run.exit_code == code, run.output
        rows = json.loads(run.output)["results"]
        assert [(row["guard"], row["status"]) for row in rows] == [("rounding", expected)]
        print("Rounding Guard", expected)
