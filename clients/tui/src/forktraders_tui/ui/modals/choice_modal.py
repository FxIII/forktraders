"""Reusable filterable choice modal for interactive FSM prompts."""

from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option


class ChoiceModal(ModalScreen[str | None]):
    """Prompt the user to pick one option from a `(value, label)` list with live filter."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    DEFAULT_CSS = """
    ChoiceModal {
        align: center middle;
        background: rgba(9, 13, 12, 0.82);
    }

    ChoiceModal > #choice-dialog {
        width: 72;
        max-height: 24;
        padding: 1 2;
        background: #0f1714;
        border: heavy #39ff9c;
        color: #39ff9c;
    }

    ChoiceModal #choice-title {
        text-style: bold;
        color: #39ff9c;
        margin-bottom: 1;
    }

    ChoiceModal #choice-prompt {
        color: #9de8c2;
        margin-bottom: 1;
    }

    ChoiceModal #choice-filter {
        margin-bottom: 1;
        background: #090d0c;
        border: solid #2b664b;
        color: #e6fff3;
    }

    ChoiceModal #choice-list {
        height: 1fr;
        max-height: 14;
        background: #090d0c;
        border: solid #1f4d38;
    }

    ChoiceModal #choice-hint {
        color: #4a7360;
        margin-top: 1;
    }
    """

    def __init__(
        self,
        title: str,
        options: list[tuple[str, str]],
        *,
        prompt: str = "",
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._title = title
        self._prompt = prompt
        self._all_options = list(options)
        self._filtered: list[tuple[str, str]] = list(options)

    def compose(self) -> ComposeResult:
        with Vertical(id="choice-dialog"):
            yield Static(self._title, id="choice-title", markup=False)
            if self._prompt:
                yield Static(self._prompt, id="choice-prompt", markup=False)
            yield Input(placeholder="Filter options...", id="choice-filter")
            yield OptionList(id="choice-list")
            yield Static("[Enter] Select   [↑/↓] Move   [Esc] Cancel", id="choice-hint", markup=False)

    def on_mount(self) -> None:
        self._refresh_list("")
        self.query_one("#choice-filter", Input).focus()

    def _refresh_list(self, query: str) -> None:
        q = query.strip().lower()
        if q:
            self._filtered = [
                (val, label)
                for val, label in self._all_options
                if q in val.lower() or q in label.lower()
            ]
        else:
            self._filtered = list(self._all_options)
        opt_list = self.query_one("#choice-list", OptionList)
        opt_list.clear_options()
        for idx, (_val, label) in enumerate(self._filtered):
            opt_list.add_option(Option(label, id=f"opt-{idx}"))
        if self._filtered:
            opt_list.highlighted = 0

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "choice-filter":
            self._refresh_list(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "choice-filter":
            return
        if not self._filtered:
            self.dismiss(None)
            return
        opt_list = self.query_one("#choice-list", OptionList)
        idx = opt_list.highlighted if opt_list.highlighted is not None else 0
        if 0 <= idx < len(self._filtered):
            self.dismiss(self._filtered[idx][0])
        else:
            self.dismiss(self._filtered[0][0])

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        idx = event.option_index
        if 0 <= idx < len(self._filtered):
            self.dismiss(self._filtered[idx][0])

    def action_cancel(self) -> None:
        self.dismiss(None)
