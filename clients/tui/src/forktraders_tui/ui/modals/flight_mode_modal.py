"""FlightModeModal for selecting CRUISE, BURN, DRIFT, or STEALTH."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

FLIGHT_MODES: tuple[tuple[str, str, str], ...] = (
    ("CRUISE", "[1]", "Standard speed, standard fuel burn"),
    ("BURN", "[2]", "High speed, 2x fuel consumption"),
    ("DRIFT", "[3]", "Low speed, minimal fuel (1 unit)"),
    ("STEALTH", "[4]", "Low visibility, slower speed"),
)


class FlightModeModal(ModalScreen[str | None]):
    """Modal dialog for choosing a ship's navigation flight mode."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("1", "choose('CRUISE')", "Cruise", show=False),
        Binding("c", "choose('CRUISE')", "Cruise", show=False),
        Binding("2", "choose('BURN')", "Burn", show=False),
        Binding("b", "choose('BURN')", "Burn", show=False),
        Binding("3", "choose('DRIFT')", "Drift", show=False),
        Binding("d", "choose('DRIFT')", "Drift", show=False),
        Binding("4", "choose('STEALTH')", "Stealth", show=False),
        Binding("s", "choose('STEALTH')", "Stealth", show=False),
    ]

    def __init__(
        self,
        current_mode: str = "CRUISE",
        *,
        ship_symbol: str = "",
    ) -> None:
        super().__init__()
        self._current_mode = current_mode.upper()
        self._ship_symbol = ship_symbol

    def compose(self) -> ComposeResult:
        title = (
            f"FLIGHT MODE // {self._ship_symbol}"
            if self._ship_symbol
            else "SELECT FLIGHT MODE"
        )
        with Vertical(classes="modal-dialog-narrow"):
            yield Static(title, classes="modal-title")
            yield Static(
                f"Current mode: {self._current_mode}  (press 1-4 or click)",
                classes="modal-subtitle",
            )
            for mode, hotkey, desc in FLIGHT_MODES:
                marker = " [ACTIVE]" if mode == self._current_mode else ""
                classes = "mode-option-btn -current" if mode == self._current_mode else "mode-option-btn"
                yield Button(
                    f"{hotkey} {mode:<8} — {desc}{marker}",
                    id=f"mode-{mode}",
                    classes=classes,
                )
            with Horizontal(classes="modal-actions"):
                yield Button("Cancel [Esc]", id="btn-mode-cancel")

    def on_mount(self) -> None:
        target_id = (
            f"#mode-{self._current_mode}"
            if self._current_mode in {m for m, _, _ in FLIGHT_MODES}
            else "#mode-CRUISE"
        )
        self.query_one(target_id, Button).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_choose(self, mode: str) -> None:
        self.dismiss(mode)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id == "btn-mode-cancel":
            self.dismiss(None)
        elif btn_id.startswith("mode-"):
            self.dismiss(btn_id.removeprefix("mode-"))
