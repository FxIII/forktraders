"""Modal dialog for selecting a Warp or Jump destination waypoint/system."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Static


class JumpWarpModal(ModalScreen[str | None]):
    """Select or enter a destination waypoint/system symbol for Warp or Jump."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    DEFAULT_CSS = """
    JumpWarpModal {
        align: center middle;
        background: rgba(9, 13, 12, 0.80);
    }

    JumpWarpModal > #jw-dialog {
        width: 72;
        max-height: 28;
        height: auto;
        padding: 1 2;
        background: #0f1714;
        border: heavy #40e0d0;
        color: #39ff9c;
    }

    JumpWarpModal #jw-title {
        text-style: bold;
        color: #40e0d0;
        margin-bottom: 1;
    }

    JumpWarpModal #jw-context {
        color: #ffb000;
        margin-bottom: 1;
    }

    JumpWarpModal #dest-input {
        width: 1fr;
        background: #090d0c;
        border: tall #1f3b2f;
        color: #39ff9c;
        margin-bottom: 1;
    }

    JumpWarpModal #dest-input:focus {
        border: tall #39ff9c;
    }

    JumpWarpModal #dest-table {
        height: 10;
        background: #090d0c;
        border: tall #1f3b2f;
        margin-bottom: 1;
    }

    JumpWarpModal #jw-error {
        color: #ff4d4d;
        height: auto;
        margin-bottom: 1;
    }

    JumpWarpModal #jw-actions {
        height: auto;
        align-horizontal: right;
    }

    JumpWarpModal #jw-actions Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        mode: str = "WARP",
        *,
        ship_symbol: str = "",
        current_waypoint: str = "",
        candidates: Sequence[dict[str, Any] | str] | None = None,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._mode = mode.strip().upper() or "WARP"
        self._ship_symbol = ship_symbol
        self._current_waypoint = current_waypoint
        self._candidates: list[dict[str, Any]] = self._normalize_candidates(candidates)
        self._filtered_symbols: list[str] = []

    @staticmethod
    def _normalize_candidates(
        candidates: Sequence[dict[str, Any] | str] | None,
    ) -> list[dict[str, Any]]:
        if not candidates:
            return []
        result: list[dict[str, Any]] = []
        for item in candidates:
            if isinstance(item, str):
                sym = item.strip().upper()
                if sym:
                    result.append({"symbol": sym, "type": "", "info": ""})
            elif isinstance(item, dict):
                sym = str(item.get("symbol") or "").strip().upper()
                if not sym:
                    continue
                wp_type = str(item.get("type") or "")
                parts: list[str] = []
                if "x" in item and "y" in item:
                    parts.append(f"({item['x']}, {item['y']})")
                if "distance" in item and item["distance"] is not None:
                    parts.append(f"d={item['distance']}")
                if item.get("systemSymbol") and item["systemSymbol"] not in sym:
                    parts.append(str(item["systemSymbol"]))
                result.append(
                    {
                        "symbol": sym,
                        "type": wp_type,
                        "info": " ".join(parts),
                    }
                )
        return result

    def compose(self) -> ComposeResult:
        title = f"{self._mode} DESTINATION"
        if self._ship_symbol:
            title = f"{title} // {self._ship_symbol}"
        context = (
            f"ORIGIN: {self._current_waypoint}"
            if self._current_waypoint
            else "Enter destination waypoint/system symbol or select below."
        )

        with Vertical(id="jw-dialog"):
            yield Static(title, id="jw-title")
            yield Static(context, id="jw-context")
            yield Input(
                placeholder="Destination symbol (e.g. X1-AB12-A1)",
                id="dest-input",
            )
            if self._candidates:
                yield DataTable(id="dest-table", cursor_type="row")
            yield Static("", id="jw-error")
            with Horizontal(id="jw-actions"):
                yield Button("CANCEL", id="btn-cancel")
                yield Button(self._mode, id="btn-confirm", variant="success")

    def on_mount(self) -> None:
        if self._candidates:
            table = self.query_one("#dest-table", DataTable)
            table.add_columns("SYMBOL", "TYPE", "INFO")
            self._populate_table("")
        self.query_one("#dest-input", Input).focus()

    def _populate_table(self, filter_text: str) -> None:
        if not self._candidates:
            return
        table = self.query_one("#dest-table", DataTable)
        table.clear()
        self._filtered_symbols.clear()
        needle = filter_text.strip().upper()
        for cand in self._candidates:
            sym = cand["symbol"]
            if needle and needle not in sym and needle not in cand["type"].upper():
                continue
            self._filtered_symbols.append(sym)
            table.add_row(sym, cand["type"] or "-", cand["info"] or "-", key=sym)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "dest-input":
            self.query_one("#jw-error", Static).update("")
            if self._candidates:
                self._populate_table(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "dest-input":
            self._submit()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id != "dest-table":
            return
        if event.row_key is not None and event.row_key.value is not None:
            sym = str(event.row_key.value)
            inp = self.query_one("#dest-input", Input)
            if inp.value.strip().upper() != sym:
                with inp.prevent(Input.Changed):
                    inp.value = sym

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id != "dest-table":
            return
        if event.row_key is not None and event.row_key.value is not None:
            self.dismiss(str(event.row_key.value))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-confirm":
            self._submit()

    def _submit(self) -> None:
        dest = self.query_one("#dest-input", Input).value.strip().upper()
        if not dest:
            self.query_one("#jw-error", Static).update(
                "Destination symbol is required."
            )
            return
        self.dismiss(dest)
