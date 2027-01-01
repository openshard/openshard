"""A failed verifier must still reach Receipt creation under Actions' bash -e."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


def workflow_bash() -> str | None:
    """Use Git Bash on Windows, never the WSL launcher found first on PATH."""
    if os.name == "nt":
        git = shutil.which("git")
        if git:
            parent = Path(git).parent
            for path in (parent / "bash.exe", parent.parent / "bin" / "bash.exe", parent.parent.parent / "bin" / "bash.exe"):
                if path.is_file():
                    return str(path)
        return None
    return shutil.which("bash")


BASH = workflow_bash()
SHELL_REQUIRED = os.environ.get("GITHUB_ACTIONS") == "true"


@pytest.mark.skipif(not SHELL_REQUIRED and (BASH is None or not shutil.which("jq")), reason="requires workflow Bash and jq")
def test_failed_check_is_recorded_and_next_check_runs():
    workflow = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/openshard-cloud-receipts.yml").read_text())
    script = next(s["run"] for s in workflow["jobs"]["capture"]["steps"] if s.get("name") == "Verify and create hosted Receipts")
    match = re.search(r"  run_check\(\) \{.*?\n  \}", script, re.S)
    assert match is not None
    command = "set -euo pipefail\nchecks='[]'\nfailed=0\n" + match.group(0) + '''
run_check "failed test" "test" false
run_check "passed test" "test" true
[[ "$failed" == 1 ]]
echo "$checks"
'''
    assert BASH is not None, "CI requires Git Bash; workflow shell checks must execute"
    result = subprocess.run([str(BASH), "-c", command], text=True, capture_output=True, check=True)
    checks = json.loads(result.stdout.splitlines()[-1])
    assert [(c["status"], c["exit_code"]) for c in checks] == [("failed", 1), ("passed", 0)]


@pytest.mark.skipif(not SHELL_REQUIRED and (BASH is None or not shutil.which("jq")), reason="requires workflow Bash and jq")
@pytest.mark.parametrize("case", ["created", "duplicate", "attached", "attached_duplicate", "attached_wrong_sha", "attached_empty", "no_bound", "no_bound_wrong_sha", "branch_no_bound", "branch_session", "session_not_corroborated", "session_wrong_sha", "existing", "wrong_id", "wrong_error", "unauthorized", "server_error", "malformed", "bad_success", "transport"])
def test_delivery_retains_existing_receipt_and_rejects_other_errors(case):
    import hashlib
    import shlex

    sha = "a" * 40
    expected = "rcpt_" + hashlib.sha256(f"github-cloud:\0{42}\0{sha}".encode()).hexdigest()[:32]
    conflict = {"error": {"code": "receipt_conflict", "message": f'A different receipt with receipt_id "{expected}" already exists in this organisation.'}}
    body = {"receipt_id": expected}
    http = "201"
    curl_exit = 0
    if case == "duplicate":
        http = "200"
    elif case in ("attached", "attached_duplicate", "attached_wrong_sha", "attached_empty"):
        http = "200" if case == "attached_duplicate" else "201"
        body = {
            "outcome": "verification_attached",
            "head_sha": sha if case != "attached_wrong_sha" else "b" * 40,
            "receipt_id": None,
            "attached": [] if case == "attached_empty" else [
                {"receipt_id": "rcpt_existing", "outcome": "recorded", "state_applied": True}
            ],
        }
    elif case in ("no_bound", "no_bound_wrong_sha", "branch_no_bound"):
        http = "200"
        body = {"outcome": "no_bound_receipt", "head_sha": sha if case != "no_bound_wrong_sha" else "b" * 40,
                "receipt_id": None, "attached": []}
    elif case in ("session_not_corroborated", "session_wrong_sha", "branch_session"):
        http = "200"
        body = {
            "outcome": "session_not_corroborated",
            "head_sha": sha if case != "session_wrong_sha" else "b" * 40,
            "receipt_id": None,
        }
    elif case in ("existing", "wrong_id", "wrong_error"):
        http, body = "409", conflict
        if case == "wrong_id":
            body["error"]["message"] = "A different Receipt already exists."
        if case == "wrong_error":
            body["error"]["code"] = "verification_evidence_conflict"
    elif case == "unauthorized":
        http = "401"
    elif case == "server_error":
        http = "500"
    elif case == "bad_success":
        body["receipt_id"] = "rcpt_wrong"
    elif case == "transport":
        curl_exit = 7
    serialized = "not JSON" if case == "malformed" else json.dumps(body)
    workflow = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/openshard-cloud-receipts.yml").read_text())
    script = next(s["run"] for s in workflow["jobs"]["capture"]["steps"] if s.get("name") == "Verify and create hosted Receipts")
    function = re.search(r"^deliver_receipt\(\) \{.*?^\}", script, re.S | re.M)
    assert function is not None
    command = "set -euo pipefail\n" + function.group(0) + f'''
attach_only={str(case.startswith("no_bound")).lower()}
record_branch={str(case.startswith("branch_")).lower()}
GITHUB_REPOSITORY_ID=42
sha={sha}
OPENSHARD_API_BASE=https://example.invalid
payload='{{}}'
oidc_token=not-a-real-token
verification_status=failed
overall_failed=1
curl() {{
  while [[ "$1" != -o ]]; do shift; done
  printf '%s' {shlex.quote(serialized)} > "$2"
  printf '%s' {http}
  return {curl_exit}
}}
result=0
deliver_receipt || result=$?
printf '%s %s %s %s' "$result" "$overall_failed" "$verification_status" "$delivery_outcome"
'''
    assert BASH is not None, "CI requires Git Bash; workflow shell checks must execute"
    result = subprocess.run([str(BASH), "-c", command], text=True, capture_output=True, check=True)
    expected_exit = 0 if case in ("created", "duplicate", "attached", "attached_duplicate", "no_bound", "existing") else 1
    if case == "session_not_corroborated":
        expected_exit = 3
    outcome = {"existing": "existing_only", "no_bound": "no_bound_receipt"}.get(case, "acknowledged")
    assert result.stdout.splitlines()[-1] == f"{expected_exit} 1 failed {outcome}"


@pytest.mark.skipif(not SHELL_REQUIRED and BASH is None, reason="requires workflow Bash")
@pytest.mark.parametrize("exists,fail_action", [(False, ""), (True, ""), (False, "create"), (True, "upload"), (True, "edit")])
def test_release_finishes_existing_page_and_propagates_command_errors(exists, fail_action, tmp_path):
    workflow = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/release.yml").read_text())
    script = next(s["run"] for s in workflow["jobs"]["github-release"]["steps"] if s.get("name") == "Create release and attach artifacts")
    import shlex

    command = f'''set -euo pipefail
TAG=v0.4.10
calls={shlex.quote(tmp_path.joinpath('calls').as_posix())}
gh() {{
  printf '%s\\n' "$2" >> "$calls"
  if [[ "$2" == view ]]; then return {0 if exists else 1}; fi
  if [[ "$2" == {shlex.quote(fail_action)} ]]; then return 5; fi
}}
''' + script
    assert BASH is not None, "CI requires workflow Bash"
    result = subprocess.run([str(BASH), "-c", command], text=True, capture_output=True)
    assert result.returncode == (5 if fail_action else 0), result.stderr
    expected = ["view", "upload", "edit"] if exists else ["view", "create"]
    if fail_action == "upload":
        expected = expected[:2]
    assert tmp_path.joinpath("calls").read_text().splitlines() == expected


SESSION_TRAILER = "Fix it\n\nClaude-Session: https://claude.ai/code/session_01HSAXkLPtdu65CqEWgJgAUF\n"


@pytest.mark.skipif(not SHELL_REQUIRED and BASH is None, reason="requires workflow Bash")
@pytest.mark.parametrize("event,requested,agent,head,message,expected", [
    # An untagged commit that is not the head of the push is skipped.
    ("push", "true", "", "b" * 40, "", "skipped false claude-opus-5-5 0 1 false -"),
    # The untagged branch head requests CI evidence, with usage cleared.
    ("push", "false", "", "a" * 40, "", "delivered true none 0 0 false -"),
    ("workflow_dispatch", "false", "", "a" * 40, "", "skipped false claude-opus-5-5 1 1 false -"),
    ("workflow_dispatch", "true", "", "a" * 40, "", "delivered true none 0 0 false -"),
    ("workflow_dispatch", "true", "Claude Code", "a" * 40, "", "delivered false claude-opus-5-5 0 0 false -"),
    ("push", "false", "unidentified agent", "a" * 40, "", "delivered true none 0 0 false -"),
    # A Claude-Session trailer is sent as a claim for the API to corroborate, with usage
    # cleared, on any pushed commit; it replaces attach-only for that commit.
    ("push", "false", "", "b" * 40, SESSION_TRAILER, "delivered false none 0 0 false session_01HSAXkLPtdu65CqEWgJgAUF"),
    ("push", "false", "", "a" * 40, SESSION_TRAILER, "delivered false none 0 0 false session_01HSAXkLPtdu65CqEWgJgAUF"),
    # An explicit Openshard-Agent wins; the trailer is not consulted.
    ("push", "false", "Claude Code", "a" * 40, SESSION_TRAILER, "delivered false claude-opus-5-5 0 0 false -"),
    # Only the exact claude.ai session URL trailer counts.
    ("push", "false", "", "b" * 40, "Claude-Session: https://example.com/code/session_01HSAXkLPtdu65CqEWgJgAUF\n",
     "skipped false claude-opus-5-5 0 1 false -"),
    ("push", "false", "", "b" * 40, "Mentions Claude-Session: https://claude.ai/code/session_01HSAXkLPtdu65CqEWgJgAUF\n",
     "skipped false claude-opus-5-5 0 1 false -"),
])
def test_capture_mode_and_usage_for_push_and_dispatch(event, requested, agent, head, message, expected, tmp_path):
    import shlex

    workflow = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/openshard-cloud-receipts.yml").read_text())
    script = next(s["run"] for s in workflow["jobs"]["capture"]["steps"] if s.get("name") == "Verify and create hosted Receipts")
    block = re.search(r"^  unattributed=false.*?^    continue\n  fi$", script, re.S | re.M)
    assert block is not None
    assert 'agent: (if $agent == "" then null else $agent end),' in script
    assert "} + (if $attach_only then {attach_only: true} else {} end)" in script
    assert '(if $claude_session == "" then {} else {claude_session_id: $claude_session} end)' in script
    command = f'''set -euo pipefail
GITHUB_EVENT_NAME={event}
GITHUB_SHA={head}
GITHUB_REF=refs/heads/topic
OPENSHARD_CAPTURE_UNATTRIBUTED={requested}
GITHUB_STEP_SUMMARY=/dev/null
sha={"a" * 40}
agent={shlex.quote(agent)}
message={shlex.quote(message)}
model=claude-opus-5-5 provider=Anthropic surface=x cost=1 tokens_in=1 tokens_out=1 tokens_cache_read=1 tokens_cache_creation=1
overall_failed=0 skipped=0 outcome=skipped
for _ in 1; do
{block.group(0)}
  outcome=delivered
done
printf '%s %s %s %s %s %s %s' "$outcome" "$unattributed" "${{model:-none}}" "$overall_failed" "$skipped" "$attach_only" "${{claude_session:--}}"
'''
    assert BASH is not None, "CI requires Git Bash; workflow shell checks must execute"
    result = _run_script(command, tmp_path)
    assert result.stdout.splitlines()[-1] == expected


@pytest.mark.skipif(not SHELL_REQUIRED and (BASH is None or not shutil.which("jq")), reason="requires workflow Bash and jq")
@pytest.mark.parametrize("results,budget,expected", [
    ("3 0", 3, "0 2 2"),  # the session's Receipt arrived during the wait
    ("3 3 3 3 3", 3, "3 0 4"),  # still not corroborated: bounded, then reported
    ("3", 0, "3 0 1"),  # the run's wait budget was already spent on an earlier commit
    ("1", 3, "1 3 1"),  # other failures are never retried here
])
def test_uncorroborated_session_waits_a_bounded_time_once_per_run(results, budget, expected, tmp_path):
    workflow = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/openshard-cloud-receipts.yml").read_text())
    script = next(s["run"] for s in workflow["jobs"]["capture"]["steps"] if s.get("name") == "Verify and create hosted Receipts")
    loop = re.search(r"^  delivery_rc=0\n  while true; do\n.*?^  done$", script, re.S | re.M)
    assert loop is not None
    command = f'''set -euo pipefail
session_wait_attempts={budget}
OPENSHARD_SESSION_WAIT_SECONDS=0
ACTIONS_ID_TOKEN_REQUEST_TOKEN=t ACTIONS_ID_TOKEN_REQUEST_URL=https://example.invalid/?x=1 OPENSHARD_OIDC_AUDIENCE=a
results=({results})
calls=0
curl() {{ printf '{{"value":"oidc"}}'; }}
deliver_receipt() {{ local rc=${{results[$calls]}}; calls=$((calls + 1)); return "$rc"; }}
{loop.group(0)}
printf '%s %s %s' "$delivery_rc" "$session_wait_attempts" "$calls"
'''
    assert BASH is not None, "CI requires Git Bash; workflow shell checks must execute"
    result = subprocess.run([str(BASH), "-c", command], text=True, capture_output=True, check=True)
    assert result.stdout.splitlines()[-1] == expected

@pytest.mark.skipif(not SHELL_REQUIRED and (BASH is None or not shutil.which("jq")), reason="requires Bash and jq")
@pytest.mark.parametrize("branch,merged,matching,agent,expected", [
    ("main", True, True, "", "true cleared"),
    ("topic", True, True, "", "false reported"),
    ("main", False, True, "", "false reported"),
    ("main", True, False, "", "false reported"),
    ("main", True, True, "Codex", "false reported"),
])
def test_merge_fallback_requires_matching_main_pr(branch, merged, matching, agent, expected):
    workflow = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/openshard-cloud-receipts.yml").read_text())
    script = next(s["run"] for s in workflow["jobs"]["capture"]["steps"] if s.get("name") == "Verify and create hosted Receipts")
    block = re.search(r"^  record_merge=false.*?^  fi$", script, re.S | re.M)
    assert block is not None
    prs = [{"merged_at": "now" if merged else None, "merge_commit_sha": "a" if matching else "b", "base": {"ref": "main"}}]
    command = f'''set -euo pipefail
GITHUB_EVENT_NAME=push GITHUB_SHA=a GITHUB_REF=refs/heads/{branch}
sha=a agent="{agent}" claude_session="" agent_account="" model=reported prs='{json.dumps(prs)}'
{block.group(0)}
echo "$record_merge ${{model:-cleared}}"
'''
    assert BASH is not None
    result = subprocess.run([str(BASH), "-c", command], text=True, capture_output=True, check=True)
    assert result.stdout.splitlines()[-1] == expected


def _run_script(command, folder):
    """Run from a file, as Actions does: Git Bash on Windows can alter a long or backslashed `-c` text."""
    (folder / "step.sh").write_bytes(command.encode())
    result = subprocess.run([str(BASH), "step.sh"], text=True, capture_output=True, cwd=folder)
    assert result.returncode == 0, result.stderr
    return result


def _commit(*trailers, parents=1):
    return {"parents": [{}] * parents, "commit": {"message": "Work\n\n" + "\n".join(trailers)}}


CODEX = ("Openshard-Agent: Codex", "Openshard-Surface: ChatGPT Work", "Openshard-Provider: OpenAI")
SESSION = "Claude-Session: https://claude.ai/code/session_01CnYApCKK1mrzqH"


@pytest.mark.skipif(not SHELL_REQUIRED and (BASH is None or not shutil.which("jq")), reason="requires Bash and jq")
@pytest.mark.parametrize("ref,commits,expected", [
    ("main", [_commit(*CODEX), _commit(*CODEX)], "Codex||OpenAI|ChatGPT Work||false|false"),
    ("main", [_commit(*CODEX, "Openshard-Model: gpt-6.3-astra")], "Codex|gpt-6.3-astra|OpenAI|ChatGPT Work||false|false"),
    ("main", [_commit(*CODEX, "Openshard-Model: a"), _commit(*CODEX, "Openshard-Model: b")],
     "Codex||OpenAI|ChatGPT Work||false|false"),
    ("main", [_commit(*CODEX), _commit(parents=2)], "Codex||OpenAI|ChatGPT Work||false|false"),
    ("main", [_commit(*CODEX), _commit("Openshard-Agent: Claude Code")], "|||||false|true"),  # two agents
    ("main", [_commit("Openshard-Agent: unidentified agent")], "|||||false|true"),
    ("main", [_commit(*CODEX), _commit()], "|||||false|true"),  # one commit names nobody
    ("main", [_commit(*CODEX)] * 100, "|||||false|true"),  # the list may be cut off
    ("main", [], "|||||false|true"),  # GitHub did not answer
    ("main", [_commit(SESSION)] * 2, "||||session_01CnYApCKK1mrzqH|true|false"),
    ("main", [_commit(SESSION), _commit(SESSION + "9")], "|||||false|true"),  # two sessions
    ("topic", [_commit(*CODEX)], "|||||false|false"),
])
def test_merge_names_the_agent_only_when_every_commit_of_the_pr_does(ref, commits, expected, tmp_path):
    path = Path(__file__).parents[1] / ".github/workflows/openshard-cloud-receipts.yml"
    script = yaml.safe_load(path.read_text())["jobs"]["capture"]["steps"][-1]["run"]
    block = script[script.index("  merge_fallback=false"):script.index("  record_branch=false")]
    number = re.search(r"^  pr_number=.*$", script, re.M)  # the workflow's own line: without it nothing is looked up
    assert number is not None
    prs = [{"number": 7, "merged_at": "now", "merge_commit_sha": "a", "base": {"ref": "main"}}]
    (tmp_path / "commits.json").write_text(json.dumps(commits))
    command = f'''set -euo pipefail
GITHUB_EVENT_NAME=push GITHUB_SHA=a GITHUB_REF=refs/heads/{ref} GITHUB_REPOSITORY=o/r GH_TOKEN=t
sha=a agent= claude_session= agent_account= model= provider= surface= prs='{json.dumps(prs)}'
curl() {{ cat commits.json; }}
{number.group(0)}
{block}
echo "$agent|$model|$provider|$surface|$claude_session|$merge_fallback|$record_merge"
'''
    assert BASH is not None
    result = _run_script(command, tmp_path)
    assert result.stdout.splitlines()[-1] == expected


ASTRA = ("Openshard-Agent: ChatGPT", "Openshard-Model: gpt-6.3-astra", "Openshard-Effort: Medium")
SQUASH = {"sha": "c", "parents": [{}], "commit": {"message": "Tidy the card (#9)"}}


@pytest.mark.skipif(not SHELL_REQUIRED and (BASH is None or not shutil.which("jq")), reason="requires Bash and jq")
@pytest.mark.parametrize("commits,squash_sha,expected", [
    ([_commit(SESSION), _commit(SESSION), _commit(*ASTRA), _commit()], "c",
     [("ChatGPT", "gpt-6.3-astra", "medium", 1), ("Claude Code", None, None, 2), (None, None, None, 1)]),
    ([_commit("Openshard-Agent: Codex", "Openshard-Effort: enormous"), _commit()], "c",
     [("Codex", None, None, 1), (None, None, None, 1)]),
    ([_commit(), _commit()], "c", None),
    # The neutral mark never becomes an agent, even beside a Claude session.
    ([_commit("Openshard-Agent: unidentified agent", SESSION), _commit(*ASTRA)], "c",
     [("ChatGPT", "gpt-6.3-astra", "medium", 1), (None, None, None, 1)]),
    # A pull request squashed into this one: its own commits, only when GitHub confirms that merge.
    ([_commit(SESSION), SQUASH], "c", [("ChatGPT", "gpt-6.3-astra", "medium", 2), ("Claude Code", None, None, 1)]),
    ([_commit(SESSION), SQUASH], "other", [("Claude Code", None, None, 1), (None, None, None, 1)]),
])
def test_a_merge_lists_every_agent_its_commits_name(commits, squash_sha, expected, tmp_path):
    path = Path(__file__).parents[1] / ".github/workflows/openshard-cloud-receipts.yml"
    script = yaml.safe_load(path.read_text())["jobs"]["capture"]["steps"][-1]["run"]
    block = script[script.index("  merge_fallback=false"):script.index("  record_branch=false")]
    flags = re.search(r'^  if \[\[ "\$record_merge".*?^  fi$', script, re.S | re.M)
    number = re.search(r"^  pr_number=.*$", script, re.M)
    assert flags is not None and number is not None and BASH is not None
    prs = [{"number": 7, "merged_at": "now", "merge_commit_sha": "a", "base": {"ref": "main"}}]
    (tmp_path / "commits.json").write_text(json.dumps(commits))
    (tmp_path / "inner.json").write_text(json.dumps([_commit(*ASTRA)] * 2))
    (tmp_path / "pull.json").write_text(json.dumps({"merged_at": "now", "merge_commit_sha": squash_sha}))
    command = f'''set -euo pipefail
GITHUB_EVENT_NAME=push GITHUB_SHA=a GITHUB_REF=refs/heads/main GITHUB_REPOSITORY=o/r GH_TOKEN=t
sha=a agent= claude_session= model= provider= surface= record_branch=false payload='{{}}' prs='{json.dumps(prs)}'
curl() {{ case "${{!#}}" in */pulls/7/commits*) cat commits.json;; */pulls/9/commits*) cat inner.json;; */pulls/9) cat pull.json;; *) return 22;; esac; }}
{number.group(0)}
{block}
{flags.group(0)}
echo "$payload"
'''
    result = _run_script(command, tmp_path)
    rows = json.loads(result.stdout.splitlines()[-1]).get("named_agents")
    assert (rows and sorted(((r["agent"], r["model"], r["effort"], r["commits"]) for r in rows), key=str)) == (
        expected and sorted(expected, key=str))


@pytest.mark.skipif(not SHELL_REQUIRED and (BASH is None or not shutil.which("jq")), reason="requires Bash and jq")
@pytest.mark.parametrize("claim_rc,claim", [(0, {"claimed_claude_session_id": "session_x"}), (1, {})])
def test_a_merge_whose_session_was_never_captured_keeps_its_ci_evidence(claim_rc, claim):
    """The session its commits name goes along as a claim, unless the API refuses the field."""
    path = Path(__file__).parents[1] / ".github/workflows/openshard-cloud-receipts.yml"
    script = yaml.safe_load(path.read_text())["jobs"]["capture"]["steps"][-1]["run"]
    loop = re.search(r"^  delivery_rc=0\n  while true; do\n.*?^  done$", script, re.S | re.M)
    assert loop is not None and BASH is not None
    command = f'''set -euo pipefail
session_wait_attempts=3 merge_fallback=true unattributed=false claude_session=session_x sha=a
payload='{{"claude_session_id":"session_x","verification":{{"status":"passed"}}}}'
ACTIONS_ID_TOKEN_REQUEST_TOKEN=t ACTIONS_ID_TOKEN_REQUEST_URL=https://example.invalid/?x=1 OPENSHARD_OIDC_AUDIENCE=a
curl() {{ printf '{{"value":"oidc"}}'; }}
deliver_receipt() {{ if jq -e 'has("claude_session_id")' <<<"$payload" >/dev/null; then return 3; fi
  if jq -e 'has("claimed_claude_session_id")' <<<"$payload" >/dev/null; then return {claim_rc}; fi; }}
{loop.group(0)}
echo "$delivery_rc $session_wait_attempts $unattributed $payload"
'''
    result = subprocess.run([str(BASH), "-c", command], text=True, capture_output=True, check=True)
    head, payload = result.stdout.splitlines()[-1].rsplit(" ", 1)
    assert head == "0 3 true"
    assert json.loads(payload) == {"verification": {"status": "passed"}, "record_merge": True, **claim}


@pytest.mark.skipif(not SHELL_REQUIRED and (BASH is None or not shutil.which("jq")), reason="requires Bash and jq")
@pytest.mark.parametrize("ref,expected", [
    ("refs/heads/guards/run-checks", {"record_branch": True}),
    ("refs/heads/main", {"attach_only": True}),
    ("refs/tags/v1", {"attach_only": True}),
])
def test_untagged_push_payload_before_pr_creation(ref, expected, tmp_path):
    path = Path(__file__).parents[1] / ".github/workflows/openshard-cloud-receipts.yml"
    job = yaml.safe_load(path.read_text())["jobs"]["capture"]
    assert job["if"] == "${{ !cancelled() && github.event.deleted != true }}"
    script = job["steps"][-1]["run"]
    choose = script[script.index("  unattributed=false"):script.index('  cost_provenance=""')]
    build = script[script.index("  payload=$(jq -cn"):script.index("  # A cloud session's Receipt")]
    command = f'''set -euo pipefail
GITHUB_EVENT_NAME=push GITHUB_SHA={"a"*40} GITHUB_REF={ref} GITHUB_REF_NAME={ref.split("/", 2)[2]}
sha=$GITHUB_SHA prs='[]' message= agent= model=x provider=x surface=x effort= tokens_in=4 tokens_out=2
tokens_cache_read=3 tokens_cache_creation=4 cost=1 cost_is_estimate=false cost_provenance=unknown
parent= created_at= task_title=test owner= pr_url= verify_started= verify_completed= verification_status=failed
duration=1 checks='[]' files='[]' files_truncated=false added=0 removed=0
{choose}
{build}
echo "$payload"
'''
    result = _run_script(command, tmp_path)
    payload = json.loads(result.stdout.splitlines()[-1])
    assert {k: payload[k] for k in ("record_branch", "record_merge", "attach_only") if k in payload} == expected
    assert payload["verification"]["status"] == "failed"
    assert all(payload[k] is None for k in ("agent", "model", "provider", "surface", "cost_usd",
                                             "tokens_input", "tokens_output", "tokens_cache_read", "tokens_cache_creation"))
