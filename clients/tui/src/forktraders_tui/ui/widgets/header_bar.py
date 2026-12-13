"""Top CRT status header bar for ForkTraders TUI."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rich.text import Text
from textual.widgets import Static

if TYPE_CHECKING:
    from forktraders_tui.store import StateStore


def _system_from_waypoint(waypoint_symbol: str) -> str:
    parts = waypoint_symbol.split("-")
    if len(parts) >= 2:
        return f"{parts[0]}-{parts[1]}"
    return waypoint_symbol


class HeaderBar(Static):
    """Single-line CRT header showing deck title, agent, credits, system, and SIO state."""

    DEFAULT_CSS = """
    HeaderBar {
        dock: top;
        height: 1;
        width: 100%;
    }
    """

    def __init__(self, *, id: str | None = "header-bar") -> None:
        super().__init__("", id=id)
        self._agent: dict[str, Any] = {}
        self._system_symbol: str = "---"
        self._sio_connected: bool = False

    def on_mount(self) -> None:
        self._render_bar()

    def update_state(
        self,
        agent: dict[str, Any] | None = None,
        *,
        system_symbol: str | None = None,
        sio_connected: bool = False,
    ) -> None:
        """Update header telemetry fields and re-render."""
        self._agent = dict(agent) if isinstance(agent, dict) else {}
        if system_symbol:
            self._system_symbol = system_symbol
        else:
            hq = self._agent.get("headquarters")
            self._system_symbol = _system_from_waypoint(hq) if isinstance(hq, str) and hq else "---"
        self._sio_connected = sio_connected
        self._render_bar()

    def update_from_store(
        self,
        store: StateStore,
        *,
        sio_connected: bool | None = None,
    ) -> None:
        """Convenience updater pulling agent, active system, and Socket.IO status from `StateStore`."""
        active_sys: str | None = None
        if store.selected_ship_symbol and store.selected_ship_symbol in store.ships:
            ship = store.ships[store.selected_ship_symbol]
            raw_sys = ship.get("nav", {}).get("systemSymbol")
            if isinstance(raw_sys, str) and raw_sys:
                active_sys = raw_sys
        connected = (
            sio_connected
            if sio_connected is not None
            else bool(store.socket_client and store.socket_client.connected)
        )
        self.update_state(store.agent, system_symbol=active_sys, sio_connected=connected)

    def _render_bar(self) -> None:
        agent_sym = str(self._agent.get("symbol") or "---")
        credits_raw = self._agent.get("credits")
        if isinstance(credits_raw, int | float):
            credits_str = f"{int(credits_raw):,} CR"
        else:
            credits_str = "--- CR"

        line = Text()
        line.append("FORKTRADERS // CRT-DECK", style="bold #39ff9c")
        line.append("  │  ", style="#1f3b2f")
        line.append("AGENT ", style="#5e8f79")
        line.append(agent_sym, style="bold #40e0d0")
        line.append("  │  ", style="#1f3b2f")
        line.append("CREDITS ", style="#5e8f79")
        line.append(credits_str, style="bold #ffb000")
        line.append("  │  ", style="#1f3b2f")
        line.append("SYS ", style="#5e8f79")
        line.append(self._system_symbol, style="bold #40e0d0")
        line.append("  │  ", style="#1f3b2f")
        if self._sio_connected:
            line.append("SIO ● LIVE", style="bold #39ff9c")
        else:
            line.append("SIO ○ OFFLINE", style="bold #ffb000")

        self.update(line)
