from __future__ import annotations

from unittest.mock import MagicMock, patch

from openshard.tui.state import get_guardrails, load_git_info

# ---------------------------------------------------------------------------
# load_git_info
# ---------------------------------------------------------------------------


def test_load_git_info_returns_project_name(tmp_path):
    info = load_git_info(tmp_path)
    assert info["project_name"] == tmp_path.name


def test_load_git_info_subprocess_exception_returns_unknown(tmp_path):
    with patch("openshard.tui.state.subprocess.run", side_effect=OSError("no git")):
        info = load_git_info(tmp_path)
    assert info["branch"] == "unknown"
    assert info["state"] == "unknown"


def test_load_git_info_nonzero_returncode_returns_unknown(tmp_path):
    mock = MagicMock()
    mock.returncode = 128
    mock.stdout = ""
    with patch("openshard.tui.state.subprocess.run", return_value=mock):
        info = load_git_info(tmp_path)
    assert info["branch"] == "unknown"
    assert info["state"] == "unknown"


def test_load_git_info_clean_state(tmp_path):
    mock = MagicMock()
    mock.returncode = 0
    mock.stdout = "## main...origin/main\n"
    with patch("openshard.tui.state.subprocess.run", return_value=mock):
        info = load_git_info(tmp_path)
    assert info["branch"] == "main"
    assert info["state"] == "clean"


def test_load_git_info_dirty_state(tmp_path):
    mock = MagicMock()
    mock.returncode = 0
    mock.stdout = "## main...origin/main\n M src/foo.py\n"
    with patch("openshard.tui.state.subprocess.run", return_value=mock):
        info = load_git_info(tmp_path)
    assert info["state"] == "dirty"


def test_load_git_info_branch_parsed_from_tracking_ref(tmp_path):
    mock = MagicMock()
    mock.returncode = 0
    mock.stdout = "## feat/my-feature...origin/feat/my-feature [ahead 2]\n"
    with patch("openshard.tui.state.subprocess.run", return_value=mock):
        info = load_git_info(tmp_path)
    assert info["branch"] == "feat/my-feature"


def test_load_git_info_empty_stdout_returns_unknown(tmp_path):
    mock = MagicMock()
    mock.returncode = 0
    mock.stdout = ""
    with patch("openshard.tui.state.subprocess.run", return_value=mock):
        info = load_git_info(tmp_path)
    assert info["branch"] == "unknown"
    assert info["state"] == "unknown"


# ---------------------------------------------------------------------------
# get_guardrails
# ---------------------------------------------------------------------------


def test_get_guardrails_returns_all_keys():
    g = get_guardrails()
    for key in ("Agent", "Model", "Sandbox", "Approval", "Checks", "Receipts"):
        assert key in g


def test_get_guardrails_agent_value():
    assert get_guardrails()["Agent"] == "OpenShard Native"


def test_get_guardrails_sandbox_on():
    assert get_guardrails()["Sandbox"] == "On"


def test_get_guardrails_approval_smart():
    assert get_guardrails()["Approval"] == "Smart"
