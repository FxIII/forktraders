"""Modal dialog for entering a positive integer quantity."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static


class AmountModal(ModalScreen[int | None]):
    """Prompt the user for a positive integer quantity with optional min/max bounds."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    DEFAULT_CSS = """
    AmountModal {
        align: center middle;
        background: rgba(9, 13, 12, 0.80);
    }

    AmountModal > #amount-dialog {
        width: 54;
        height: auto;
        padding: 1 2;
        background: #0f1714;
        border: heavy #39ff9c;
        color: #39ff9c;
    }

    AmountModal #amount-title {
        text-style: bold;
        color: #39ff9c;
        margin-bottom: 1;
    }

    AmountModal #amount-prompt {
        color: #40e0d0;
        margin-bottom: 1;
    }

    AmountModal #amount-hint {
        color: #ffb000;
        margin-bottom: 1;
    }

    AmountModal #amount-input-row {
        height: auto;
        margin-bottom: 1;
    }

    AmountModal #amount-input {
        width: 1fr;
        background: #090d0c;
        border: tall #1f3b2f;
        color: #39ff9c;
    }

    AmountModal #amount-input:focus {
        border: tall #39ff9c;
    }

    AmountModal #btn-max {
        width: 9;
        margin-left: 1;
    }

    AmountModal #amount-error {
        color: #ff4d4d;
        height: auto;
        margin-bottom: 1;
    }

    AmountModal #amount-actions {
        height: auto;
        align-horizontal: right;
    }

    AmountModal #amount-actions Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        title: str = "ENTER QUANTITY",
        *,
        prompt: str = "",
        max_amount: int | None = None,
        min_amount: int = 1,
        default_amount: int | None = None,
        confirm_label: str = "CONFIRM",
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._title = title
        self._prompt = prompt
        self._max_amount = max_amount
        self._min_amount = max(1, min_amount)
        self._default_amount = default_amount
        self._confirm_label = confirm_label

    def compose(self) -> ComposeResult:
        hint_parts = [f"MIN: {self._min_amount}"]
        if self._max_amount is not None:
            hint_parts.append(f"MAX: {self._max_amount}")
        hint_text = "  |  ".join(hint_parts)

        initial_value = ""
        if self._default_amount is not None:
            initial_value = str(self._default_amount)
        elif self._max_amount is not None and self._max_amount >= self._min_amount:
            initial_value = str(min(self._min_amount, self._max_amount))
        else:
            initial_value = str(self._min_amount)

        with Vertical(id="amount-dialog"):
            yield Static(self._title, id="amount-title")
            if self._prompt:
                yield Static(self._prompt, id="amount-prompt")
            yield Static(hint_text, id="amount-hint")
            with Horizontal(id="amount-input-row"):
                yield Input(
                    value=initial_value,
                    placeholder=f"Integer ({hint_text})",
                    id="amount-input",
                )
                if self._max_amount is not None and self._max_amount >= self._min_amount:
                    yield Button("MAX", id="btn-max", variant="warning")
            yield Static("", id="amount-error")
            with Horizontal(id="amount-actions"):
                yield Button("CANCEL", id="btn-cancel")
                yield Button(self._confirm_label, id="btn-confirm", variant="success")

    def on_mount(self) -> None:
        self.query_one("#amount-input", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-max" and self._max_amount is not None:
            inp = self.query_one("#amount-input", Input)
            inp.value = str(self._max_amount)
            self.query_one("#amount-error", Static).update("")
            inp.focus()
        elif event.button.id == "btn-confirm":
            self._submit()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "amount-input":
            self._submit()

    def _submit(self) -> None:
        raw = self.query_one("#amount-input", Input).value.strip()
        error_label = self.query_one("#amount-error", Static)
        try:
            value = int(raw)
        except ValueError:
            error_label.update("Enter a valid positive integer.")
            return

        if value < self._min_amount:
            error_label.update(f"Quantity must be at least {self._min_amount}.")
            return
        if self._max_amount is not None and value > self._max_amount:
            error_label.update(f"Quantity cannot exceed {self._max_amount}.")
            return

        error_label.update("")
        self.dismiss(value)
