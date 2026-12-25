"""Text the TUI did not write is shown and copied exactly, whatever brackets it holds."""

from __future__ import annotations

import random
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from textual.color import Color
from textual.content import Content
from textual.widgets import Static

from openshard.tui.action_blocks import (
    render_action_block,
    render_check_actions_section,
    render_evidence_section,
)
from openshard.tui.app import (
    OpenShardTui,
    TaskInput,
    _render_openshard_block,
    _render_user_block,
)
from openshard.tui.state import get_guardrails

_SIZE = (120, 55)
_AWKWARD = [
    "why is [/etc/hosts] used",
    "[argv] openshard run\n[exit] 1\n[output tail]\n[exception] KeyError",
    "list[int], dict[str, list[int]], a[0], a[-1], [A] [$x] [] [ ] [/] [[b]]",
    "[bold]typed by hand[/bold] [link='x']y[/link] [@click=app.quit]z",
    "unclosed [bold and [/",
    r"\[x] \\[y] a\[b] C:\dir" + "\\",
    "\\",
    "tab\there\n\n\nblank lines",
]


def _make_app(tmp_path, project="test-project") -> OpenShardTui:
    app = OpenShardTui(path=tmp_path)
    app._git_info = {"project_name": project, "branch": "main", "state": "clean"}
    app._guardrails = get_guardrails()
    return app


def _plain(markup: str) -> str:
    return Content.from_markup(markup).plain


async def _submit(app, pilot, text: str) -> None:
    ta = app.query_one("#task-input", TaskInput)
    ta.focus()
    ta.load_text(text)
    await pilot.press("enter")
    await pilot.pause()


def _copied(app) -> str:
    app.query_one("#output-content", Static).text_select_all()
    return app.screen.get_selected_text()


@pytest.mark.parametrize("text", _AWKWARD)
def test_blocks_show_awkward_text_exactly(text):
    assert _plain(_render_openshard_block(text)) == f"OPENSHARD\n{text}\n"
    rows = "".join(f"│  {line}\n" for line in text.split("\n"))
    assert _plain(_render_user_block(text)) == f"│  YOU\n{rows}"
    assert _plain(render_action_block(text, text)) == f"  {text}\n    ↳ {text}"


def test_blocks_show_random_text_exactly():
    rng = random.Random(7)
    pieces = ["[", "]", "\\", "/", "a", "bold", "dim", " ", "\n", "$", "@click=", "'", '"', "(", "#", "1", "=", "%"]
    for _ in range(3000):
        text = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 14)))
        # Followed by the next entry's markup, as in the transcript.
        both = _render_openshard_block(text) + "\n" + _render_user_block("next")
        assert _plain(both) == f"OPENSHARD\n{text}\n\n│  YOU\n│  next\n", repr(text)


@pytest.mark.asyncio
async def test_bracketed_question_does_not_crash_the_app(tmp_path):
    app = _make_app(tmp_path)
    async with app.run_test(size=_SIZE) as pilot:
        await _submit(app, pilot, "/ask why is [/etc/hosts] used")
        assert "│  /ask why is [/etc/hosts] used\n" in _copied(app)


@pytest.mark.asyncio
async def test_command_output_is_copied_exactly(tmp_path):
    output = "\n".join(_AWKWARD)
    app = _make_app(tmp_path)
    async with app.run_test(size=_SIZE) as pilot:
        app._on_cli_result(output, "Failed (exit 1).", False, False, 1)
        await pilot.pause()
        assert _copied(app).rstrip("\n") == f"OPENSHARD\n{output}\nFailed (exit 1)."


@pytest.mark.asyncio
async def test_running_task_and_project_name_with_brackets(tmp_path):
    app = _make_app(tmp_path, project="site[/v2]")
    with patch.object(OpenShardTui, "_run_cli_async"):
        async with app.run_test(size=_SIZE) as pilot:
            assert "site[/v2]" in str(app.query_one("#header-project", Static).render())
            await _submit(app, pilot, "fix [/etc/hosts] parsing")
            assert "Executing: fix [/etc/hosts] parsing" in str(app.query_one("#mode-strip-left", Static).render())


@pytest.mark.asyncio
async def test_own_styling_still_applies_around_escaped_text(tmp_path):
    entry = {
        "run_timeline": [{"label": "Read a[0]", "detail": "list[int]"}],
        "review_checks": [{"name": "lint[py]", "status": "passed", "summary": "ok [all]"}],
    }
    app = _make_app(tmp_path)
    with patch("openshard.tui.state.load_last_run_entry", return_value=entry):
        async with app.run_test(size=_SIZE) as pilot:
            app._append_output(_render_user_block("[bold]hi"))
            app._on_cli_result("out [x]", "Done.", False, True, 0)
            await pilot.pause()
            content = app.query_one("#output-content", Static).render()
            assert isinstance(content, Content)
            styled = [(content.plain[s.start : s.end], str(s.style)) for s in content.spans]
    assert ("YOU", "bold") in styled and ("ACTIONS", "bold") in styled
    assert ("list[int]", "dim") in styled and ("ok [all]", "dim") in styled
    assert ("✓", "green") in styled
    assert "Read a[0]" in content.plain and "lint[py]" in content.plain
    assert "│  [bold]hi\n" in content.plain and "\nout [x]\nDone.\n" in content.plain


@pytest.mark.asyncio
async def test_openshard_label_is_orange(tmp_path):
    app = _make_app(tmp_path)
    async with app.run_test(size=_SIZE) as pilot:
        app._append_output(_render_openshard_block("hello"))
        await pilot.pause()
        label = next(s for s in app.query_one("#output-content", Static).render_line(0) if s.text == "OPENSHARD")
    assert label.style is not None and label.style.color == Color.parse("darkorange").rich_color


def test_evidence_and_check_rows_keep_bracketed_names():
    evidence = [
        SimpleNamespace(path="app/[slug]/page.tsx", roles=["changed"]),
        SimpleNamespace(path="app/[id]/page.tsx", roles=["changed", "inspected"]),
    ]
    text = _plain(render_evidence_section(evidence))  # type: ignore[arg-type]
    assert "Changed app/[slug]/page.tsx" in text and "\n  app/[id]/page.tsx\n" in text
    checks = _plain(render_check_actions_section([{"name": "t[a]", "status": "failed", "summary": "1 [err]"}]))
    assert "  ✗ t[a]\n    ↳ 1 [err]" in checks
