"""Modal dialog for confirming a destructive action."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static


class ConfirmModal(ModalScreen[bool]):
    """Centered confirmation modal with `y` to confirm and `n`/`Esc` to cancel."""

    BINDINGS = [
        Binding("y", "confirm", "Confirm", show=False, priority=True),
        Binding("Y", "confirm", "Confirm", show=False, priority=True),
        Binding("n", "cancel", "Cancel", show=False, priority=True),
        Binding("N", "cancel", "Cancel", show=False, priority=True),
        Binding("escape", "cancel", "Cancel", show=False, priority=True),
    ]

    DEFAULT_CSS = """
    ConfirmModal {
        align: center middle;
        background: rgba(9, 13, 12, 0.80);
    }

    ConfirmModal > #confirm-dialog {
        width: 56;
        height: auto;
        padding: 1 2;
        background: #0f1714;
        border: heavy #ff4d4d;
        color: #ff4d4d;
    }

    ConfirmModal #confirm-title {
        text-style: bold;
        color: #ff4d4d;
        margin-bottom: 1;
    }

    ConfirmModal #confirm-prompt {
        color: #c6f5de;
        margin-bottom: 1;
    }

    ConfirmModal #confirm-hint {
        color: #ffb000;
        margin-bottom: 1;
    }

    ConfirmModal #confirm-actions {
        height: auto;
        align: right middle;
    }

    ConfirmModal Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        *,
        title: str,
        prompt: str,
        confirm_label: str = "CONFIRM \\[y]",
        cancel_label: str = "CANCEL \\[n]",
    ) -> None:
        super().__init__()
        self._title = title
        self._prompt = prompt
        self._confirm_label = confirm_label
        self._cancel_label = cancel_label

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-dialog"):
            yield Static(self._title, id="confirm-title")
            yield Static(self._prompt, id="confirm-prompt")
            yield Static("Press \\[y] to confirm or \\[n] / \\[Esc] to cancel.", id="confirm-hint")
            with Horizontal(id="confirm-actions"):
                yield Button(self._cancel_label, id="btn-cancel")
                yield Button(self._confirm_label, id="btn-confirm", variant="error")

    def on_mount(self) -> None:
        self.query_one("#btn-cancel", Button).focus()

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-confirm":
            self.dismiss(True)
        elif event.button.id == "btn-cancel":
            self.dismiss(False)
