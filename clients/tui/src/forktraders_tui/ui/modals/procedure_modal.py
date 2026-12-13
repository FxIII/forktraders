"""Modal dialog for attaching, pausing, resuming, or detaching a ship procedure."""

from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static


class ProcedureModal(ModalScreen[dict[str, Any] | None]):
    """Manage a per-ship `.py` ShipProcedure state machine (`[A]` key)."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    DEFAULT_CSS = """
    ProcedureModal {
        align: center middle;
        background: rgba(9, 13, 12, 0.80);
    }

    ProcedureModal > #proc-dialog {
        width: 74;
        height: auto;
        padding: 1 2;
        background: #0f1714;
        border: heavy #39ff9c;
        color: #39ff9c;
    }

    ProcedureModal #proc-title {
        text-style: bold;
        color: #39ff9c;
        margin-bottom: 1;
    }

    ProcedureModal #proc-status-box {
        background: #090d0c;
        border: tall #1f3b2f;
        padding: 0 1;
        margin-bottom: 1;
        color: #40e0d0;
    }

    ProcedureModal #proc-path-label {
        color: #39ff9c;
        margin-bottom: 0;
    }

    ProcedureModal #proc-path-input {
        width: 1fr;
        background: #090d0c;
        border: tall #1f3b2f;
        color: #39ff9c;
        margin-bottom: 1;
    }

    ProcedureModal #proc-path-input:focus {
        border: tall #39ff9c;
    }

    ProcedureModal #proc-error {
        color: #ff4d4d;
        height: auto;
        margin-bottom: 1;
    }

    ProcedureModal #proc-actions {
        height: auto;
        align-horizontal: right;
    }

    ProcedureModal #proc-actions Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        ship_symbol: str,
        *,
        active_procedure_name: str | None = None,
        state_label: str = "MANUAL",
        is_active: bool = False,
        is_paused: bool = False,
        initial_path: str = "",
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self.ship_symbol = ship_symbol
        self._active_procedure_name = active_procedure_name
        self._state_label = state_label
        self._is_active = is_active
        self._is_paused = is_paused
        self._initial_path = initial_path

    def compose(self) -> ComposeResult:
        has_proc = self._active_procedure_name is not None
        if not has_proc:
            mode_badge = "MANUAL"
        elif self._is_paused:
            mode_badge = "PAUSED"
        elif self._is_active:
            mode_badge = "AUTO // ACTIVE"
        else:
            mode_badge = "INACTIVE"

        status_text = (
            f"PROCEDURE : {self._active_procedure_name or 'NONE'}\n"
            f"STATE     : {self._state_label}\n"
            f"MODE      : {mode_badge}"
        )

        with Vertical(id="proc-dialog"):
            yield Static(f"PROCEDURE CONTROL // {self.ship_symbol}", id="proc-title")
            yield Static(status_text, id="proc-status-box")
            yield Static("Attach Python state-machine script (.py):", id="proc-path-label")
            yield Input(
                value=self._initial_path,
                placeholder="/path/to/my_procedure.py",
                id="proc-path-input",
            )
            yield Static("", id="proc-error")
            with Horizontal(id="proc-actions"):
                yield Button("CANCEL", id="btn-cancel")
                if has_proc:
                    if self._is_paused:
                        yield Button("RESUME", id="btn-resume", variant="warning")
                    else:
                        yield Button("PAUSE", id="btn-pause", variant="warning")
                    yield Button("DETACH", id="btn-detach", variant="error")
                yield Button("ATTACH", id="btn-attach", variant="success")

    def on_mount(self) -> None:
        self.query_one("#proc-path-input", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "proc-path-input":
            self._submit_attach()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-cancel":
            self.dismiss(None)
        elif btn_id == "btn-attach":
            self._submit_attach()
        elif btn_id == "btn-detach":
            self.dismiss({"action": "detach", "ship_symbol": self.ship_symbol})
        elif btn_id == "btn-pause":
            self.dismiss({"action": "pause", "ship_symbol": self.ship_symbol})
        elif btn_id == "btn-resume":
            self.dismiss({"action": "resume", "ship_symbol": self.ship_symbol})

    def _submit_attach(self) -> None:
        raw_path = self.query_one("#proc-path-input", Input).value.strip()
        error_label = self.query_one("#proc-error", Static)
        if not raw_path:
            error_label.update("Enter a .py procedure file path to attach.")
            return
        if not raw_path.endswith(".py"):
            error_label.update("Procedure script must be a .py file.")
            return
        error_label.update("")
        self.dismiss(
            {
                "action": "attach",
                "ship_symbol": self.ship_symbol,
                "path": raw_path,
            }
        )
