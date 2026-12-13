"""Bottom CommsLog widget for API, Socket.IO, and procedure events."""

from __future__ import annotations

from datetime import UTC, datetime

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import RichLog, Static

from forktraders_tui.events import (
    AgentUpdated,
    ApiErrorEvent,
    ContractUpdated,
    CooldownReady,
    LogMessage,
    MarketUpdated,
    ProcedureStateChanged,
    ShipArrived,
    ShipUpdated,
    ShipyardUpdated,
    SocketDeparture,
    TuiEvent,
)

_LEVEL_COLORS: dict[str, str] = {
    "INFO": "#39ff9c",
    "OK": "#39ff9c",
    "WARN": "#ffb000",
    "WARNING": "#ffb000",
    "ERROR": "#ff4d4d",
    "SIO": "#40e0d0",
    "PROC": "#ffb000",
}


class CommsLog(Vertical):
    """Chronological CRT comms log displaying API, Socket.IO, and procedure activity."""

    def __init__(self, *, max_lines: int = 500, id: str | None = "comms-log") -> None:
        super().__init__(id=id)
        self._max_lines = max_lines
        self._pending: list[Text] = []

    def compose(self) -> ComposeResult:
        yield Static("COMMS LOG", classes="panel-header")
        yield RichLog(
            id="comms-log-view",
            max_lines=self._max_lines,
            highlight=False,
            markup=False,
            wrap=True,
            auto_scroll=True,
        )

    def on_mount(self) -> None:
        if self._pending:
            log_widget = self.query_one("#comms-log-view", RichLog)
            for item in self._pending:
                log_widget.write(item)
            self._pending.clear()

    def append_entry(
        self,
        message: str,
        *,
        level: str = "INFO",
        source: str = "SYSTEM",
        timestamp: datetime | None = None,
    ) -> None:
        """Append a formatted timestamped entry to the comms log."""
        ts = timestamp if timestamp is not None else datetime.now(UTC)
        ts_str = ts.strftime("%H:%M:%S")
        lvl = level.upper()
        level_color = _LEVEL_COLORS.get(lvl, "#c6f5de")

        line = Text()
        line.append(f"[{ts_str}] ", style="#5e8f79")
        line.append(f"[{source}] ", style="bold #40e0d0")
        line.append(message, style=level_color)

        if self.is_mounted:
            self.query_one("#comms-log-view", RichLog).write(line)
        else:
            self._pending.append(line)

    def append_event(self, event: TuiEvent) -> None:
        """Format and append a `TuiEvent` to the comms log."""
        ts = getattr(event, "timestamp", None)

        if isinstance(event, LogMessage):
            self.append_entry(
                event.message,
                level=event.level,
                source=event.source,
                timestamp=ts,
            )
        elif isinstance(event, ApiErrorEvent):
            code_part = f" (code {event.code})" if event.code is not None else ""
            src = event.ship_symbol or "API"
            self.append_entry(
                f"ERROR {event.status_code}{code_part}: {event.message}",
                level="ERROR",
                source=src,
                timestamp=ts,
            )
        elif isinstance(event, ShipArrived):
            wp = event.waypoint_symbol or "destination"
            self.append_entry(
                f"Arrived at {wp}",
                level="INFO",
                source=event.ship_symbol,
                timestamp=ts,
            )
        elif isinstance(event, CooldownReady):
            self.append_entry(
                "Reactor cooldown ready",
                level="INFO",
                source=event.ship_symbol,
                timestamp=ts,
            )
        elif isinstance(event, SocketDeparture):
            ship_sym = (
                event.payload.get("shipSymbol")
                or event.payload.get("symbol")
                or "UNKNOWN"
            )
            dest = (
                event.payload.get("destinationSymbol")
                or event.payload.get("destination", {}).get("symbol")
                if isinstance(event.payload.get("destination"), dict)
                else event.payload.get("destinationSymbol")
            )
            detail = f" -> {dest}" if dest else ""
            self.append_entry(
                f"Departure in {event.system_symbol}: {ship_sym}{detail}",
                level="SIO",
                source="SIO",
                timestamp=ts,
            )
        elif isinstance(event, ProcedureStateChanged):
            proc = event.procedure_name or "MANUAL"
            state = event.state_label
            lvl = "ERROR" if state.startswith("ERROR") else "PROC"
            self.append_entry(
                f"{proc} -> {state}",
                level=lvl,
                source=f"AUTO:{event.ship_symbol}",
                timestamp=ts,
            )
        elif isinstance(event, MarketUpdated):
            self.append_entry(
                f"Market updated for {event.waypoint_symbol}",
                level="INFO",
                source="MARKET",
                timestamp=ts,
            )
        elif isinstance(event, ShipyardUpdated):
            self.append_entry(
                f"Shipyard updated for {event.waypoint_symbol}",
                level="INFO",
                source="SHIPYARD",
                timestamp=ts,
            )
        elif isinstance(event, ContractUpdated):
            self.append_entry(
                f"Contract {event.contract_id[:8]} updated",
                level="INFO",
                source="CONTRACT",
                timestamp=ts,
            )
        elif isinstance(event, (ShipUpdated, AgentUpdated)):
            # High-frequency state updates are intentionally not spammed into comms log.
            return

    def clear_log(self) -> None:
        """Clear all visible lines from the comms log."""
        self._pending.clear()
        if self.is_mounted:
            self.query_one("#comms-log-view", RichLog).clear()
