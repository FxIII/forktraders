"""Market & Cargo view widget for ForkTraders TUI."""

from __future__ import annotations

from collections.abc import Callable
import math
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, DataTable, Static

from forktraders_tui.ui.widgets.paged_table import PagedDataTable, apply_page_boundary

HINT_LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _hint_cell(letter: str | None, *, active: bool = False) -> Text:
    if letter:
        style = "bold #ffb000" if active else "#4a7360"
        return Text(f"{letter} ", style=style)
    return Text("  ")


def _with_page(title: str, page: int, total_pages: int) -> str:
    return f"{title} ({page + 1}/{total_pages})" if total_pages > 1 else title


def _short_wp(sym: str) -> str:
    return sym.rsplit("-", 1)[-1] if "-" in sym else sym


class MarketView(Vertical):
    """Displays selected ship cargo inventory and current waypoint market prices."""

    BINDINGS = [
        Binding("t", "transfer", "Transfer", show=False),
        Binding("j", "jettison", "Jettison", show=False),
        Binding("b", "buy", "Buy", show=False),
        Binding("s", "sell", "Sell", show=False),
    ]

    DEFAULT_CSS = """
    MarketView {
        height: 1fr;
        padding: 0;
        background: #090d0c;
        color: #39ff9c;
    }

    MarketView .section-panel {
        height: 1fr;
        background: #0f1714;
        border: solid #1f3b2f;
        padding: 0 1;
        margin-bottom: 0;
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
        page_size: int | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._ship: dict[str, Any] | None = None
        self._market: dict[str, Any] | None = None
        self._waypoint_symbol: str | None = None
        self._has_ship_present: bool | None = None
        self._distance_units: int | None = None
        self._has_trade_goods: bool = False
        self._known_markets: dict[str, dict[str, Any]] = {}
        self._system_waypoints: list[dict[str, Any]] = []
        self._cargo_items: list[dict[str, Any]] = []
        self._visible_cargo_items: list[dict[str, Any]] = []
        self._market_goods: list[dict[str, Any]] = []
        self._market_keys: list[str] = []
        self._visible_market_goods: list[dict[str, Any]] = []
        self._live_market: bool = False
        self._page_size: int | None = page_size
        self._cargo_page: int = 0
        self._market_page: int = 0
        self._cargo_hints: dict[str, str] = {}
        self._market_hints: dict[str, str] = {}
        self._active_hint_target: str | None = None

    def compose(self) -> ComposeResult:
        with Vertical(classes="section-panel", id="cargo-panel"):
            yield Static("SHIP CARGO // NO SHIP SELECTED", classes="section-title", id="cargo-header")
            yield PagedDataTable(id="cargo-table", cursor_type="row")
            with Horizontal(classes="action-bar", id="cargo-actions"):
                yield Button("[b u #ffb000]S[/]ell", id="btn-sell", variant="primary", disabled=True)
                yield Button("[b u #ffb000]T[/]ransfer", id="btn-transfer", disabled=True)
                yield Button("[b u #ffb000]J[/]ettison", id="btn-jettison", variant="error", disabled=True)

        with Vertical(classes="section-panel", id="market-panel"):
            yield Static("WAYPOINT MARKET // NONE", classes="section-title", id="market-header")
            yield Static("", id="market-fog-notice", classes="hidden")
            yield PagedDataTable(id="market-table", cursor_type="row")
            with Horizontal(classes="action-bar", id="market-actions"):
                yield Button("[b u #ffb000]B[/]uy", id="btn-buy", variant="success", disabled=True)

    def on_mount(self) -> None:
        cargo_table = self.query_one("#cargo-table", DataTable)
        cargo_table.add_column("", width=2, key="_hint")
        cargo_table.add_columns("SYMBOL", "UNITS", "NAME", "BUYERS")

        market_table = self.query_one("#market-table", DataTable)
        market_table.add_column("", width=2, key="_hint")
        market_table.add_columns("SYMBOL", "KIND", "SUPPLY", "VOL", "BUY (CR)", "SELL (CR)")

        self._render_state()

    def _effective_page_size(self, table_id: str, default: int = 8) -> int:
        if self._page_size is not None and self._page_size > 0:
            return self._page_size
        if self.is_mounted:
            height = self.query_one(table_id, DataTable).size.height
            if height > 3:
                return max(4, height - 2)
        return default

    def _total_pages(self, target: str) -> int:
        if target == "cargo":
            page_size = self._effective_page_size("#cargo-table")
            return max(1, math.ceil(len(self._cargo_items) / page_size))
        page_size = self._effective_page_size("#market-table")
        return max(1, math.ceil(len(self._market_goods) / page_size))

    def _resolve_page_target(self, target: str | None = None) -> str:
        resolved = target if target in ("cargo", "market") else None
        if resolved is None and self._active_hint_target in ("cargo", "market"):
            resolved = self._active_hint_target
        if resolved is None and self.is_mounted:
            if self.query_one("#cargo-table", DataTable).has_focus:
                resolved = "cargo"
            elif self.query_one("#market-table", DataTable).has_focus:
                resolved = "market"
        if resolved is None:
            if self._total_pages("market") > 1:
                resolved = "market"
            elif self._total_pages("cargo") > 1:
                resolved = "cargo"
            else:
                resolved = "market"
        return resolved

    def _step_page(self, delta: int, target: str | None = None) -> tuple[int, int]:
        resolved = self._resolve_page_target(target)
        total_pages = self._total_pages(resolved)
        if resolved == "cargo":
            self._cargo_page = (self._cargo_page + delta) % total_pages
            current = self._cargo_page + 1
        else:
            self._market_page = (self._market_page + delta) % total_pages
            current = self._market_page + 1

        if self.is_mounted:
            self._render_state()
        return (current, total_pages)

    def next_page(self, target: str | None = None) -> tuple[int, int]:
        """Advance to the next page for `'cargo'` or `'market'` (wrapping to page 1)."""
        return self._step_page(1, target)

    def prev_page(self, target: str | None = None) -> tuple[int, int]:
        """Go to the previous page for `'cargo'` or `'market'` (wrapping to the last page)."""
        return self._step_page(-1, target)

    def on_paged_data_table_page_boundary(self, event: PagedDataTable.PageBoundary) -> None:
        table_targets = {"cargo-table": "cargo", "market-table": "market"}
        target = table_targets.get(event.table.id or "")
        if target is None:
            return
        apply_page_boundary(
            event,
            self._total_pages(target),
            lambda delta: self._step_page(delta, target),
        )

    def set_hints(
        self,
        target: str = "market",
        hints: dict[str, str] | None = None,
        *,
        predicate: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Assign or apply global a..z hints across all pages for `'cargo'` or `'market'`."""
        self._cargo_hints = {}
        self._market_hints = {}
        self._active_hint_target = target
        result: dict[str, dict[str, Any]] = {}

        if target == "cargo":
            if hints is not None:
                for item in self._cargo_items:
                    sym = str(item.get("symbol") or "")
                    letter = hints.get(sym)
                    if letter:
                        self._cargo_hints[sym] = letter
                        result[letter] = item
            else:
                for idx, item in enumerate(self._cargo_items):
                    if idx >= len(HINT_LETTERS):
                        break
                    if predicate is not None and not predicate(item):
                        continue
                    sym = str(item.get("symbol") or "")
                    if not sym:
                        continue
                    letter = HINT_LETTERS[idx]
                    self._cargo_hints[sym] = letter
                    result[letter] = item
        else:
            if hints is not None:
                for key, good in zip(self._market_keys, self._market_goods):
                    sym = str(good.get("symbol") or "")
                    letter = hints.get(key) or hints.get(sym)
                    if letter:
                        self._market_hints[key] = letter
                        result[letter] = good
            else:
                for idx, (key, good) in enumerate(zip(self._market_keys, self._market_goods)):
                    if idx >= len(HINT_LETTERS):
                        break
                    if predicate is not None and not predicate(good):
                        continue
                    letter = HINT_LETTERS[idx]
                    self._market_hints[key] = letter
                    result[letter] = good

        if self.is_mounted:
            self._render_state()
        return result

    def clear_hints(self) -> None:
        """Remove all active hint badges from cargo and market tables."""
        if not self._cargo_hints and not self._market_hints and self._active_hint_target is None:
            return
        self._cargo_hints = {}
        self._market_hints = {}
        self._active_hint_target = None
        if self.is_mounted:
            self._render_state()

    def update(
        self,
        ship: dict[str, Any] | None,
        market: dict[str, Any] | None,
        *,
        waypoint_symbol: str | None = None,
        has_ship_present: bool | None = None,
        distance_units: int | None = None,
        known_markets: dict[str, dict[str, Any]] | None = None,
        system_waypoints: list[dict[str, Any]] | None = None,
    ) -> None:
        """Refresh cargo and market tables from current ship and waypoint market data."""
        self._ship = ship
        self._market = market
        self._waypoint_symbol = waypoint_symbol
        self._has_ship_present = has_ship_present
        self._distance_units = distance_units
        if known_markets is not None:
            self._known_markets = known_markets
        if system_waypoints is not None:
            self._system_waypoints = system_waypoints
        self._sync_data()
        if self.is_mounted:
            self._render_state()

    def _sync_data(self) -> None:
        ship = self._ship
        market = self._market

        self._cargo_items = []
        ship_wp = ""
        if ship:
            nav = ship.get("nav", {}) if isinstance(ship.get("nav"), dict) else {}
            ship_wp = str(nav.get("waypointSymbol") or "-")
            cargo = ship.get("cargo", {}) if isinstance(ship.get("cargo"), dict) else {}
            inventory = cargo.get("inventory", [])
            if isinstance(inventory, list):
                for item in inventory:
                    if not isinstance(item, dict):
                        continue
                    sym = str(item.get("symbol") or "")
                    if not sym:
                        continue
                    self._cargo_items.append(item)

        self._market_goods = []
        self._market_keys = []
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
        self._has_trade_goods = bool(trade_goods)
        self._live_market = bool(present and trade_goods)

        if market is None:
            return
        if not trade_goods:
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
                    self._market_keys.append(f"{kind}:{sym}")
        else:
            for good in trade_goods:
                if not isinstance(good, dict):
                    continue
                sym = str(good.get("symbol") or "")
                if not sym:
                    continue
                self._market_goods.append(good)
                self._market_keys.append(sym)

    def _render_state(self) -> None:
        self._sync_data()
        ship = self._ship
        market = self._market

        cargo_header = self.query_one("#cargo-header", Static)
        cargo_table = self.query_one("#cargo-table", DataTable)
        market_header = self.query_one("#market-header", Static)
        fog_notice = self.query_one("#market-fog-notice", Static)
        market_table = self.query_one("#market-table", DataTable)

        # --- Ship Cargo ---
        cargo_page_size = self._effective_page_size("#cargo-table")
        cargo_total_pages = max(1, math.ceil(len(self._cargo_items) / cargo_page_size))
        self._cargo_page = min(self._cargo_page, cargo_total_pages - 1)
        c_start = self._cargo_page * cargo_page_size
        self._visible_cargo_items = self._cargo_items[c_start : c_start + cargo_page_size]

        prev_cargo_row = cargo_table.cursor_row if cargo_table.row_count > 0 else 0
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

            base_cargo_title = (
                f"SHIP CARGO // {ship_sym} @ {ship_wp} [{ship_status}] "
                f"CARGO {units}/{capacity}  FUEL {fuel_cur}/{fuel_cap}"
            )
            cargo_header.update(_with_page(base_cargo_title, self._cargo_page, cargo_total_pages))
        else:
            cargo_header.update("SHIP CARGO // NO SHIP SELECTED")

        permanent_cargo = {
            str(item.get("symbol") or ""): HINT_LETTERS[idx]
            for idx, item in enumerate(self._cargo_items)
            if idx < len(HINT_LETTERS) and item.get("symbol")
        }
        with cargo_table.prevent(DataTable.RowHighlighted, DataTable.RowSelected):
            cargo_table.clear()
            for item in self._visible_cargo_items:
                sym = str(item.get("symbol") or "")
                active_hint = self._cargo_hints.get(sym)
                cargo_table.add_row(
                    _hint_cell(
                        active_hint or permanent_cargo.get(sym),
                        active=active_hint is not None,
                    ),
                    sym,
                    str(item.get("units", 0)),
                    str(item.get("name") or sym),
                    self._buyers_for_good(sym, ship_wp),
                    key=sym,
                )
            if cargo_table.row_count > 0:
                cargo_table.move_cursor(row=min(prev_cargo_row, cargo_table.row_count - 1))

        # --- Waypoint Market ---
        market_page_size = self._effective_page_size("#market-table")
        market_total_pages = max(1, math.ceil(len(self._market_goods) / market_page_size))
        self._market_page = min(self._market_page, market_total_pages - 1)
        m_start = self._market_page * market_page_size
        self._visible_market_goods = self._market_goods[m_start : m_start + market_page_size]
        visible_market_keys = self._market_keys[m_start : m_start + market_page_size]

        prev_market_row = market_table.cursor_row if market_table.row_count > 0 else 0
        wp_label = (
            self._waypoint_symbol
            or (str(market.get("symbol")) if isinstance(market, dict) and market.get("symbol") else "")
            or ship_wp
            or "NONE"
        )
        ship_at_market = bool(ship and ship_wp and wp_label and ship_wp == wp_label)

        permanent_market = {
            key: HINT_LETTERS[idx]
            for idx, key in enumerate(self._market_keys)
            if idx < len(HINT_LETTERS)
        }
        dist_note = (
            f" · {self._distance_units}u"
            if (self._distance_units is not None and not ship_at_market)
            else ""
        )

        with market_table.prevent(DataTable.RowHighlighted, DataTable.RowSelected):
            market_table.clear()
            if market is None:
                market_header.update(f"WAYPOINT MARKET // {wp_label}{dist_note}")
                fog_notice.update(
                    f"FOG OF WAR: No market telemetry available for {wp_label}. "
                    "Move a ship to a MARKETPLACE waypoint to inspect live prices."
                )
                fog_notice.remove_class("hidden")
            elif not self._has_trade_goods:
                market_header.update(
                    _with_page(
                        f"WAYPOINT MARKET // {wp_label}{dist_note}",
                        self._market_page,
                        market_total_pages,
                    )
                )
                fog_notice.update(
                    f"FOG OF WAR: No ship present at {wp_label} — live purchase/sell prices "
                    "and trade volume are unavailable. Showing listed exports/imports/exchange only."
                )
                fog_notice.remove_class("hidden")
                for key, good in zip(visible_market_keys, self._visible_market_goods):
                    sym = str(good.get("symbol") or "")
                    kind = str(good.get("type") or "-")
                    active_hint = self._market_hints.get(key)
                    market_table.add_row(
                        _hint_cell(
                            active_hint or permanent_market.get(key),
                            active=active_hint is not None,
                        ),
                        sym,
                        kind,
                        "-",
                        "-",
                        "N/A",
                        "N/A",
                        key=key,
                    )
            else:
                badge = "LIVE" if self._live_market else f"CACHED{dist_note}"
                market_header.update(
                    _with_page(
                        f"WAYPOINT MARKET // {wp_label} [{badge}]",
                        self._market_page,
                        market_total_pages,
                    )
                )
                fog_notice.update("")
                fog_notice.add_class("hidden")
                for key, good in zip(visible_market_keys, self._visible_market_goods):
                    sym = str(good.get("symbol") or "")
                    active_hint = self._market_hints.get(key)
                    market_table.add_row(
                        _hint_cell(
                            active_hint or permanent_market.get(key),
                            active=active_hint is not None,
                        ),
                        sym,
                        str(good.get("type") or "-"),
                        str(good.get("supply") or "-"),
                        str(good.get("tradeVolume") or "-"),
                        f"{int(good.get('purchasePrice', 0)):,}",
                        f"{int(good.get('sellPrice', 0)):,}",
                        key=key,
                    )
            if market_table.row_count > 0:
                market_table.move_cursor(row=min(prev_market_row, market_table.row_count - 1))

        # --- Button Enablement ---
        has_cargo = bool(ship and self._cargo_items)
        is_docked = bool(ship and ship_status == "DOCKED")
        can_trade = bool(is_docked and self._live_market and ship_at_market)

        self.query_one("#btn-transfer", Button).disabled = not has_cargo
        self.query_one("#btn-jettison", Button).disabled = not has_cargo
        self.query_one("#btn-buy", Button).disabled = not (
            can_trade and bool(self._market_goods) and cargo_free > 0
        )
        self.query_one("#btn-sell", Button).disabled = not (can_trade and has_cargo)

    def _buyers_for_good(self, good_symbol: str, ship_wp: str) -> str:
        if not good_symbol or not self._known_markets:
            return "-"
        wp_by_sym = {
            str(w.get("symbol") or ""): w
            for w in self._system_waypoints
            if isinstance(w, dict) and w.get("symbol")
        }
        origin = wp_by_sym.get(ship_wp)
        sys_prefix = (
            f"{ship_wp.split('-')[0]}-{ship_wp.split('-')[1]}-"
            if ship_wp.count("-") >= 2
            else ""
        )

        matches: list[tuple[float, str, int | None]] = []
        for m_wp, market in self._known_markets.items():
            if not isinstance(market, dict):
                continue
            if sys_prefix and not m_wp.startswith(sys_prefix):
                continue
            buys = any(
                isinstance(e, dict) and e.get("symbol") == good_symbol
                for field in ("imports", "exchange")
                for e in market.get(field, [])
            )
            if not buys:
                buys = any(
                    isinstance(g, dict)
                    and g.get("symbol") == good_symbol
                    and str(g.get("type") or "") in ("IMPORT", "EXCHANGE")
                    for g in market.get("tradeGoods", [])
                )
            if not buys:
                continue
            target_wp = wp_by_sym.get(m_wp)
            if origin is not None and target_wp is not None:
                dist = round(
                    math.hypot(
                        float(target_wp.get("x", 0)) - float(origin.get("x", 0)),
                        float(target_wp.get("y", 0)) - float(origin.get("y", 0)),
                    )
                )
                matches.append((float(dist), m_wp, dist))
            else:
                matches.append((float("inf"), m_wp, None))

        if not matches:
            return "-"
        matches.sort(key=lambda entry: (entry[0], entry[1]))
        parts = [
            f"{_short_wp(m_wp)}({dist})" if dist is not None else _short_wp(m_wp)
            for _, m_wp, dist in matches[:5]
        ]
        extra = len(matches) - 5
        return ", ".join(parts) + (f" +{extra}" if extra > 0 else "")

    def _selected_cargo_item(self) -> dict[str, Any] | None:
        if not self._cargo_items:
            return None
        table = self.query_one("#cargo-table", DataTable)
        idx = table.cursor_row
        if 0 <= idx < len(self._visible_cargo_items):
            return self._visible_cargo_items[idx]
        if self._visible_cargo_items:
            return self._visible_cargo_items[0]
        return self._cargo_items[0]

    def _selected_market_good(self) -> dict[str, Any] | None:
        if not self._market_goods:
            return None
        table = self.query_one("#market-table", DataTable)
        idx = table.cursor_row
        if 0 <= idx < len(self._visible_market_goods):
            return self._visible_market_goods[idx]
        if self._visible_market_goods:
            return self._visible_market_goods[0]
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
