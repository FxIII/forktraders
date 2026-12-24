"""Modal dialog for attaching, editing, pausing, resuming, or detaching a ship procedure."""

from __future__ import annotations

from pathlib import Path
import subprocess
from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from forktraders_tui.procedures.loader import (
    discover_user_procedures,
    resolve_editor,
    seed_default_procedures,
)


class ProcedureModal(ModalScreen[dict[str, Any] | None]):
    """Manage a per-ship `.py` ShipProcedure state machine (`[a]` key)."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("e", "edit_selected", "Edit", show=False),
    ]

    DEFAULT_CSS = """
    ProcedureModal {
        align: center middle;
        background: rgba(5, 10, 8, 0.80);
    }

    ProcedureModal > #proc-dialog {
        width: 78;
        height: auto;
        background: #0f1714;
        border: heavy #39ff9c;
        padding: 1 2;
        color: #39ff9c;
    }

    ProcedureModal #proc-title {
        text-style: bold;
        color: #ffb000;
        margin-bottom: 1;
    }

    ProcedureModal #proc-status-box {
        background: #090d0c;
        border: solid #1f3b2f;
        padding: 0 1;
        margin-bottom: 1;
        color: #40e0d0;
    }

    ProcedureModal #proc-list-label {
        color: #93ccb0;
        margin-bottom: 0;
    }

    ProcedureModal #proc-preset-list {
        height: 6;
        background: #090d0c;
        border: solid #1f3b2f;
        margin-bottom: 1;
        color: #39ff9c;
    }

    ProcedureModal #proc-path-label {
        color: #93ccb0;
        margin-bottom: 0;
    }

    ProcedureModal #proc-path-input {
        background: #090d0c;
        border: solid #1f3b2f;
        color: #39ff9c;
        margin-bottom: 1;
    }

    ProcedureModal #proc-path-input:focus {
        border: solid #ffb000;
    }

    ProcedureModal #proc-error {
        color: #ff4b4b;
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
        procedures_dir: Path | None = None,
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
        self._procedures_dir = procedures_dir
        self._option_paths: dict[str, str] = {}

    def _load_options(self) -> list[Option]:
        seed_default_procedures(self._procedures_dir)
        self._option_paths.clear()
        options: list[Option] = []
        for script_path in discover_user_procedures(self._procedures_dir):
            opt_id = f"proc:{script_path}"
            self._option_paths[opt_id] = str(script_path)
            options.append(Option(script_path.name, id=opt_id))
        return options

    def _refresh_preset_list(self) -> None:
        preset_list = self.query_one("#proc-preset-list", OptionList)
        prev_idx = preset_list.highlighted or 0
        preset_list.clear_options()
        options = self._load_options()
        if options:
            preset_list.add_options(options)
            preset_list.highlighted = min(prev_idx, len(options) - 1)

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

        options = self._load_options()
        input_initial = (
            "" if self._initial_path in self._option_paths.values() else self._initial_path
        )

        with Vertical(id="proc-dialog"):
            yield Static(f"PROCEDURE CONTROL // {self.ship_symbol}", id="proc-title")
            yield Static(status_text, id="proc-status-box")
            yield Static(
                "Procedures (~/.config/forktraders-tui/procedures/*.py):",
                id="proc-list-label",
            )
            yield OptionList(*options, id="proc-preset-list")
            yield Static("Or custom script path (.py):", id="proc-path-label")
            yield Input(
                value=input_initial,
                placeholder="/path/to/my_procedure.py",
                id="proc-path-input",
            )
            yield Static("", id="proc-error")
            with Horizontal(id="proc-actions"):
                yield Button("CANCEL", id="btn-cancel")
                yield Button("EDIT [e]", id="btn-edit")
                if has_proc:
                    if self._is_paused:
                        yield Button("RESUME", id="btn-resume", variant="warning")
                    else:
                        yield Button("PAUSE", id="btn-pause", variant="warning")
                    yield Button("DETACH", id="btn-detach", variant="error")
                yield Button("ATTACH", id="btn-attach", variant="success")

    def on_mount(self) -> None:
        preset_list = self.query_one("#proc-preset-list", OptionList)
        matched_idx: int | None = None
        if self._initial_path:
            for idx, path_val in enumerate(self._option_paths.values()):
                if path_val == self._initial_path:
                    matched_idx = idx
                    break
        if preset_list.option_count > 0 and (not self._initial_path or matched_idx is not None):
            preset_list.highlighted = matched_idx if matched_idx is not None else 0
            preset_list.focus()
        else:
            self.query_one("#proc-path-input", Input).focus()

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_list.id != "proc-preset-list":
            return
        if self.focused is event.option_list:
            path_input = self.query_one("#proc-path-input", Input)
            if path_input.value:
                path_input.value = ""

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _selected_target_path(self) -> str | None:
        raw_path = self.query_one("#proc-path-input", Input).value.strip()
        if raw_path:
            return raw_path
        preset_list = self.query_one("#proc-preset-list", OptionList)
        highlighted = preset_list.highlighted
        if highlighted is not None and 0 <= highlighted < preset_list.option_count:
            opt = preset_list.get_option_at_index(highlighted)
            if opt.id and opt.id in self._option_paths:
                return self._option_paths[opt.id]
        return None

    def action_edit_selected(self) -> None:
        if isinstance(self.focused, Input):
            return
        self._open_editor()

    def _open_editor(self) -> None:
        error_label = self.query_one("#proc-error", Static)
        target = self._selected_target_path()
        if not target:
            error_label.update("Select a procedure or enter a .py file path to edit.")
            return
        if not target.endswith(".py"):
            error_label.update("Procedure script must be a .py file.")
            return
        error_label.update("")

        cmd = [*resolve_editor(), str(Path(target).expanduser())]
        try:
            with self.app.suspend():
                subprocess.run(cmd, check=False)
        except Exception as exc:
            error_label.update(f"Failed to launch editor: {exc}")
            return
        self._refresh_preset_list()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id != "proc-preset-list":
            return
        opt_id = event.option.id
        if opt_id and opt_id in self._option_paths:
            self.dismiss(
                {
                    "action": "attach",
                    "ship_symbol": self.ship_symbol,
                    "path": self._option_paths[opt_id],
                }
            )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "proc-path-input":
            self._submit_attach()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-cancel":
            self.dismiss(None)
        elif btn_id == "btn-edit":
            self._open_editor()
        elif btn_id == "btn-attach":
            self._submit_attach()
        elif btn_id == "btn-detach":
            self.dismiss({"action": "detach", "ship_symbol": self.ship_symbol})
        elif btn_id == "btn-pause":
            self.dismiss({"action": "pause", "ship_symbol": self.ship_symbol})
        elif btn_id == "btn-resume":
            self.dismiss({"action": "resume", "ship_symbol": self.ship_symbol})

    def _submit_attach(self) -> None:
        error_label = self.query_one("#proc-error", Static)
        target = self._selected_target_path()
        if not target:
            error_label.update("Select a procedure or enter a .py file path to attach.")
            return
        if not target.endswith(".py"):
            error_label.update("Procedure script must be a .py file.")
            return
        error_label.update("")
        self.dismiss(
            {
                "action": "attach",
                "ship_symbol": self.ship_symbol,
                "path": target,
            }
        )
