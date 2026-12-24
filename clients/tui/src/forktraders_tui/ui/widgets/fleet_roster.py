"""Left-pane FleetRoster widget showing ships, status, live ETA/CD bars, and AUTO/MAN badge."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import math
from typing import TYPE_CHECKING, Any

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import ListItem, ListView, Static

if TYPE_CHECKING:
    from forktraders_tui.procedures.protocol import ProcedureRunner
    from forktraders_tui.store import StateStore

HINT_LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _progress_bar(remaining: int, total: int, width: int = 8) -> str:
    if total <= 0:
        filled = 0
    else:
        elapsed = max(0, total - remaining)
        ratio = min(1.0, max(0.0, elapsed / total))
        filled = round(ratio * width)
    return "█" * filled + "░" * (width - filled)


def _short_waypoint(waypoint_symbol: str) -> str:
    parts = waypoint_symbol.split("-")
    if len(parts) >= 3:
        return parts[-1]
    return waypoint_symbol or "---"


def _format_ship_entry(
    ship: dict[str, Any],
    *,
    transit_sec: int = 0,
    cooldown_sec: int = 0,
    auto_status: tuple[str | None, str, bool] | None = None,
    hint: str | None = None,
    hint_active: bool = False,
) -> Text:
    symbol = str(ship.get("symbol") or "UNKNOWN")
    nav = ship.get("nav", {}) if isinstance(ship.get("nav"), dict) else {}
    status_raw = str(nav.get("status") or "UNKNOWN")
    waypoint = str(nav.get("waypointSymbol") or "---")

    fuel = ship.get("fuel", {}) if isinstance(ship.get("fuel"), dict) else {}
    fuel_cur = fuel.get("current", 0)
    fuel_cap = fuel.get("capacity", 0)

    cargo = ship.get("cargo", {}) if isinstance(ship.get("cargo"), dict) else {}
    cargo_cur = cargo.get("units", 0)
    cargo_cap = cargo.get("capacity", 0)

    status_map = {
        "IN_ORBIT": ("ORBIT", "#39ff9c"),
        "DOCKED": ("DOCK", "#40e0d0"),
        "IN_TRANSIT": ("TRANSIT", "#ffb000"),
    }
    status_label, status_color = status_map.get(status_raw, (status_raw[:7], "#c6f5de"))

    proc_name, state_label, is_active = auto_status if auto_status else (None, "MANUAL", False)
    if is_active:
        mode_badge, mode_color = "[AUTO]", "bold #ffb000"
    elif proc_name and state_label.startswith("PAUSED"):
        mode_badge, mode_color = "[PAUS]", "#ffb000"
    else:
        mode_badge, mode_color = "[MAN]", "#5e8f79"

    text = Text()
    # Line 1: Fixed 2-char hint prefix + Symbol + [MAN]/[AUTO]
    if hint:
        hint_style = "bold #ffb000" if hint_active else "#4a7360"
        text.append(f"{hint} ", style=hint_style)
    else:
        text.append("  ")
    text.append(symbol, style="bold #39ff9c")
    text.append(" ")
    text.append(mode_badge, style=mode_color)
    text.append("\n")

    # Line 2: Status + waypoint
    text.append(f"{status_label:<7}", style=f"bold {status_color}")
    text.append(" ", style="#5e8f79")
    text.append(_short_waypoint(waypoint), style="#40e0d0")
    text.append("\n")

    # Line 3: Fuel / Cargo
    fuel_style = "#ff4d4d" if (fuel_cap and fuel_cur <= fuel_cap * 0.15) else "#c6f5de"
    text.append(f"F:{fuel_cur}/{fuel_cap}", style=fuel_style)
    text.append("  ", style="#5e8f79")
    text.append(f"C:{cargo_cur}/{cargo_cap}", style="#c6f5de")

    # Optional Line 4: Live ETA or Cooldown bar
    if status_raw == "IN_TRANSIT" and transit_sec > 0:
        route = nav.get("route", {}) if isinstance(nav.get("route"), dict) else {}
        dep_dt = _parse_iso(route.get("departureTime"))
        arr_dt = _parse_iso(route.get("arrival"))
        total_sec = int((arr_dt - dep_dt).total_seconds()) if dep_dt and arr_dt else transit_sec
        bar = _progress_bar(transit_sec, max(total_sec, transit_sec))
        text.append("\n")
        text.append(f"ETA [{bar}] {transit_sec}s", style="bold #ffb000")
    elif cooldown_sec > 0:
        cooldown = ship.get("cooldown", {}) if isinstance(ship.get("cooldown"), dict) else {}
        total_cd = cooldown.get("totalSeconds")
        total_sec = int(total_cd) if isinstance(total_cd, int | float) and total_cd > 0 else cooldown_sec
        bar = _progress_bar(cooldown_sec, max(total_sec, cooldown_sec))
        text.append("\n")
        text.append(f"CD  [{bar}] {cooldown_sec}s", style="#ffb000")

    return text


class ShipRosterItem(ListItem):
    """Single ship row inside `FleetRoster`."""

    def __init__(self, ship_symbol: str, renderable: Text) -> None:
        self._label = Static(renderable, classes="roster-item-label")
        super().__init__(self._label)
        self.ship_symbol = ship_symbol

    def set_content(self, renderable: Text) -> None:
        self._label.update(renderable)


class FleetRoster(Vertical):
    """Always-visible left pane listing fleet ships with selection and live telemetry."""

    class ShipSelected(Message):
        """Posted when the user selects a ship in the fleet roster."""

        def __init__(self, ship_symbol: str) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol

    def __init__(
        self,
        *,
        id: str | None = "fleet-roster",
        page_size: int | None = None,
    ) -> None:
        super().__init__(id=id)
        self._ships: dict[str, dict[str, Any]] = {}
        self._ship_order: list[str] = []
        self._visible_ship_order: list[str] = []
        self._transit_map: dict[str, int] = {}
        self._cooldown_map: dict[str, int] = {}
        self._auto_map: dict[str, tuple[str | None, str, bool]] = {}
        self._selected_symbol: str | None = None
        self._page_size: int | None = page_size
        self._page: int = 0
        self._hints: dict[str, str] = {}
        self._syncing: bool = False

    def compose(self) -> ComposeResult:
        yield Static("FLEET ROSTER", id="fleet-header", classes="panel-header")
        yield ListView(id="fleet-list")

    def _effective_page_size(self) -> int:
        if self._page_size is not None and self._page_size > 0:
            return self._page_size
        if self.is_mounted:
            height = self.query_one("#fleet-list", ListView).size.height
            if height > 4:
                return max(6, height // 4)
        return 6

    def _total_pages(self) -> int:
        page_size = self._effective_page_size()
        return max(1, math.ceil(len(self._ship_order) / page_size))

    def next_page(self) -> tuple[int, int]:
        """Advance to the next fleet roster page (wrapping to page 1)."""
        total_pages = self._total_pages()
        self._page = (self._page + 1) % total_pages
        if self.is_mounted:
            self._render_fleet()
        return (self._page + 1, total_pages)

    def set_hints(
        self,
        hints: dict[str, str] | None = None,
        *,
        predicate: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, str]:
        """Assign or apply global a..z hints across all pages and return `{letter: ship_symbol}`."""
        if hints is not None:
            self._hints = {
                sym: letter for sym, letter in hints.items() if sym in self._ships
            }
        else:
            assigned: dict[str, str] = {}
            for idx, sym in enumerate(self._ship_order):
                if idx >= len(HINT_LETTERS):
                    break
                ship = self._ships.get(sym)
                if ship is None:
                    continue
                if predicate is not None and not predicate(ship):
                    continue
                assigned[sym] = HINT_LETTERS[idx]
            self._hints = assigned

        if self.is_mounted:
            self._render_fleet()

        return {letter: sym for sym, letter in self._hints.items()}

    def clear_hints(self) -> None:
        """Remove all active fleet roster hint badges."""
        if not self._hints:
            return
        self._hints = {}
        if self.is_mounted:
            self._render_fleet()

    def update_fleet(
        self,
        ships: dict[str, dict[str, Any]],
        *,
        selected_symbol: str | None = None,
        transit_seconds: dict[str, int] | None = None,
        cooldown_seconds: dict[str, int] | None = None,
        auto_statuses: dict[str, tuple[str | None, str, bool]] | None = None,
    ) -> None:
        """Refresh the ship list in-place while preserving selection and focus."""
        self._ships = dict(ships)
        self._ship_order = list(ships.keys())
        self._transit_map = dict(transit_seconds or {})
        self._cooldown_map = dict(cooldown_seconds or {})
        self._auto_map = dict(auto_statuses or {})
        self._selected_symbol = selected_symbol

        if not self.is_mounted:
            return
        self._render_fleet()

    def _render_fleet(self) -> None:
        page_size = self._effective_page_size()
        total_pages = max(1, math.ceil(len(self._ship_order) / page_size))
        self._page = min(self._page, total_pages - 1)
        start = self._page * page_size
        visible_symbols = self._ship_order[start : start + page_size]

        header = self.query_one("#fleet-header", Static)
        header_text = (
            f"FLEET ROSTER ({self._page + 1}/{total_pages})"
            if total_pages > 1
            else "FLEET ROSTER"
        )
        header.update(header_text)

        list_view = self.query_one("#fleet-list", ListView)
        selected_symbol = self._selected_symbol
        permanent_letters = {
            sym: HINT_LETTERS[idx]
            for idx, sym in enumerate(self._ship_order)
            if idx < len(HINT_LETTERS)
        }

        self._syncing = True
        try:
            with list_view.prevent(ListView.Highlighted, ListView.Selected):
                if visible_symbols != self._visible_ship_order:
                    self._visible_ship_order = visible_symbols
                    list_view.clear()
                    for sym in visible_symbols:
                        active_hint = self._hints.get(sym)
                        renderable = _format_ship_entry(
                            self._ships[sym],
                            transit_sec=self._transit_map.get(sym, 0),
                            cooldown_sec=self._cooldown_map.get(sym, 0),
                            auto_status=self._auto_map.get(sym),
                            hint=active_hint or permanent_letters.get(sym),
                            hint_active=active_hint is not None,
                        )
                        item = ShipRosterItem(sym, renderable)
                        if sym == selected_symbol:
                            item.add_class("-selected")
                        list_view.append(item)
                else:
                    for item in list_view.children:
                        if not isinstance(item, ShipRosterItem):
                            continue
                        sym = item.ship_symbol
                        if sym not in self._ships:
                            continue
                        active_hint = self._hints.get(sym)
                        renderable = _format_ship_entry(
                            self._ships[sym],
                            transit_sec=self._transit_map.get(sym, 0),
                            cooldown_sec=self._cooldown_map.get(sym, 0),
                            auto_status=self._auto_map.get(sym),
                            hint=active_hint or permanent_letters.get(sym),
                            hint_active=active_hint is not None,
                        )
                        item.set_content(renderable)
                        item.set_class(sym == selected_symbol, "-selected")

                if selected_symbol and selected_symbol in visible_symbols:
                    target_idx = visible_symbols.index(selected_symbol)
                    if list_view.index != target_idx:
                        list_view.index = target_idx
        finally:
            self._syncing = False

    def update_from_store(
        self,
        store: StateStore,
        procedure_runner: ProcedureRunner | None = None,
    ) -> None:
        """Convenience updater pulling ships, timers, and procedure statuses from `StateStore`."""
        transit = {
            sym: store.remaining_transit_seconds(sym) for sym in store.ships
        }
        cooldown = {
            sym: store.remaining_cooldown_seconds(sym) for sym in store.ships
        }
        auto_statuses = (
            {sym: procedure_runner.status_for(sym) for sym in store.ships}
            if procedure_runner is not None
            else {}
        )
        self.update_fleet(
            store.ships,
            selected_symbol=store.selected_ship_symbol,
            transit_seconds=transit,
            cooldown_seconds=cooldown,
            auto_statuses=auto_statuses,
        )

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        if self._syncing:
            return
        if isinstance(event.item, ShipRosterItem):
            self._emit_selection(event.item.ship_symbol)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if self._syncing:
            return
        if isinstance(event.item, ShipRosterItem):
            self._emit_selection(event.item.ship_symbol)

    def _emit_selection(self, ship_symbol: str) -> None:
        if ship_symbol == self._selected_symbol:
            return
        self._selected_symbol = ship_symbol
        list_view = self.query_one("#fleet-list", ListView)
        for item in list_view.children:
            if isinstance(item, ShipRosterItem):
                item.set_class(item.ship_symbol == ship_symbol, "-selected")
        self.post_message(self.ShipSelected(ship_symbol))
