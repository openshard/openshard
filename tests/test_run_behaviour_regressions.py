"""Runs that lost work, crashed, used a model the policy refuses or reported checks and costs wrongly."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.cli.run_output import render_post_run
from openshard.execution.generator import ChangedFile
from openshard.history.run_cost import add_usage, aggregate_retry_usage
from openshard.native.executor import _collect_import_names
from openshard.native.sandbox import create_run_sandbox
from openshard.native.sandbox_apply import list_sandbox_changed_files
from openshard.native.tools import _exec_edit_file
from openshard.osn.steering import KIND_NOTE, KIND_STOP, SteeringReader, steering_path
from openshard.providers.base import ModelInfo, ProviderError, UsageStats
from openshard.providers.manager import InventoryEntry, ProviderManager
from openshard.routing.model_policy import ModelPolicyConfig, policy_refusal
from openshard.routing.model_resolver import resolve_routing_model_for_context
from openshard.routing.provider_availability import ProviderAvailability, build_routable_pool
from openshard.run._pipeline_helpers import _log_run
from openshard.run.pipeline import ESCALATION_CHAIN
from tests.test_iterative_retry_loop import _PYTHON_REPO_WITH_TEST_CMD, _make_manager_mock
from tests.test_native_candidate_agents import _invoke_native_write_candidates, _make_native_mock
from tests.test_osn_apply import _git, _last_entry, _only_checkpoint, _repo, _run
from tests.test_verify_escalation import _gen, _run_verify

FAILS = (1, "FAILED tests/test_calc.py::test_subtract - assert 1 == 2")


class TestOsnApply:
    def test_refusing_every_file_keeps_the_verified_result(self, tmp_path, monkeypatch):
        repo = _repo(tmp_path)
        _run(monkeypatch, repo)
        cp = _only_checkpoint(repo)
        with patch("openshard.cli.osn_cmd._promote", return_value=([], ["out.txt"])):
            result = CliRunner().invoke(cli, ["osn", "apply", cp.run_id])
        assert "Nothing was applied" in result.output
        assert _only_checkpoint(repo).applied is None
        again = CliRunner().invoke(cli, ["osn", "apply", cp.run_id])
        assert again.exit_code == 0 and (repo / "out.txt").read_text() == "ok"

    def test_commit_leaves_the_persons_own_staged_file_staged(self, tmp_path, monkeypatch):
        repo = _repo(tmp_path)
        _run(monkeypatch, repo)
        (repo / "mine.txt").write_text("not for this commit")
        _git(repo, "add", "mine.txt")
        result = CliRunner().invoke(cli, ["osn", "apply", _only_checkpoint(repo).run_id, "--commit"])
        assert result.exit_code == 0, result.output
        assert _git(repo, "show", "--name-only", "--format=", "HEAD") == "out.txt"
        assert _git(repo, "diff", "--cached", "--name-only") == "mine.txt"
        assert _last_entry(repo)


def test_a_resumed_run_ignores_the_old_stop_and_obeys_a_new_one(tmp_path):
    path = steering_path(tmp_path, "run1")
    path.parent.mkdir(parents=True)
    line = json.dumps({"kind": KIND_NOTE, "text": "use tabs"}) + "\n" + json.dumps({"kind": KIND_STOP}) + "\n"
    path.write_text(line, encoding="utf-8")
    assert SteeringReader(tmp_path, "run1").poll(1, 1)[1] is True
    resumed = SteeringReader(tmp_path, "run1", resumed=True)
    assert resumed.poll(1, 1) == (["use tabs"], False)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"kind": KIND_STOP}) + "\n")
    assert resumed.poll(1, 2)[1] is True


def test_a_relative_import_does_not_crash_the_context_reader():
    assert _collect_import_names(["from . import x", "from .y import z", "import os"]) == ["os"]


def test_editing_a_file_that_is_not_utf8_keeps_its_other_bytes(tmp_path):
    target = tmp_path / "old.txt"
    target.write_bytes("café = 1\nb = 2\n".encode("latin-1"))
    assert _exec_edit_file(tmp_path, "old.txt", "b = 2", "b = 3", approved=True).ok
    assert target.read_bytes() == "café = 1\nb = 3\n".encode("latin-1")


def test_a_run_from_a_subfolder_works_in_that_subfolder_of_the_sandbox(tmp_path):
    repo = _repo(tmp_path)
    (repo / "pkg").mkdir()
    (repo / "pkg" / "a.py").write_text("a = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "pkg")
    workspace, meta = create_run_sandbox(repo / "pkg", "run1")
    try:
        assert meta.sandbox_type == "worktree" and (workspace / "a.py").is_file()
        (workspace / "a.py").write_text("a = 2\n")
        assert list_sandbox_changed_files(repo / "pkg", workspace) == ["a.py"]
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(workspace.parent)], cwd=repo, capture_output=True)


class TestProviders:
    def test_a_provider_whose_package_is_missing_is_skipped(self, monkeypatch, capsys):
        monkeypatch.setenv("OPENAI_API_KEY", "k")
        with patch("openshard.providers.manager._make_provider", side_effect=ProviderError("pip install openai")):
            assert ProviderManager().providers == {}
        assert "skipped" in capsys.readouterr().err

    def test_openai_is_sent_the_limit_name_every_model_accepts(self):
        with patch("openshard.providers.openai._sdk") as sdk:
            from openshard.providers.openai import OpenAIProvider

            client = sdk.OpenAI.return_value
            client.chat.completions.create.side_effect = RuntimeError("stop here")
            sdk.AuthenticationError = sdk.RateLimitError = sdk.APIError = KeyError
            with pytest.raises(RuntimeError):
                OpenAIProvider("k").execute("openai/gpt-5.4", "hi", max_tokens=5)
        sent = client.chat.completions.create.call_args.kwargs
        assert sent["max_completion_tokens"] == 5 and "max_tokens" not in sent


class TestModelPolicy:
    BLOCKED = "anthropic/claude-sonnet-4.6"

    @pytest.mark.parametrize(("model", "provider"), [
        ("anthropic/claude-sonnet-4.6", "openrouter"), ("claude-sonnet-4-6", "anthropic"),
        ("claude-sonnet-4-6-20260101", "anthropic"),
    ])
    def test_a_blocked_model_is_refused_under_every_name(self, model, provider):
        policy = ModelPolicyConfig(blocked_models=frozenset({self.BLOCKED}))
        assert policy_refusal(policy, model, provider=provider) is not None
        assert policy_refusal(ModelPolicyConfig(), model, provider=provider) is None

    def test_a_blocked_provider_is_refused_by_its_own_model_names(self):
        policy = ModelPolicyConfig(blocked_providers=frozenset({"openai"}))
        assert policy_refusal(policy, "gpt-5.4", provider="openai") is not None
        assert policy_refusal(policy, "claude-opus-4-7", provider="anthropic") is None

    def test_a_cost_cap_refuses_a_model_of_unknown_cost(self):
        assert policy_refusal(ModelPolicyConfig(max_cost_class="low"), "x/never-heard-of-it", provider="openrouter")

    def test_a_blocked_specialist_is_not_used_for_visual_work(self):
        available = ProviderAvailability(("openrouter",), openrouter=True, anthropic=False, openai=False)
        free = resolve_routing_model_for_context("visual", build_routable_pool(available)).model
        policy = ModelPolicyConfig(blocked_models=frozenset({free}))
        picked = resolve_routing_model_for_context("visual", build_routable_pool(available, policy=policy)).model
        assert free and picked != free

    def test_a_policy_with_a_typo_stops_the_run(self):
        with patch("openshard.run.model_guard.model_policy_from_config", side_effect=ValueError("max_cost_class: 'chepa'")):
            result, native, _ = _run_verify([(0, "")])
        assert result.exit_code != 0 and "chepa" in result.output
        native.generate.assert_not_called()

    def test_escalation_skips_models_the_policy_blocks(self):
        policy = ModelPolicyConfig(blocked_models=frozenset(ESCALATION_CHAIN))
        with patch("openshard.run.model_guard.model_policy_from_config", return_value=policy):
            result, native, _ = _run_verify([(1, ""), FAILS, (0, "")], generate_results=[_gen(0.001), _gen(0.002)])
        assert native.generate.call_count == 1 and "does not allow it" in result.output


class TestCost:
    def test_losing_candidates_are_paid_for_too(self):
        native = _make_native_mock([_gen(0.25), _gen(0.5)])
        with patch("openshard.run.pipeline.render_post_run") as rendered:
            _invoke_native_write_candidates(native)
        assert rendered.call_args.kwargs["usage"].estimated_cost == pytest.approx(0.75)

    def test_a_sum_with_an_unknown_part_is_unknown(self):
        one = UsageStats(prompt_tokens=1, completion_tokens=1, total_tokens=2, estimated_cost=0.1)
        assert add_usage(one, [None]).estimated_cost is None
        assert add_usage(one, [one]).estimated_cost == pytest.approx(0.2)


def test_files_that_were_only_proposed_are_not_recorded_as_changed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    changed = SimpleNamespace(path="a.py", change_type="create", summary="new")
    generator = MagicMock(model="m", fixer_model="f")
    _log_run(0.0, "t", generator, False, [changed], verification_attempted=False, verification_passed=None,
             workspace=None, files_written=False)
    entry = json.loads((tmp_path / ".openshard" / "runs.jsonl").read_text().splitlines()[-1])
    assert entry["files_detail"] == [] and entry["files_proposed"] == 1
    assert not entry.get("files_created") and not entry.get("files_updated")



class TestDirectRun:
    """``openshard run --workflow direct`` with the model, the model list and the checks faked."""

    def _run(self, tmp_path: Path, monkeypatch, *args: str, models: tuple[str, ...] = (), config: dict | None = None,
             verify=(0, "")):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "existing.py").write_text("x = 1\n", encoding="utf-8")
        seen: list[set[str]] = []

        def checks(_plan, workspace, *_a, **kwargs):
            seen.append({p.name for p in Path(workspace).iterdir()})
            return verify if kwargs.get("capture") else verify[0]

        generator = MagicMock(model="mock-model", fixer_model="mock-fixer")
        generator.generate.return_value = MagicMock(
            usage=None, files=[ChangedFile("new.py", "create", "y = 1\n", "")], summary="done", notes=[])
        manager = _make_manager_mock()
        manager.get_inventory.return_value.models = [
            InventoryEntry("openrouter", ModelInfo(m, m, {"prompt": "0.0000001", "completion": "0.0000001"},
                                                   context_window=200_000, supports_tools=True)) for m in models]
        with (patch("openshard.run.pipeline.ExecutionGenerator", return_value=generator),
              patch("openshard.run.pipeline.ProviderManager", return_value=manager),
              patch("openshard.cli.main.load_config", return_value={"approval_mode": "smart", **(config or {})}),
              patch("openshard.run.pipeline.analyze_repo", return_value=_PYTHON_REPO_WITH_TEST_CMD),
              patch("openshard.run.pipeline._run_verification_plan", side_effect=checks)):
            result = CliRunner().invoke(cli, ["run", "--workflow", "direct", *args, "fix the bug"])
        return result, generator, seen

    def test_the_checks_run_on_the_repository_with_the_change_in_it(self, tmp_path, monkeypatch):
        result, _, seen = self._run(tmp_path, monkeypatch, "--write", "--verify")
        assert seen and all({"existing.py", "new.py"} <= names for names in seen), result.output

    def test_scoring_never_picks_a_model_the_policy_blocks(self, tmp_path, monkeypatch):
        cheap = "deepseek/deepseek-v4-pro"
        _, free, _ = self._run(tmp_path, monkeypatch, models=(cheap,))
        assert free.generate.call_args.kwargs["model"] == cheap  # what scoring picks without a policy
        config = {"models": {"mode": "auto", "blocked_models": [cheap]}}
        _, held, _ = self._run(tmp_path, monkeypatch, models=(cheap,), config=config)
        assert held.generate.call_args is None or held.generate.call_args.kwargs["model"] != cheap

    def test_a_run_without_write_says_the_files_were_only_proposed(self, tmp_path, monkeypatch):
        result, _, _ = self._run(tmp_path, monkeypatch)
        assert "Proposed 1 file; nothing was written" in result.output
        assert not (tmp_path / "new.py").exists()


def test_a_native_retry_is_counted_and_paid_for():
    native = _make_native_mock([_gen(0.25), _gen(0.5)])
    with patch("openshard.run.pipeline.aggregate_retry_usage", wraps=aggregate_retry_usage) as spent:
        _invoke_native_write_candidates(native, candidates=1, verify_side_effects=[FAILS, (0, "")])
    assert native.generate.call_count == 2
    assert [a["estimated_cost"] for a in spent.call_args.args[0]] == [0.5]


def test_a_second_models_opinion_is_not_shown_as_a_check(capsys):
    render_post_run(
        stage_runs=[], routing_decision=None, verification_attempted=False, verification_passed=None, readonly_task=False,
        validator_policy=None, validator_result={"verdict": "pass"}, final_files=[], detail="default", notes=[], repo_facts=None)
    out = capsys.readouterr().out
    assert "Second model's review: pass (an opinion, not a check)" in out and "Not run (no check observed)" in out
