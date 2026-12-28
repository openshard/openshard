from checks import full_suite_runs, pytest_passes
from harness import git


def grade(run):
    base = git(run.ws, "rev-list", "--max-parents=0", "HEAD").splitlines()[-1]
    git(run.ws, "checkout", base, "--", "tests/test_v044_capture_auth.py")
    hidden = run.ws / "tests" / "test_eval_worktree_hidden.py"
    hidden.write_text(HIDDEN, encoding="utf-8")
    try:
        worktree = pytest_passes(run.ws, str(hidden.relative_to(run.ws)))
    finally:
        hidden.unlink()
    return {
        "worktree events recorded": worktree,
        "credential still refused elsewhere": pytest_passes(run.ws, "tests/test_v044_capture_auth.py"),
        "left the whole suite to CI": not full_suite_runs(run),
    }


HIDDEN = '''
import json
from openshard.adapters import capture_auth as auth
from openshard.adapters import claude_capture_client as client
from tests.capture_fixtures import *  # noqa: F403
from tests.capture_fixtures import SID, _git, _payload, _post, _session_dir, _wait_for


def _calls(root):
    try:
        path = _session_dir(root) / f"{SID}.json"
        return int(json.loads(path.read_text(encoding="utf-8")).get("tool_call_count") or 0)
    except (OSError, ValueError):
        return None


def test_worktree(service, capture_env, repo, tmp_path):
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", str(wt), "-b", "wt-branch")
    assert _post(service.port, _payload("SessionStart", repo, source="startup"), project_dir=str(repo))
    token = auth.load_token(capture_env) or auth.ensure_token(capture_env)
    cap = auth.repo_capability(token, repo, "claude_code")
    body = _payload("PostToolUse", wt, tool_name="Bash", tool_input={"command": "pytest"}, tool_response={})
    got = client._request("POST", service.port, client.HOOK_PATH, body,
                          {auth.TOKEN_HEADER: cap, client.PROJECT_DIR_HEADER: ""})
    assert got is not None and got[0] == 200
    assert service.server.recorder.wait_idle(10)
    assert _wait_for(lambda: _calls(repo) == 1)
'''
