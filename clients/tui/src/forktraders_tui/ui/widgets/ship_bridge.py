"""ShipBridge widget: ship telemetry strip, contextual command buttons, and AUTO status."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, Static

if TYPE_CHECKING:
    from forktraders_tui.procedures.protocol import ProcedureRunner
    from forktraders_tui.store import StateStore

_COMMANDS_ROW_1: tuple[tuple[str, str], ...] = (
    ("orbit", "[b u #ffb000]O[/]rbit"),
    ("dock", "[b u #ffb000]D[/]ock"),
    ("navigate", "[b u #ffb000]N[/]av"),
    ("mode", "[b u #ffb000]M[/]ode"),
    ("extract", "[b u #ffb000]E[/]xtract"),
    ("survey", "Surve[b u #ffb000]y[/]"),
    ("siphon", "Si[b u #ffb000]p[/]hon"),
)

_COMMANDS_ROW_2: tuple[tuple[str, str], ...] = (
    ("refuel", "[b u #ffb000]R[/]efuel"),
    ("chart", "[b u #ffb000]C[/]hart"),
    ("scan", "Scan \\[[b u #ffb000]x[/]]"),
    ("warp", "[b u #ffb000]W[/]arp"),
    ("jump", "Jump \\[[b u #ffb000]z[/]]"),
    ("procedure", "Proc \\[[b u #ffb000]a[/]]"),
)


def _condition_pct(component: Any) -> str:
    if not isinstance(component, dict):
        return "--"
    cond = component.get("condition")
    if isinstance(cond, int | float):
        if cond <= 1.0:
            return f"{int(round(cond * 100))}%"
        return f"{int(round(cond))}%"
    return "--"


def _short_wp(symbol: str | None) -> str:
    if not symbol:
        return "---"
    parts = symbol.split("-")
    return parts[-1] if len(parts) >= 3 else symbol


class ShipBridge(Vertical):
    """Telemetry strip and contextual command bar for the active ship."""

    class CommandRequested(Message):
        """Posted when an operator clicks a bridge command button."""

        def __init__(
            self,
            command: str,
            ship_symbol: str,
            target_waypoint: str | None = None,
        ) -> None:
            super().__init__()
            self.command = command
            self.ship_symbol = ship_symbol
            self.target_waypoint = target_waypoint

    def __init__(self, *, id: str | None = "ship-bridge") -> None:
        super().__init__(id=id)
        self._ship: dict[str, Any] | None = None
        self._selected_waypoint: str | None = None
        self._transit_seconds: int = 0
        self._cooldown_seconds: int = 0
        self._procedure_status: tuple[str | None, str, bool] = (None, "MANUAL", False)

    def compose(self) -> ComposeResult:
        yield Static("SHIP BRIDGE // NO SHIP SELECTED", id="bridge-telemetry")
        with Horizontal(id="bridge-commands-row-1"):
            for cmd, label in _COMMANDS_ROW_1:
                yield Button(label, id=f"cmd-{cmd}", classes="cmd-btn")
        with Horizontal(id="bridge-commands-row-2"):
            for cmd, label in _COMMANDS_ROW_2:
                yield Button(label, id=f"cmd-{cmd}", classes="cmd-btn")

    def on_mount(self) -> None:
        self._refresh_view()

    def update_bridge(
        self,
        ship: dict[str, Any] | None,
        *,
        selected_waypoint: str | None = None,
        transit_seconds: int = 0,
        cooldown_seconds: int = 0,
        procedure_status: tuple[str | None, str, bool] | None = None,
    ) -> None:
        """Update bridge telemetry, AUTO status, and contextual command states."""
        self._ship = ship
        self._selected_waypoint = selected_waypoint
        self._transit_seconds = max(0, transit_seconds)
        self._cooldown_seconds = max(0, cooldown_seconds)
        self._procedure_status = (
            procedure_status if procedure_status is not None else (None, "MANUAL", False)
        )
        if self.is_mounted:
            self._refresh_view()

    def update_from_store(
        self,
        store: StateStore,
        procedure_runner: ProcedureRunner | None = None,
    ) -> None:
        """Convenience updater pulling the selected ship and timers from `StateStore`."""
        sym = store.selected_ship_symbol
        ship = store.ships.get(sym) if sym else None
        transit = store.remaining_transit_seconds(sym) if sym else 0
        cooldown = store.remaining_cooldown_seconds(sym) if sym else 0
        proc_status = (
            procedure_runner.status_for(sym)
            if sym and procedure_runner is not None
            else (None, "MANUAL", False)
        )
        self.update_bridge(
            ship,
            selected_waypoint=store.selected_waypoint_symbol,
            transit_seconds=transit,
            cooldown_seconds=cooldown,
            procedure_status=proc_status,
        )

    def _refresh_view(self) -> None:
        telemetry = self.query_one("#bridge-telemetry", Static)
        if not self._ship:
            telemetry.update(Text("SHIP BRIDGE // NO SHIP SELECTED", style="#5e8f79"))
            for cmd, _ in _COMMANDS_ROW_1 + _COMMANDS_ROW_2:
                self.query_one(f"#cmd-{cmd}", Button).disabled = True
            return

        ship = self._ship
        symbol = str(ship.get("symbol") or "---")
        reg = ship.get("registration", {}) if isinstance(ship.get("registration"), dict) else {}
        role = str(reg.get("role") or "")
        nav = ship.get("nav", {}) if isinstance(ship.get("nav"), dict) else {}
        status = str(nav.get("status") or "UNKNOWN")
        waypoint = str(nav.get("waypointSymbol") or "---")
        flight_mode = str(nav.get("flightMode") or "CRUISE")

        fuel = ship.get("fuel", {}) if isinstance(ship.get("fuel"), dict) else {}
        fuel_cur = fuel.get("current", 0)
        fuel_cap = fuel.get("capacity", 0)

        cargo = ship.get("cargo", {}) if isinstance(ship.get("cargo"), dict) else {}
        cargo_cur = cargo.get("units", 0)
        cargo_cap = cargo.get("capacity", 0)

        f_cond = _condition_pct(ship.get("frame"))
        r_cond = _condition_pct(ship.get("reactor"))
        e_cond = _condition_pct(ship.get("engine"))

        proc_name, state_label, is_active = self._procedure_status
        if proc_name:
            auto_text = f"{proc_name}: {state_label}"
            auto_style = "bold #ffb000" if is_active else "#ffb000"
        else:
            auto_text = "MANUAL"
            auto_style = "#5e8f79"

        status_color = {
            "IN_ORBIT": "#39ff9c",
            "DOCKED": "#40e0d0",
            "IN_TRANSIT": "#ffb000",
        }.get(status, "#c6f5de")

        text = Text()
        text.append(f"{symbol}", style="bold #39ff9c")
        if role:
            text.append(f" ({role})", style="#5e8f79")
        text.append("  │  ", style="#1f3b2f")
        text.append(status, style=f"bold {status_color}")
        text.append(" @ ", style="#5e8f79")
        text.append(waypoint, style="bold #40e0d0")
        text.append("  │  MODE ", style="#5e8f79")
        text.append(flight_mode, style="bold #39ff9c")
        text.append("  │  AUTO: [", style="#5e8f79")
        text.append(auto_text, style=auto_style)
        text.append("]\n", style="#5e8f79")

        text.append("FUEL ", style="#5e8f79")
        text.append(
            f"{fuel_cur}/{fuel_cap}",
            style="#ff4d4d" if (fuel_cap and fuel_cur <= fuel_cap * 0.15) else "#39ff9c",
        )
        text.append("  │  CARGO ", style="#5e8f79")
        text.append(f"{cargo_cur}/{cargo_cap}", style="#c6f5de")
        text.append("  │  F/R/E ", style="#5e8f79")
        text.append(f"{f_cond}/{r_cond}/{e_cond}", style="#c6f5de")
        text.append("  │  CDWN ", style="#5e8f79")
        text.append(
            f"{self._cooldown_seconds}s",
            style="bold #ffb000" if self._cooldown_seconds > 0 else "#39ff9c",
        )
        if status == "IN_TRANSIT":
            text.append("  │  ETA ", style="#5e8f79")
            text.append(f"{self._transit_seconds}s", style="bold #ffb000")

        telemetry.update(text)

        # Update Nav button label with selected target waypoint
        nav_btn = self.query_one("#cmd-navigate", Button)
        if self._selected_waypoint and self._selected_waypoint != waypoint:
            nav_btn.label = f"[N] Nav->{_short_wp(self._selected_waypoint)}"
        else:
            nav_btn.label = "[N] Nav"

        in_orbit = status == "IN_ORBIT"
        docked = status == "DOCKED"
        in_transit = status == "IN_TRANSIT"
        cooldown_ready = self._cooldown_seconds == 0

        enabled_map: dict[str, bool] = {
            "orbit": docked,
            "dock": in_orbit,
            "navigate": in_orbit and bool(self._selected_waypoint and self._selected_waypoint != waypoint),
            "mode": True,
            "extract": in_orbit and cooldown_ready,
            "survey": in_orbit and cooldown_ready,
            "siphon": in_orbit and cooldown_ready,
            "refuel": docked,
            "chart": in_orbit,
            "scan": in_orbit and cooldown_ready,
            "warp": in_orbit,
            "jump": in_orbit and cooldown_ready,
            "procedure": not in_transit or True,
        }

        for cmd, is_enabled in enabled_map.items():
            btn = self.query_one(f"#cmd-{cmd}", Button)
            btn.disabled = not is_enabled

        proc_btn = self.query_one("#cmd-procedure", Button)
        proc_btn.set_class(is_active, "-auto-active")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if not self._ship:
            return
        btn_id = event.button.id or ""
        if not btn_id.startswith("cmd-"):
            return
        command = btn_id.removeprefix("cmd-")
        ship_symbol = str(self._ship.get("symbol") or "")
        if not ship_symbol:
            return
        self.post_message(
            self.CommandRequested(
                command=command,
                ship_symbol=ship_symbol,
                target_waypoint=self._selected_waypoint,
            )
        )
