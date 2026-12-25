"""The transcript: many entries in one widget, drawing only the entries that are new.

Textual parses, wraps and styles all of a widget's content whenever any of it changes.
Entries are only ever added at the end, so rows already drawn stay right until the width
or a style changes. ``_TranscriptContent`` keeps them by overriding ``get_height`` and
``render_strips``, the public methods of Textual's Visual protocol; copying and selecting
are Textual's own. A Textual where those methods look different gets one markup string,
which redraws everything.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field, fields
from typing import TYPE_CHECKING

from textual.strip import Strip

try:
    from textual.content import Content, Span
except ImportError:  # an old Textual without Content
    Content = object  # type: ignore[assignment,misc]

if TYPE_CHECKING:
    from textual.css.styles import RulesMap
    from textual.style import Style
    from textual.visual import RenderOptions

# The slash menu can bring a scrollbar, which switches the width back and forth.
_KEPT_ROWS = 2
_KEPT_HEIGHTS = 4  # layout also measures widths it does not draw


def _supported() -> bool:
    """True when this Textual has the overridden methods, and their inputs, as written here."""
    try:
        from textual.visual import RenderOptions

        return (
            "strip_control_codes" in inspect.signature(Content).parameters
            and list(inspect.signature(Content.render_strips).parameters)
            == ["self", "width", "height", "style", "options"]
            and list(inspect.signature(Content.get_height).parameters) == ["self", "rules", "width"]
            and list(inspect.signature(Strip.apply_offsets).parameters) == ["self", "x", "y"]
            and {f.name for f in fields(RenderOptions)}
            == {"get_style", "rules", "selection", "selection_style", "post_style"}
        )
    except (ImportError, AttributeError, TypeError, ValueError):
        return False


SUPPORTED = _supported()


class Transcript:
    """The entries shown so far."""

    def __init__(self) -> None:
        self._markup: list[str] = []
        self._entries: list[Content] = []
        self._drawn = _Drawn()

    def append(self, markup: str) -> Content | str:
        """Add an entry, which must close its own tags, and return what the widget should show."""
        if not SUPPORTED:
            self._markup.append(markup)
            return "\n".join(self._markup)
        self._entries = [*self._entries, Content.from_markup(markup)]
        return _TranscriptContent(self._entries, self._drawn)


@dataclass
class _Rows:
    """The drawn rows of the first ``count`` entries, for one width and style."""

    styles: dict[str | Style, Style] = field(default_factory=dict)  # what each tag meant when drawn
    count: int = 0
    lines: int = 0  # lines before wrapping: the unit of a selection's y
    rows: list[Strip] = field(default_factory=list)


@dataclass
class _Drawn:
    """What is known about the first entries, shared by each content of one growing transcript."""

    heights: dict[object, tuple[int, int]] = field(default_factory=dict)  # key -> (entries, rows)
    rows: dict[object, _Rows] = field(default_factory=dict)


def _wrap_rules(rules: RulesMap) -> tuple[object, ...]:
    return tuple(rules.get(name) for name in ("text_align", "text_overflow", "text_wrap", "line_pad"))


def _make_room(kept: dict, key: object, limit: int) -> None:
    """Drop the oldest entry of ``kept`` if adding ``key`` would exceed ``limit``."""
    if key not in kept and len(kept) >= limit:
        del kept[next(iter(kept))]


def _at_line(strip: Strip, line: int) -> Strip:
    """``strip`` with its mouse-selection offsets moved from its entry to the whole transcript."""
    first = next(iter(strip), None)
    if first is None or first.style is None:
        return strip
    return strip.apply_offsets(first.style.meta["offset"][0], line + first.style.meta["offset"][1])


class _TranscriptContent(Content):
    """The entries joined by newlines."""

    def __init__(self, entries: list[Content], drawn: _Drawn) -> None:
        spans: list[Span] = []
        start = 0
        for entry in entries:
            spans += [Span(start + span.start, start + span.end, span.style) for span in entry.spans]
            start += len(entry.plain) + 1
        # Each entry has had its control codes stripped already.
        super().__init__("\n".join(entry.plain for entry in entries), spans, strip_control_codes=False)
        self._entries = entries
        self._drawn = drawn

    def get_height(self, rules: RulesMap, width: int) -> int:
        heights = self._drawn.heights
        key = (width, *_wrap_rules(rules))
        count, height = heights.get(key, (0, 0))
        if count > len(self._entries):  # an older content than the one last measured
            return super().get_height(rules, width)
        if count < len(self._entries):
            height += sum(entry.get_height(rules, width) for entry in self._entries[count:])
            _make_room(heights, key, _KEPT_HEIGHTS)
            heights[key] = (len(self._entries), height)
        return height

    def render_strips(self, width: int, height: int | None, style: Style, options: RenderOptions) -> list[Strip]:
        if (
            not width
            or options.selection is not None
            or options.post_style is not None
            or options.rules.get("text_align", "left") not in ("left", "start")
        ):
            return super().render_strips(width, height, style, options)
        key = (width, style, *_wrap_rules(options.rules))
        drawn = self._drawn.rows.get(key)
        if drawn is None or any(options.get_style(tag) != was for tag, was in drawn.styles.items()):
            _make_room(self._drawn.rows, key, _KEPT_ROWS)
            drawn = self._drawn.rows[key] = _Rows()
        if drawn.count > len(self._entries):
            return super().render_strips(width, height, style, options)
        for entry in self._entries[drawn.count :]:
            for span in entry.spans:
                drawn.styles.setdefault(span.style, options.get_style(span.style))
            drawn.rows += [_at_line(row, drawn.lines) for row in entry.render_strips(width, None, style, options)]
            drawn.lines += entry.plain.count("\n") + 1
            drawn.count += 1
        return drawn.rows[:height]
