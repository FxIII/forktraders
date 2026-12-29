"""[5] AUTO tab widget: live YamlFSM state, active UI transitions, context & logs."""

from __future__ import annotations

import json
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, DataTable, Static

from forktraders_tui.procedures.fsm import YamlFSM


class AutoView(Vertical):
    """Dynamic automation inspector and controller for the selected ship."""

    class TriggerTransition(Message):
        """Posted when the user triggers a `YamlFSM` UI transition."""

        def __init__(self, event_name: str) -> None:
            self.event_name = event_name
            super().__init__()

    class AttachRequested(Message):
        """Posted when the user clicks Attach/Switch."""

    class EditRequested(Message):
        """Posted when the user clicks Edit."""

    class DetachRequested(Message):
        """Posted when the user clicks Detach."""

    class StudioRequested(Message):
        """Posted when the user clicks Studio to open the web FSM editor."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._last_actions_sig: tuple[tuple[str, str, str], ...] = ()

    def compose(self) -> ComposeResult:
        yield Static("[5] AUTO // NO SHIP SELECTED", id="auto-header", classes="panel-header", markup=False)
        yield Static("", id="auto-states", markup=True)
        yield Horizontal(id="auto-ui-buttons")
        with Horizontal(id="auto-actions-bar"):
            yield Button("[b u #ffb000]A[/]ttach", id="btn-auto-attach", classes="auto-btn")
            yield Button("[b u #ffb000]E[/]dit", id="btn-auto-edit", classes="auto-btn")
            yield Button("[b u #ffb000]D[/]etach", id="btn-auto-detach", classes="auto-btn")
        with Horizontal(id="auto-split"):
            with Vertical(id="auto-ctx-pane"):
                yield Static("CONTEXT (self.ctx)", classes="panel-header", markup=False)
                yield DataTable(id="auto-ctx-table", cursor_type="none")
            with Vertical(id="auto-history-pane"):
                yield Static("TRANSITIONS & LOGS", classes="panel-header", markup=False)
                yield Static("", id="auto-history", markup=False)
                yield Static("", id="auto-log", markup=False)

    def on_mount(self) -> None:
        table = self.query_one("#auto-ctx-table", DataTable)
        table.add_columns("KEY", "VALUE")
        table.can_focus = False
        for btn in self.query("Button"):
            btn.can_focus = False

    def clear_hints(self) -> None:
        """Uniformity hook for app-level chord clearing."""

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id == "btn-auto-attach":
            self.post_message(self.AttachRequested())
        elif btn_id == "btn-auto-edit":
            self.post_message(self.EditRequested())
        elif btn_id == "btn-auto-studio":
            self.post_message(self.StudioRequested())
        elif btn_id == "btn-auto-detach":
            self.post_message(self.DetachRequested())
        elif btn_id.startswith("btn-fsm-"):
            event_name = str(
                getattr(event.button, "data_event_name", "") or btn_id.removeprefix("btn-fsm-")
            )
            if event_name:
                self.post_message(self.TriggerTransition(event_name))

    def update(
        self,
        ship: dict[str, Any] | None,
        procedure: Any | None,
        *,
        paused: bool = False,
        logs: list[tuple[str, str, str]] | None = None,
    ) -> None:
        header = self.query_one("#auto-header", Static)
        states_bar = self.query_one("#auto-states", Static)
        ctx_table = self.query_one("#auto-ctx-table", DataTable)
        history_view = self.query_one("#auto-history", Static)
        log_view = self.query_one("#auto-log", Static)

        if not ship:
            header.update("[5] AUTO // NO SHIP SELECTED")
            states_bar.update("[#4a7360]Select a ship from the fleet roster.[/#4a7360]")
            self._sync_action_buttons([])
            ctx_table.clear()
            history_view.update("")
            log_view.update("")
            return

        ship_sym = str(ship.get("symbol") or "?")
        if procedure is None or getattr(procedure, "passive", False):
            header.update(f"[5] AUTO // {ship_sym} // MANUAL")
            states_bar.update("[#4a7360]Press [a] to attach a procedure or open the editor.[/#4a7360]")
            self._sync_action_buttons([])
            ctx_table.clear()
            snap_fn = getattr(procedure, "context_snapshot", None) if procedure is not None else None
            snap = snap_fn() if callable(snap_fn) else {}
            if snap:
                for k, v in snap.items():
                    ctx_table.add_row(str(k), _format_ctx_value(v))
            else:
                ctx_table.add_row("-", "(empty)")
            history_view.update("Manual control (no active automation).")
            log_lines = [
                f"{ts} [{lvl}] {msg}" for ts, lvl, msg in (logs or [])[-12:]
            ]
            log_view.update("\n".join(log_lines) if log_lines else "")
            return

        proc_name = str(getattr(procedure, "name", "procedure"))
        state_label = str(getattr(procedure, "state_label", "ACTIVE"))
        pause_tag = " [PAUSED]" if paused else ""
        header.update(f"[5] AUTO // {ship_sym} // {proc_name} // {state_label}{pause_tag}")

        if isinstance(procedure, YamlFSM):
            parts: list[str] = []
            for st in procedure.all_states():
                if st == procedure.current:
                    parts.append(f"[bold #33ff66]● {st.upper()}[/bold #33ff66]")
                else:
                    parts.append(f"[#4a7360]○ {st}[/#4a7360]")
            if procedure.last_error:
                parts.append(f"[bold #ff4444]ERR: {procedure.last_error}[/bold #ff4444]")
            states_bar.update("  ->  ".join(parts))

            actions = procedure.ui_transitions()
            self._sync_action_buttons(
                [(a.event, a.key, a.label, a.to) for a in actions]
            )

            ctx_table.clear()
            snap = procedure.context_snapshot()
            if snap:
                for k, v in snap.items():
                    ctx_table.add_row(str(k), _format_ctx_value(v))
            else:
                ctx_table.add_row("-", "(empty)")

            hist_lines = [
                f"{entry.timestamp.strftime('%H:%M:%S')}  {entry.from_state} -> {entry.to_state}  [{entry.event}]"
                for entry in reversed(list(procedure.history)[-10:])
            ]
            history_view.update("\n".join(hist_lines) if hist_lines else "(no transitions yet)")
        else:
            states_bar.update(f"[#ffb000]Legacy procedure state: {state_label}[/#ffb000]")
            self._sync_action_buttons([])
            ctx_table.clear()
            history_view.update("(legacy procedure — no FSM graph)")

        log_lines = [
            f"{ts} [{lvl}] {msg}" for ts, lvl, msg in (logs or [])[-12:]
        ]
        log_view.update("\n".join(log_lines) if log_lines else "(no logs yet)")

    def _sync_action_buttons(
        self, actions: list[tuple[str, str, str, str | None]]
    ) -> None:
        sig = tuple((ev, key, label) for ev, key, label, _to in actions)
        if sig == self._last_actions_sig:
            return
        self._last_actions_sig = sig
        container = self.query_one("#auto-ui-buttons", Horizontal)
        existing_by_ev: dict[str, Button] = {}
        for child in list(container.children):
            if isinstance(child, Button):
                ev_attr = str(getattr(child, "data_event_name", "") or "")
                if ev_attr:
                    existing_by_ev[ev_attr] = child
        desired_events = {ev for ev, _key, _label, _to in actions}
        for ev_name, btn in list(existing_by_ev.items()):
            if ev_name not in desired_events:
                btn.remove()
        for event_name, key, label, _to_state in actions:
            text = _format_hotkey_label(label, key)
            existing = existing_by_ev.get(event_name)
            if existing is not None:
                existing.label = text
                continue
            btn = Button(
                text,
                id=f"btn-fsm-{event_name}",
                classes="auto-btn auto-fsm-btn",
            )
            btn.can_focus = False
            setattr(btn, "data_event_name", event_name)
            container.mount(btn)


def _format_hotkey_label(label: str, key: str) -> Text:
    """Highlight `key` inline inside `label` (or append `[key]`), matching ShipBridge style."""
    if not key:
        return Text(label)
    idx = label.lower().find(key.lower())
    if idx != -1:
        t = Text()
        if idx > 0:
            t.append(label[:idx])
        t.append(label[idx], style="bold underline #ffb000")
        if idx + 1 < len(label):
            t.append(label[idx + 1 :])
        return t
    t = Text(label)
    t.append(" [")
    t.append(key, style="bold underline #ffb000")
    t.append("]")
    return t


def _format_ctx_value(value: Any) -> str:
    if isinstance(value, list):
        if len(value) > 4:
            return f"[{len(value)} items]"
        return ", ".join(str(x) for x in value) if value else "[]"
    if isinstance(value, dict):
        return json.dumps(
            value,
            default=lambda v: getattr(v, "__name__", None) or str(v),
        )[:48]
    return str(value)
