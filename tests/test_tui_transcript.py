"""The transcript draws only new entries, and shows what redrawing everything would show."""

from __future__ import annotations

import random

import pytest
from textual.content import Content
from textual.geometry import Offset
from textual.selection import Selection
from textual.widgets import Static

from openshard.tui import transcript
from openshard.tui.app import _HELP_TEXT, OpenShardTui, _render_openshard_block, _render_user_block

needs_fast_path = pytest.mark.skipif(
    not transcript.SUPPORTED, reason="this Textual's Content differs, so the transcript redraws everything"
)

_ENTRIES = [
    _render_user_block("/help"),
    _render_openshard_block(_HELP_TEXT),
    _render_user_block("two\nlines [/etc/hosts]\n\nand a gap"),
    _render_openshard_block("long " * 90 + "\n\n\n" + "x" * 300 + "\n  indented " + "word " * 40),
    _render_openshard_block("tab\there 你好世界" * 12 + "\n│ rail  \ttrailing   "),
    "one line, no newline",
    "",
    "\n\n",
    "[green]✓[/green] [bold]nested [dim]tags[/dim][/bold] and [red]red[/red]\n",
    "[$accent]follows the theme[/]",
]


def _make_app(tmp_path) -> OpenShardTui:
    app = OpenShardTui(path=tmp_path)
    app._git_info = {"project_name": "p", "branch": "main", "state": "clean"}
    return app


def _panel(app) -> Static:
    return app.query_one("#output-content", Static)


async def _settle(pilot) -> None:
    """Wait until Textual has nothing left to resize, lay out, scroll, draw or deliver.

    ``pilot.pause()`` alone waits for the process to look idle. Where the clock is coarse
    (Windows) that can be before the layout, so the screen would be read half updated.
    """
    screen = pilot.app.screen
    for _ in range(500):
        await pilot.pause()
        owed = (pilot.app._resize_event is not None, screen._layout_required, screen._scroll_required,
                screen._repaint_required, screen._dirty_widgets, screen._callbacks)
        if not any(owed) and not any(n.message_queue_size for n in (pilot.app, *screen.walk_children(with_self=True))):
            return
    raise AssertionError("the screen never settled")


def _snapshot(app) -> dict:
    """Everything a person can see or take from the transcript, down to each cell's selection offset."""
    panel = app.query_one("#output-panel")
    widget = _panel(app)
    return {
        "rows": [
            [(s.text, s.style, dict(s.style.meta) if s.style else None) for s in widget.render_line(y)]
            for y in range(widget.size.height)
        ],
        "size": widget.size,
        "scroll": (panel.scroll_offset, panel.max_scroll_y),
        "screen": [[(s.text, s.style) for s in line] for line in app.screen._compositor.render_strips()],
        "selected": app.screen.get_selected_text(),
    }


async def _session(tmp_path, size) -> list[dict]:
    """One scripted session: a snapshot after every step."""
    seen: list[dict] = []
    app = _make_app(tmp_path)
    async with app.run_test(size=size) as pilot:

        async def step(action=None):
            if action is not None:
                action()
            await _settle(pilot)
            seen.append(_snapshot(app))

        def select(start, end):
            app.screen.selections = {_panel(app): Selection(start, end)}

        for entry in _ENTRIES:
            await step(lambda entry=entry: app._append_output(entry))
        app.query_one("#output-panel").scroll_to(y=3, animate=False)
        await step()
        await pilot.resize_terminal(size[0] - 21, size[1] + 4)
        await step()
        await step(lambda: app._append_output(_ENTRIES[3]))
        await pilot.resize_terminal(*size)
        await step()
        # The slash menu and its scrollbar change the width and back again.
        await step(lambda: app.query_one("#task-input").load_text("/help"))
        await step(lambda: app._append_output(_ENTRIES[8]))
        await step(lambda: app.query_one("#task-input").load_text(""))
        await step(lambda: setattr(app, "theme", "nord"))
        await step(lambda: app._append_output(_ENTRIES[1]))
        await step(lambda: _panel(app).add_class("probe"))
        await step(lambda: setattr(_panel(app).styles, "color", "red"))
        await step(lambda: select(Offset(3, 2), Offset(9, 14)))
        await step(lambda: app._append_output(_ENTRIES[2]))
        await step(lambda: app.screen.clear_selection())
        await step(lambda: _panel(app).text_select_all())
        await step(lambda: app.screen.clear_selection())
        # A real drag, which depends on the offsets carried by the drawn cells.
        region = app.query_one("#output-panel").region
        await pilot.mouse_down(offset=(region.x + 4, region.y + 2))
        await pilot.hover(offset=(region.x + 12, region.y + 7))
        await step()
        await pilot.mouse_up(offset=(region.x + 12, region.y + 7))
        await step()
        await step(lambda: app.screen.clear_selection())
        await step(app._clear_output)
        await step(lambda: app._append_output(_ENTRIES[0]))
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [(80, 24), (61, 30), (300, 90)])
async def test_a_session_looks_the_same_as_redrawing_everything(tmp_path, monkeypatch, size):
    new = await _session(tmp_path, size)
    monkeypatch.setattr(transcript, "SUPPORTED", False)
    old = await _session(tmp_path, size)
    assert len(new) == len(old)
    for number, (ours, theirs) in enumerate(zip(new, old, strict=True)):
        for part in theirs:
            assert ours[part] == theirs[part], f"step {number}: {part}"
    dragged = [s["selected"] for s in new[-5:-3]]
    assert all(dragged) and old[-1]["selected"] is None


async def _random_transcripts(tmp_path) -> list[dict]:
    rng = random.Random(3)
    pieces = ["a", "word ", "  ", "\n", "\n\n", "\t", "你", "[bold]b[/bold]", "[dim]d e[/dim] ", "x" * 40, "e\u0301", "\u200b"]
    seen = []
    app = _make_app(tmp_path)
    async with app.run_test(size=(60, 24)) as pilot:
        for _ in range(10):
            app._clear_output()
            for _ in range(6):
                app._append_output("".join(rng.choice(pieces) for _ in range(rng.randint(0, 30))))
                await _settle(pilot)
            seen.append(_snapshot(app))
    return seen


@pytest.mark.asyncio
async def test_random_transcripts_look_the_same(tmp_path, monkeypatch):
    new = await _random_transcripts(tmp_path)
    monkeypatch.setattr(transcript, "SUPPORTED", False)
    assert new == await _random_transcripts(tmp_path)


@pytest.mark.asyncio
@needs_fast_path
async def test_an_append_draws_and_measures_only_the_new_entry(tmp_path, monkeypatch):
    drawn: list[str] = []
    wrapped: list[int] = []
    render, height = Content.render_strips, Content.get_height
    monkeypatch.setattr(Content, "render_strips", lambda s, *a, **k: (drawn.append(s.plain), render(s, *a, **k))[1])
    monkeypatch.setattr(Content, "get_height", lambda s, *a, **k: (wrapped.append(len(s.plain)), height(s, *a, **k))[1])
    app = _make_app(tmp_path)
    async with app.run_test(size=(80, 24)) as pilot:
        for number in range(40):
            app._append_output(f"entry {number}\n")
        await _settle(pilot)
        drawn.clear()
        wrapped.clear()
        app._append_output("the newest entry\n")
        await _settle(pilot)
        text = [d for d in drawn if "entry" in d]
        assert text == ["the newest entry\n"]
        assert max(wrapped) < 200  # the whole transcript is over 400 characters
        # A width that was drawn before needs only what came since.
        await pilot.resize_terminal(70, 24)
        await _settle(pilot)
        app._append_output("a later entry\n")
        await _settle(pilot)
        drawn.clear()
        await pilot.resize_terminal(80, 24)
        await _settle(pilot)
        assert [d for d in drawn if "entry" in d] == ["a later entry\n"]


@needs_fast_path
def test_an_older_content_still_draws_itself(tmp_path):
    shown = transcript.Transcript()
    first = shown.append("one\n")
    second = shown.append("two\n")
    assert isinstance(first, Content) and isinstance(second, Content)
    rules: dict = {}
    assert second.get_height(rules, 20) == 4  # type: ignore[arg-type]
    assert first.get_height(rules, 20) == 2  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_an_unexpected_textual_gets_plain_markup(tmp_path, monkeypatch):
    monkeypatch.setattr(transcript, "SUPPORTED", False)
    app = _make_app(tmp_path)
    async with app.run_test(size=(80, 24)) as pilot:
        app._append_output("[bold]a[/bold]\n")
        app._append_output("b\n")
        await _settle(pilot)
        assert _panel(app).content == "[bold]a[/bold]\n\nb\n"


def test_changed_signatures_are_not_supported(monkeypatch):
    monkeypatch.setattr(Content, "render_strips", lambda self, rules, width, height, style: [])
    assert transcript._supported() is False
