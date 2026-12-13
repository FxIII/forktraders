"""Market & Cargo view widget for ForkTraders TUI."""

from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, DataTable, Static


class MarketView(Vertical):
    """Displays selected ship cargo inventory and current waypoint market prices."""

    BINDINGS = [
        Binding("t", "transfer", "Transfer", show=False),
        Binding("j", "jettison", "Jettison", show=False),
        Binding("r", "refuel", "Refuel", show=False),
        Binding("b", "buy", "Buy", show=False),
        Binding("v", "sell", "Sell", show=False),
    ]

    DEFAULT_CSS = """
    MarketView {
        height: 1fr;
        padding: 0 1;
        background: #090d0c;
        color: #39ff9c;
    }

    MarketView .section-panel {
        height: 1fr;
        background: #0f1714;
        border: tall #1f3b2f;
        padding: 0 1;
        margin-bottom: 1;
    }

    MarketView .section-title {
        text-style: bold;
        color: #39ff9c;
        height: 1;
    }

    MarketView #market-fog-notice {
        color: #ffb000;
        height: auto;
        margin-bottom: 1;
    }

    MarketView #market-fog-notice.hidden {
        display: none;
    }

    MarketView DataTable {
        height: 1fr;
        background: #090d0c;
    }

    MarketView .action-bar {
        height: auto;
        padding-top: 1;
    }

    MarketView .action-bar Button {
        margin-right: 1;
        min-width: 14;
    }
    """

    class BuyRequested(Message):
        """User requested buying a trade good from the current market."""

        def __init__(
            self,
            ship_symbol: str,
            trade_symbol: str,
            max_units: int | None = None,
        ) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol
            self.trade_symbol = trade_symbol
            self.max_units = max_units

    class SellRequested(Message):
        """User requested selling a cargo good at the current market."""

        def __init__(
            self,
            ship_symbol: str,
            trade_symbol: str,
            max_units: int,
        ) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol
            self.trade_symbol = trade_symbol
            self.max_units = max_units

    class TransferRequested(Message):
        """User requested transferring cargo to another ship at the same waypoint."""

        def __init__(
            self,
            ship_symbol: str,
            trade_symbol: str,
            max_units: int,
        ) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol
            self.trade_symbol = trade_symbol
            self.max_units = max_units

    class JettisonRequested(Message):
        """User requested jettisoning cargo from the selected ship."""

        def __init__(
            self,
            ship_symbol: str,
            trade_symbol: str,
            max_units: int,
        ) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol
            self.trade_symbol = trade_symbol
            self.max_units = max_units

    class RefuelRequested(Message):
        """User requested refueling the selected ship."""

        def __init__(self, ship_symbol: str) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol

    def __init__(
        self,
        *,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._ship: dict[str, Any] | None = None
        self._market: dict[str, Any] | None = None
        self._waypoint_symbol: str | None = None
        self._has_ship_present: bool | None = None
        self._cargo_items: list[dict[str, Any]] = []
        self._market_goods: list[dict[str, Any]] = []
        self._live_market: bool = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="section-panel", id="cargo-panel"):
            yield Static("SHIP CARGO // NO SHIP SELECTED", classes="section-title", id="cargo-header")
            yield DataTable(id="cargo-table", cursor_type="row")
            with Horizontal(classes="action-bar", id="cargo-actions"):
                yield Button("[T] Transfer", id="btn-transfer", disabled=True)
                yield Button("[J] Jettison", id="btn-jettison", variant="error", disabled=True)
                yield Button("[R] Refuel", id="btn-refuel", variant="warning", disabled=True)

        with Vertical(classes="section-panel", id="market-panel"):
            yield Static("WAYPOINT MARKET // NONE", classes="section-title", id="market-header")
            yield Static("", id="market-fog-notice", classes="hidden")
            yield DataTable(id="market-table", cursor_type="row")
            with Horizontal(classes="action-bar", id="market-actions"):
                yield Button("[B] Buy", id="btn-buy", variant="success", disabled=True)
                yield Button("[V] Sell", id="btn-sell", variant="primary", disabled=True)

    def on_mount(self) -> None:
        cargo_table = self.query_one("#cargo-table", DataTable)
        cargo_table.add_columns("SYMBOL", "UNITS", "NAME")

        market_table = self.query_one("#market-table", DataTable)
        market_table.add_columns("SYMBOL", "KIND", "SUPPLY", "VOL", "BUY (CR)", "SELL (CR)")

        self._render_state()

    def update(
        self,
        ship: dict[str, Any] | None,
        market: dict[str, Any] | None,
        *,
        waypoint_symbol: str | None = None,
        has_ship_present: bool | None = None,
    ) -> None:
        """Refresh cargo and market tables from current ship and waypoint market data."""
        self._ship = ship
        self._market = market
        self._waypoint_symbol = waypoint_symbol
        self._has_ship_present = has_ship_present
        if self.is_mounted:
            self._render_state()

    def _render_state(self) -> None:
        ship = self._ship
        market = self._market

        cargo_header = self.query_one("#cargo-header", Static)
        cargo_table = self.query_one("#cargo-table", DataTable)
        market_header = self.query_one("#market-header", Static)
        fog_notice = self.query_one("#market-fog-notice", Static)
        market_table = self.query_one("#market-table", DataTable)

        # --- Ship Cargo ---
        cargo_table.clear()
        self._cargo_items = []
        ship_sym = ""
        ship_wp = ""
        ship_status = ""
        cargo_free = 0

        if ship:
            ship_sym = str(ship.get("symbol") or "")
            nav = ship.get("nav", {}) if isinstance(ship.get("nav"), dict) else {}
            ship_wp = str(nav.get("waypointSymbol") or "-")
            ship_status = str(nav.get("status") or "-")
            cargo = ship.get("cargo", {}) if isinstance(ship.get("cargo"), dict) else {}
            units = int(cargo.get("units") or 0)
            capacity = int(cargo.get("capacity") or 0)
            cargo_free = max(0, capacity - units)
            fuel = ship.get("fuel", {}) if isinstance(ship.get("fuel"), dict) else {}
            fuel_cur = int(fuel.get("current") or 0)
            fuel_cap = int(fuel.get("capacity") or 0)

            cargo_header.update(
                f"SHIP CARGO // {ship_sym} @ {ship_wp} [{ship_status}] "
                f"CARGO {units}/{capacity}  FUEL {fuel_cur}/{fuel_cap}"
            )
            inventory = cargo.get("inventory", [])
            if isinstance(inventory, list):
                for item in inventory:
                    if not isinstance(item, dict):
                        continue
                    sym = str(item.get("symbol") or "")
                    if not sym:
                        continue
                    self._cargo_items.append(item)
                    cargo_table.add_row(
                        sym,
                        str(item.get("units", 0)),
                        str(item.get("name") or sym),
                        key=sym,
                    )
        else:
            cargo_header.update("SHIP CARGO // NO SHIP SELECTED")

        # --- Waypoint Market ---
        market_table.clear()
        self._market_goods = []
        wp_label = (
            self._waypoint_symbol
            or (str(market.get("symbol")) if isinstance(market, dict) and market.get("symbol") else "")
            or ship_wp
            or "NONE"
        )

        trade_goods = (
            market.get("tradeGoods")
            if isinstance(market, dict) and isinstance(market.get("tradeGoods"), list)
            else None
        )
        ship_at_market = bool(ship and ship_wp and wp_label and ship_wp == wp_label)
        if self._has_ship_present is not None:
            present = self._has_ship_present
        else:
            present = bool(trade_goods) or ship_at_market

        self._live_market = bool(present and trade_goods)

        if market is None:
            market_header.update(f"WAYPOINT MARKET // {wp_label} [NO MARKET DATA]")
            fog_notice.update(
                f"FOG OF WAR: No market telemetry available for {wp_label}. "
                "Move a ship to a MARKETPLACE waypoint to inspect live prices."
            )
            fog_notice.remove_class("hidden")
        elif not present or not trade_goods:
            market_header.update(f"WAYPOINT MARKET // {wp_label} [FOG OF WAR]")
            fog_notice.update(
                f"FOG OF WAR: No ship present at {wp_label} — live purchase/sell prices "
                "and trade volume are unavailable. Showing listed exports/imports/exchange only."
            )
            fog_notice.remove_class("hidden")
            for kind, field_name in (
                ("EXPORT", "exports"),
                ("IMPORT", "imports"),
                ("EXCHANGE", "exchange"),
            ):
                entries = market.get(field_name, [])
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    sym = str(entry.get("symbol") or "")
                    if not sym:
                        continue
                    self._market_goods.append({"symbol": sym, "type": kind})
                    market_table.add_row(sym, kind, "-", "-", "N/A", "N/A", key=f"{kind}:{sym}")
        else:
            market_header.update(f"WAYPOINT MARKET // {wp_label} [LIVE]")
            fog_notice.update("")
            fog_notice.add_class("hidden")
            for good in trade_goods:
                if not isinstance(good, dict):
                    continue
                sym = str(good.get("symbol") or "")
                if not sym:
                    continue
                self._market_goods.append(good)
                market_table.add_row(
                    sym,
                    str(good.get("type") or "-"),
                    str(good.get("supply") or "-"),
                    str(good.get("tradeVolume") or "-"),
                    f"{int(good.get('purchasePrice', 0)):,}",
                    f"{int(good.get('sellPrice', 0)):,}",
                    key=sym,
                )

        # --- Button Enablement ---
        has_cargo = bool(ship and self._cargo_items)
        is_docked = bool(ship and ship_status == "DOCKED")
        can_trade = bool(is_docked and self._live_market and ship_at_market)

        self.query_one("#btn-transfer", Button).disabled = not has_cargo
        self.query_one("#btn-jettison", Button).disabled = not has_cargo
        self.query_one("#btn-refuel", Button).disabled = not is_docked
        self.query_one("#btn-buy", Button).disabled = not (
            can_trade and bool(self._market_goods) and cargo_free > 0
        )
        self.query_one("#btn-sell", Button).disabled = not (can_trade and has_cargo)

    def _selected_cargo_item(self) -> dict[str, Any] | None:
        if not self._cargo_items:
            return None
        table = self.query_one("#cargo-table", DataTable)
        idx = table.cursor_row
        if 0 <= idx < len(self._cargo_items):
            return self._cargo_items[idx]
        return self._cargo_items[0]

    def _selected_market_good(self) -> dict[str, Any] | None:
        if not self._market_goods:
            return None
        table = self.query_one("#market-table", DataTable)
        idx = table.cursor_row
        if 0 <= idx < len(self._market_goods):
            return self._market_goods[idx]
        return self._market_goods[0]

    def _cargo_units_for(self, trade_symbol: str) -> int:
        for item in self._cargo_items:
            if item.get("symbol") == trade_symbol:
                return int(item.get("units") or 0)
        return 0

    def action_transfer(self) -> None:
        if not self._ship:
            return
        item = self._selected_cargo_item()
        if not item:
            return
        units = int(item.get("units") or 0)
        if units <= 0:
            return
        self.post_message(
            self.TransferRequested(
                ship_symbol=str(self._ship["symbol"]),
                trade_symbol=str(item["symbol"]),
                max_units=units,
            )
        )

    def action_jettison(self) -> None:
        if not self._ship:
            return
        item = self._selected_cargo_item()
        if not item:
            return
        units = int(item.get("units") or 0)
        if units <= 0:
            return
        self.post_message(
            self.JettisonRequested(
                ship_symbol=str(self._ship["symbol"]),
                trade_symbol=str(item["symbol"]),
                max_units=units,
            )
        )

    def action_refuel(self) -> None:
        if not self._ship:
            return
        if self._ship.get("nav", {}).get("status") != "DOCKED":
            return
        self.post_message(self.RefuelRequested(ship_symbol=str(self._ship["symbol"])))

    def action_buy(self) -> None:
        if not self._ship or not self._live_market:
            return
        if self._ship.get("nav", {}).get("status") != "DOCKED":
            return
        good = self._selected_market_good()
        if not good:
            return
        cargo = self._ship.get("cargo", {})
        free = max(0, int(cargo.get("capacity") or 0) - int(cargo.get("units") or 0))
        trade_vol = good.get("tradeVolume")
        max_units: int | None = free if free > 0 else None
        if isinstance(trade_vol, int) and trade_vol > 0 and max_units is not None:
            max_units = min(max_units, trade_vol)
        self.post_message(
            self.BuyRequested(
                ship_symbol=str(self._ship["symbol"]),
                trade_symbol=str(good["symbol"]),
                max_units=max_units,
            )
        )

    def action_sell(self) -> None:
        if not self._ship or not self._live_market:
            return
        if self._ship.get("nav", {}).get("status") != "DOCKED":
            return
        # Prefer selected cargo item; fall back to selected market good if carried in cargo
        item = self._selected_cargo_item()
        if item and int(item.get("units") or 0) > 0:
            self.post_message(
                self.SellRequested(
                    ship_symbol=str(self._ship["symbol"]),
                    trade_symbol=str(item["symbol"]),
                    max_units=int(item["units"]),
                )
            )
            return
        good = self._selected_market_good()
        if good:
            sym = str(good["symbol"])
            units = self._cargo_units_for(sym)
            if units > 0:
                self.post_message(
                    self.SellRequested(
                        ship_symbol=str(self._ship["symbol"]),
                        trade_symbol=sym,
                        max_units=units,
                    )
                )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-transfer":
            self.action_transfer()
        elif btn_id == "btn-jettison":
            self.action_jettison()
        elif btn_id == "btn-refuel":
            self.action_refuel()
        elif btn_id == "btn-buy":
            self.action_buy()
        elif btn_id == "btn-sell":
            self.action_sell()
