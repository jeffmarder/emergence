"""Widgets that render cleanly on the Linux console.

The live ISO runs the installer on tty1: 16 foreground and 8 background colors, and a 512-glyph
Terminus font without half blocks, rounded or heavy box drawing, check marks or filled circles.
Textual's toggle, switch, button and progress widgets and its "tall" borders are drawn with
exactly those glyphs, so the TUI avoids them: everything here is built from OptionList, Input and
Static, with single-line borders and glyphs the console font has (see DESIGN.md, "TUI").
"""

from __future__ import annotations

from dataclasses import dataclass

from rich.table import Table
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.message import Message
from textual.scrollbar import ScrollBar, ScrollBarRender
from textual.widgets import Input, Label, OptionList
from textual.widgets.option_list import Option


class BlockScrollBarRender(ScrollBarRender):
    """Scrollbar thumb drawn with background color only (the console font has no eighth blocks)."""

    VERTICAL_BARS = [" "] * 8
    HORIZONTAL_BARS = [" "] * 8


ScrollBar.renderer = BlockScrollBarRender


def muted(text: str) -> str:
    """Markup for secondary text: dark grey works on the console, where dim does not."""
    return f"[ansi_bright_black]{Content(text).markup}[/]"


def grid(rows: list[tuple[Text | str, Text | str]], key_width: int, key_style: str = "") -> Table:
    """Two columns; a long value wraps within its own column instead of back to the left edge."""
    table = Table.grid(padding=(0, 1))
    table.add_column(width=key_width, no_wrap=True, style=key_style)
    table.add_column(ratio=1)
    for key, value in rows:
        table.add_row(Text(key) if isinstance(key, str) else key, value)
    return table


def bar(done: int, total: int, width: int) -> Text:
    """A █░ bar as Rich Text (for grids)."""
    filled = min(round(width * done / total), width) if total else 0
    return Text.assemble(("█" * filled, "magenta"), ("░" * (width - filled), "bright_black"))


def progress_bar(done: int, total: int, width: int) -> Content:
    filled = round(width * done / total) if total else 0
    return Content.assemble(("█" * filled, "ansi_magenta"), ("░" * (width - filled), "ansi_bright_black"))


# --------------------------------------------------------------------------- pickers


class Picker(Vertical):
    """A list to choose one value from, optionally with a filter field above it.

    Enter (or a click) picks the highlighted entry and posts Picker.Picked.
    """

    DEFAULT_CSS = """
    Picker { height: 1fr; }
    Picker > Input { margin-bottom: 1; }
    Picker > OptionList { height: 1fr; }
    """

    BINDINGS = [
        Binding("up", "move('cursor_up')", show=False),
        Binding("down", "move('cursor_down')", show=False),
        Binding("pageup", "move('page_up')", show=False),
        Binding("pagedown", "move('page_down')", show=False),
    ]

    @dataclass
    class Picked(Message):
        picker: Picker
        value: str

        @property
        def control(self) -> Picker:
            return self.picker

    @dataclass
    class Moved(Message):
        picker: Picker
        value: str

        @property
        def control(self) -> Picker:
            return self.picker

    def __init__(self, choices: list[tuple[str, str]], value: str = "", *, filter: bool = False,
                 id: str | None = None):
        super().__init__(id=id)
        self.choices = choices  # (value, prompt markup)
        self.value = value
        self.filter = filter

    def compose(self) -> ComposeResult:
        if self.filter:
            yield Input(placeholder="type to filter", classes="filter")
        yield OptionList()

    def on_mount(self) -> None:
        self._fill("")

    @property
    def options(self) -> OptionList:
        return self.query_one(OptionList)

    def focus_input(self) -> None:
        (self.query_one(Input) if self.filter else self.options).focus()

    @staticmethod
    def _rank(value: str, text: str) -> int:
        """0: exact match, 1: matches the start of the value or of a part ("new" in
        "America/New_York"), 2: matches anywhere, 3: no match."""
        value = value.casefold()
        parts = value.split("/")
        if text in (value, parts[-1]):
            return 0
        if any(p.startswith(text) for p in [value, *parts]):
            return 1
        return 2 if text in value else 3

    def _fill(self, text: str) -> None:
        text = text.casefold()
        ol = self.options
        ol.clear_options()
        if text:
            ranked = sorted((self._rank(v, text), i) for i, (v, _) in enumerate(self.choices))
            shown = [self.choices[i] for rank, i in ranked if rank < 3]
        else:
            shown = self.choices
        ol.add_options(Option(Content.from_markup(p), id=v) for v, p in shown)
        values = [v for v, _ in shown]
        if values:
            # Unfiltered: start at the current value. Filtered: at the best match.
            ol.highlighted = values.index(self.value) if not text and self.value in values else 0

    def highlighted_value(self) -> str | None:
        ol = self.options
        return None if ol.highlighted is None else ol.get_option_at_index(ol.highlighted).id

    @on(Input.Changed, ".filter")
    def _filter_changed(self, event: Input.Changed) -> None:
        self._fill(event.value)

    @on(Input.Submitted, ".filter")
    def _filter_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if (value := self.highlighted_value()) is not None:
            self.post_message(self.Picked(self, value))

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.post_message(self.Picked(self, event.option.id or ""))

    @on(OptionList.OptionHighlighted)
    def _highlighted(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        self.post_message(self.Moved(self, event.option.id or ""))

    def action_move(self, action: str) -> None:
        getattr(self.options, f"action_{action}")()


# --------------------------------------------------------------------------- check and radio lists


@dataclass
class Choice:
    key: str
    label: str
    hint: str = ""
    on: bool = False


class ChoiceList(OptionList):
    """Checkboxes ("[x]") or radio buttons ("(•)") as a list: Space or Enter toggles."""

    BINDINGS = [Binding("space", "select", "toggle", show=False)]

    class Changed(Message):
        def __init__(self, choice_list: ChoiceList):
            super().__init__()
            self.choice_list = choice_list

        @property
        def control(self) -> ChoiceList:
            return self.choice_list

    def __init__(self, choices: list[Choice], *, radio: bool = False, id: str | None = None):
        self.choices = choices
        self.radio = radio
        super().__init__(*(Option(self._prompt(c), id=c.key) for c in choices), id=id)

    def _prompt(self, c: Choice) -> Table:
        on, off = ("(•)", "( )") if self.radio else ("[x]", "[ ]")
        text = Text(c.label)
        if c.hint:
            text.append("\n" + c.hint, style="bright_black")
        # Text(): a bare "[x]" would be read as markup.
        return grid([(Text(on if c.on else off), text)], key_width=3)

    def _refresh_prompts(self) -> None:
        for c in self.choices:
            self.replace_option_prompt(c.key, self._prompt(c))

    @on(OptionList.OptionSelected)
    def _toggle(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        key = event.option.id
        for c in self.choices:
            if self.radio:
                c.on = c.key == key
            elif c.key == key:
                c.on = not c.on
        self._refresh_prompts()
        self.post_message(self.Changed(self))

    def value(self, key: str) -> bool:
        return next(c.on for c in self.choices if c.key == key)

    def selected(self) -> str:
        return next(c.key for c in self.choices if c.on)


# --------------------------------------------------------------------------- form fields


class Field(Horizontal):
    """A label to the left of an input."""

    DEFAULT_CSS = """
    Field { height: auto; }
    Field > Label { width: 16; padding: 1 1 0 0; }
    Field > Input { width: 1fr; max-width: 60; }
    """

    def __init__(self, label: str, value: str = "", *, id: str, password: bool = False,
                 placeholder: str = "", **input_kwargs):
        super().__init__(id=f"{id}-field")
        self._label = label
        self._input = Input(value, placeholder=placeholder, password=password, id=id, **input_kwargs)

    def compose(self) -> ComposeResult:
        yield Label(self._label)
        yield self._input

