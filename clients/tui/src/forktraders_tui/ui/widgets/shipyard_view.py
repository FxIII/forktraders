"""Shipyard & Ship Outfitting view widget for ForkTraders TUI."""

from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, DataTable, Input, Static


class ShipyardView(Vertical):
    """Displays shipyard listings, repair/scrap quotes & actions, and modules/mounts."""

    BINDINGS = [
        Binding("b", "buy_ship", "Buy Ship", show=False),
        Binding("r", "repair", "Repair", show=False),
        Binding("x", "scrap", "Scrap", show=False),
    ]

    DEFAULT_CSS = """
    ShipyardView {
        height: 1fr;
        padding: 0 1;
        background: #090d0c;
        color: #39ff9c;
    }

    ShipyardView .section-panel {
        background: #0f1714;
        border: solid #1f3b2f;
        padding: 0 1;
        margin-bottom: 0;
    }

    ShipyardView #shipyard-catalog-panel {
        height: 1fr;
    }

    ShipyardView #shipyard-service-panel {
        height: auto;
    }

    ShipyardView #shipyard-outfit-row {
        height: 1fr;
    }

    ShipyardView #modules-panel {
        width: 1fr;
        height: 1fr;
        margin-right: 1;
    }

    ShipyardView #mounts-panel {
        width: 1fr;
        height: 1fr;
    }

    ShipyardView .section-title {
        text-style: bold;
        color: #39ff9c;
        height: 1;
    }

    ShipyardView #shipyard-notice {
        color: #ffb000;
        height: auto;
    }

    ShipyardView #shipyard-notice.hidden {
        display: none;
    }

    ShipyardView #shipyard-quotes {
        color: #40e0d0;
        height: 1;
        margin-bottom: 0;
    }

    ShipyardView DataTable {
        height: 1fr;
        min-height: 3;
        background: #090d0c;
    }

    ShipyardView .action-bar {
        height: 1;
        margin-top: 1;
        padding-top: 0;
    }

    ShipyardView .action-bar Button {
        margin-right: 1;
        height: 1;
        border: none;
    }

    ShipyardView .outfit-input {
        width: 1fr;
        height: 1;
        background: #090d0c;
        border: none;
        padding: 0 1;
        color: #39ff9c;
        margin-right: 1;
    }
    """

    class BuyShipRequested(Message):
        """User requested purchasing a ship type from the current shipyard."""

        def __init__(
            self,
            ship_type: str,
            waypoint_symbol: str,
            price: int | None = None,
        ) -> None:
            super().__init__()
            self.ship_type = ship_type
            self.waypoint_symbol = waypoint_symbol
            self.price = price

    class RepairQuoteRequested(Message):
        """User requested fetching a repair quote for the selected ship."""

        def __init__(self, ship_symbol: str) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol

    class RepairShipRequested(Message):
        """User requested repairing the selected ship."""

        def __init__(self, ship_symbol: str) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol

    class ScrapQuoteRequested(Message):
        """User requested fetching a scrap quote for the selected ship."""

        def __init__(self, ship_symbol: str) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol

    class ScrapShipRequested(Message):
        """User requested scrapping the selected ship."""

        def __init__(self, ship_symbol: str) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol

    class InstallModuleRequested(Message):
        """User requested installing a module on the selected ship."""

        def __init__(self, ship_symbol: str, module_symbol: str) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol
            self.module_symbol = module_symbol

    class RemoveModuleRequested(Message):
        """User requested removing an installed module from the selected ship."""

        def __init__(self, ship_symbol: str, module_symbol: str) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol
            self.module_symbol = module_symbol

    class InstallMountRequested(Message):
        """User requested installing a mount on the selected ship."""

        def __init__(self, ship_symbol: str, mount_symbol: str) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol
            self.mount_symbol = mount_symbol

    class RemoveMountRequested(Message):
        """User requested removing an installed mount from the selected ship."""

        def __init__(self, ship_symbol: str, mount_symbol: str) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol
            self.mount_symbol = mount_symbol

    def __init__(
        self,
        *,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._ship: dict[str, Any] | None = None
        self._shipyard: dict[str, Any] | None = None
        self._waypoint_symbol: str | None = None
        self._repair_quote: dict[str, Any] | None = None
        self._scrap_quote: dict[str, Any] | None = None
        self._catalog_ships: list[dict[str, Any]] = []
        self._modules: list[dict[str, Any]] = []
        self._mounts: list[dict[str, Any]] = []
        self._live_shipyard: bool = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="section-panel", id="shipyard-catalog-panel"):
            yield Static("SHIPYARD CATALOG // NONE", classes="section-title", id="shipyard-header")
            yield Static("", id="shipyard-notice", classes="hidden")
            yield DataTable(id="shipyard-ships-table", cursor_type="row")
            with Horizontal(classes="action-bar", id="shipyard-catalog-actions"):
                yield Button("[B] Buy Ship", id="btn-buy-ship", variant="success", disabled=True)

        with Vertical(classes="section-panel", id="shipyard-service-panel"):
            yield Static("REPAIR & SCRAP // NO SHIP SELECTED", classes="section-title", id="service-header")
            yield Static("Select a docked ship at a shipyard to inspect quotes.", id="shipyard-quotes")
            with Horizontal(classes="action-bar", id="shipyard-service-actions"):
                yield Button("Repair Quote", id="btn-repair-quote", disabled=True)
                yield Button("[R] Repair", id="btn-repair", variant="warning", disabled=True)
                yield Button("Scrap Quote", id="btn-scrap-quote", disabled=True)
                yield Button("[X] Scrap", id="btn-scrap", variant="error", disabled=True)

        with Horizontal(id="shipyard-outfit-row"):
            with Vertical(classes="section-panel", id="modules-panel"):
                yield Static("INSTALLED MODULES", classes="section-title", id="modules-header")
                yield DataTable(id="modules-table", cursor_type="row")
                with Horizontal(classes="action-bar", id="modules-actions"):
                    yield Input(
                        placeholder="MODULE_* symbol",
                        classes="outfit-input",
                        id="module-install-input",
                    )
                    yield Button("+ Install", id="btn-install-module", variant="success", disabled=True)
                    yield Button("- Remove", id="btn-remove-module", variant="error", disabled=True)

            with Vertical(classes="section-panel", id="mounts-panel"):
                yield Static("INSTALLED MOUNTS", classes="section-title", id="mounts-header")
                yield DataTable(id="mounts-table", cursor_type="row")
                with Horizontal(classes="action-bar", id="mounts-actions"):
                    yield Input(
                        placeholder="MOUNT_* symbol",
                        classes="outfit-input",
                        id="mount-install-input",
                    )
                    yield Button("+ Install", id="btn-install-mount", variant="success", disabled=True)
                    yield Button("- Remove", id="btn-remove-mount", variant="error", disabled=True)

    def on_mount(self) -> None:
        ships_table = self.query_one("#shipyard-ships-table", DataTable)
        ships_table.add_columns("TYPE", "NAME", "PRICE (CR)", "SUPPLY", "SPEC")

        modules_table = self.query_one("#modules-table", DataTable)
        modules_table.add_columns("SYMBOL", "NAME", "CAP/RNG")

        mounts_table = self.query_one("#mounts-table", DataTable)
        mounts_table.add_columns("SYMBOL", "NAME", "STR")

        self._render_state()

    def update(
        self,
        ship: dict[str, Any] | None,
        shipyard: dict[str, Any] | None,
        *,
        waypoint_symbol: str | None = None,
        repair_quote: dict[str, Any] | None = None,
        scrap_quote: dict[str, Any] | None = None,
    ) -> None:
        """Refresh shipyard listings, repair/scrap quotes, and installed modules/mounts."""
        self._ship = ship
        self._shipyard = shipyard
        self._waypoint_symbol = waypoint_symbol
        self._repair_quote = repair_quote
        self._scrap_quote = scrap_quote
        if self.is_mounted:
            self._render_state()

    def _render_state(self) -> None:
        ship = self._ship
        shipyard = self._shipyard

        shipyard_header = self.query_one("#shipyard-header", Static)
        notice = self.query_one("#shipyard-notice", Static)
        ships_table = self.query_one("#shipyard-ships-table", DataTable)
        service_header = self.query_one("#service-header", Static)
        quotes_label = self.query_one("#shipyard-quotes", Static)
        modules_table = self.query_one("#modules-table", DataTable)
        mounts_table = self.query_one("#mounts-table", DataTable)

        # --- Shipyard Catalog ---
        ships_table.clear()
        self._catalog_ships = []
        ship_wp = (
            str(ship.get("nav", {}).get("waypointSymbol") or "")
            if isinstance(ship, dict)
            else ""
        )
        wp_label = (
            self._waypoint_symbol
            or (
                str(shipyard.get("symbol"))
                if isinstance(shipyard, dict) and shipyard.get("symbol")
                else ""
            )
            or ship_wp
            or "NONE"
        )

        listings = (
            shipyard.get("ships")
            if isinstance(shipyard, dict) and isinstance(shipyard.get("ships"), list)
            else None
        )
        self._live_shipyard = bool(listings)

        if shipyard is None:
            shipyard_header.update(f"SHIPYARD CATALOG // {wp_label} [NO SHIPYARD]")
            notice.update(f"No shipyard data available at {wp_label}.")
            notice.remove_class("hidden")
        elif listings:
            mod_fee = shipyard.get("modificationsFee")
            fee_str = f"  MOD FEE: {int(mod_fee):,} CR" if isinstance(mod_fee, int) else ""
            shipyard_header.update(f"SHIPYARD CATALOG // {wp_label} [LIVE]{fee_str}")
            notice.add_class("hidden")
            for idx, entry in enumerate(listings):
                if not isinstance(entry, dict):
                    continue
                stype = str(entry.get("type") or "")
                if not stype:
                    continue
                self._catalog_ships.append(entry)
                frame = entry.get("frame", {}) if isinstance(entry.get("frame"), dict) else {}
                engine = entry.get("engine", {}) if isinstance(entry.get("engine"), dict) else {}
                spec = f"{frame.get('symbol', '-')}/{engine.get('symbol', '-')}"
                ships_table.add_row(
                    stype,
                    str(entry.get("name") or stype),
                    f"{int(entry.get('purchasePrice') or 0):,}",
                    str(entry.get("supply") or "-"),
                    spec,
                    key=f"{stype}:{idx}",
                )
        else:
            shipyard_header.update(f"SHIPYARD CATALOG // {wp_label} [FOG OF WAR]")
            notice.update(
                f"FOG OF WAR: No ship present at {wp_label} — ship prices & specs unavailable."
            )
            notice.remove_class("hidden")
            ship_types = shipyard.get("shipTypes", [])
            if isinstance(ship_types, list):
                for idx, entry in enumerate(ship_types):
                    stype = (
                        str(entry.get("type") or "")
                        if isinstance(entry, dict)
                        else str(entry or "")
                    )
                    if not stype:
                        continue
                    self._catalog_ships.append({"type": stype})
                    ships_table.add_row(stype, "-", "N/A", "-", "-", key=f"{stype}:{idx}")

        # --- Repair & Scrap ---
        ship_sym = str(ship.get("symbol") or "") if isinstance(ship, dict) else ""
        ship_docked = bool(
            isinstance(ship, dict) and ship.get("nav", {}).get("status") == "DOCKED"
        )
        if ship:
            frame_cond = ship.get("frame", {}).get("condition", 1)
            react_cond = ship.get("reactor", {}).get("condition", 1)
            eng_cond = ship.get("engine", {}).get("condition", 1)
            service_header.update(
                f"REPAIR & SCRAP // {ship_sym} "
                f"(F:{int(float(frame_cond) * 100)}% R:{int(float(react_cond) * 100)}% "
                f"E:{int(float(eng_cond) * 100)}%)"
            )
            rep_price = self._extract_quote_price(self._repair_quote)
            scr_price = self._extract_quote_price(self._scrap_quote)
            rep_text = f"{rep_price:,} CR" if rep_price is not None else "Not quoted"
            scr_text = f"{scr_price:,} CR" if scr_price is not None else "Not quoted"
            quotes_label.update(f"REPAIR QUOTE: {rep_text}   |   SCRAP VALUE: {scr_text}")
        else:
            service_header.update("REPAIR & SCRAP // NO SHIP SELECTED")
            quotes_label.update("Select a docked ship at a shipyard to inspect quotes.")

        # --- Modules & Mounts ---
        modules_table.clear()
        mounts_table.clear()
        self._modules = []
        self._mounts = []

        if isinstance(ship, dict):
            modules = ship.get("modules", [])
            if isinstance(modules, list):
                for idx, mod in enumerate(modules):
                    if not isinstance(mod, dict):
                        continue
                    sym = str(mod.get("symbol") or "")
                    if not sym:
                        continue
                    self._modules.append(mod)
                    cap = mod.get("capacity")
                    rng = mod.get("range")
                    meta = f"C:{cap}" if cap is not None else (f"R:{rng}" if rng is not None else "-")
                    modules_table.add_row(sym, str(mod.get("name") or sym), meta, key=f"{sym}:{idx}")

            mounts = ship.get("mounts", [])
            if isinstance(mounts, list):
                for idx, mnt in enumerate(mounts):
                    if not isinstance(mnt, dict):
                        continue
                    sym = str(mnt.get("symbol") or "")
                    if not sym:
                        continue
                    self._mounts.append(mnt)
                    strength = mnt.get("strength")
                    mounts_table.add_row(
                        sym,
                        str(mnt.get("name") or sym),
                        str(strength) if strength is not None else "-",
                        key=f"{sym}:{idx}",
                    )

        # --- Button Enablement ---
        self.query_one("#btn-buy-ship", Button).disabled = not (
            self._live_shipyard and bool(self._catalog_ships)
        )
        self.query_one("#btn-repair-quote", Button).disabled = not ship_docked
        self.query_one("#btn-repair", Button).disabled = not ship_docked
        self.query_one("#btn-scrap-quote", Button).disabled = not ship_docked
        self.query_one("#btn-scrap", Button).disabled = not ship_docked
        self.query_one("#btn-install-module", Button).disabled = not ship_docked
        self.query_one("#btn-remove-module", Button).disabled = not (
            ship_docked and bool(self._modules)
        )
        self.query_one("#btn-install-mount", Button).disabled = not ship_docked
        self.query_one("#btn-remove-mount", Button).disabled = not (
            ship_docked and bool(self._mounts)
        )

    @staticmethod
    def _extract_quote_price(quote: dict[str, Any] | None) -> int | None:
        if not isinstance(quote, dict):
            return None
        tx = quote.get("transaction")
        if isinstance(tx, dict) and isinstance(tx.get("totalPrice"), int):
            return tx["totalPrice"]
        if isinstance(quote.get("totalPrice"), int):
            return quote["totalPrice"]
        return None

    def _selected_catalog_ship(self) -> dict[str, Any] | None:
        if not self._catalog_ships:
            return None
        table = self.query_one("#shipyard-ships-table", DataTable)
        idx = table.cursor_row
        if 0 <= idx < len(self._catalog_ships):
            return self._catalog_ships[idx]
        return self._catalog_ships[0]

    def _selected_module(self) -> dict[str, Any] | None:
        if not self._modules:
            return None
        table = self.query_one("#modules-table", DataTable)
        idx = table.cursor_row
        if 0 <= idx < len(self._modules):
            return self._modules[idx]
        return self._modules[0]

    def _selected_mount(self) -> dict[str, Any] | None:
        if not self._mounts:
            return None
        table = self.query_one("#mounts-table", DataTable)
        idx = table.cursor_row
        if 0 <= idx < len(self._mounts):
            return self._mounts[idx]
        return self._mounts[0]

    def _first_cargo_symbol_with_prefix(self, prefix: str) -> str:
        if not isinstance(self._ship, dict):
            return ""
        inventory = self._ship.get("cargo", {}).get("inventory", [])
        if not isinstance(inventory, list):
            return ""
        for item in inventory:
            if isinstance(item, dict):
                sym = str(item.get("symbol") or "")
                if sym.startswith(prefix) and int(item.get("units") or 0) > 0:
                    return sym
        return ""

    def action_buy_ship(self) -> None:
        if not self._live_shipyard:
            return
        entry = self._selected_catalog_ship()
        if not entry:
            return
        wp_sym = (
            self._waypoint_symbol
            or (str(self._shipyard.get("symbol")) if isinstance(self._shipyard, dict) and self._shipyard.get("symbol") else "")
            or (str(self._ship.get("nav", {}).get("waypointSymbol") or "") if isinstance(self._ship, dict) else "")
        )
        if not wp_sym:
            return
        price = entry.get("purchasePrice")
        self.post_message(
            self.BuyShipRequested(
                ship_type=str(entry["type"]),
                waypoint_symbol=wp_sym,
                price=int(price) if isinstance(price, int) else None,
            )
        )

    def action_repair(self) -> None:
        if not isinstance(self._ship, dict):
            return
        if self._ship.get("nav", {}).get("status") != "DOCKED":
            return
        self.post_message(self.RepairShipRequested(ship_symbol=str(self._ship["symbol"])))

    def action_scrap(self) -> None:
        if not isinstance(self._ship, dict):
            return
        if self._ship.get("nav", {}).get("status") != "DOCKED":
            return
        self.post_message(self.ScrapShipRequested(ship_symbol=str(self._ship["symbol"])))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-buy-ship":
            self.action_buy_ship()
        elif btn_id == "btn-repair-quote" and isinstance(self._ship, dict):
            self.post_message(
                self.RepairQuoteRequested(ship_symbol=str(self._ship["symbol"]))
            )
        elif btn_id == "btn-repair":
            self.action_repair()
        elif btn_id == "btn-scrap-quote" and isinstance(self._ship, dict):
            self.post_message(
                self.ScrapQuoteRequested(ship_symbol=str(self._ship["symbol"]))
            )
        elif btn_id == "btn-scrap":
            self.action_scrap()
        elif btn_id == "btn-install-module" and isinstance(self._ship, dict):
            inp = self.query_one("#module-install-input", Input)
            sym = inp.value.strip().upper() or self._first_cargo_symbol_with_prefix("MODULE_")
            if sym:
                self.post_message(
                    self.InstallModuleRequested(
                        ship_symbol=str(self._ship["symbol"]),
                        module_symbol=sym,
                    )
                )
        elif btn_id == "btn-remove-module" and isinstance(self._ship, dict):
            mod = self._selected_module()
            if mod:
                self.post_message(
                    self.RemoveModuleRequested(
                        ship_symbol=str(self._ship["symbol"]),
                        module_symbol=str(mod["symbol"]),
                    )
                )
        elif btn_id == "btn-install-mount" and isinstance(self._ship, dict):
            inp = self.query_one("#mount-install-input", Input)
            sym = inp.value.strip().upper() or self._first_cargo_symbol_with_prefix("MOUNT_")
            if sym:
                self.post_message(
                    self.InstallMountRequested(
                        ship_symbol=str(self._ship["symbol"]),
                        mount_symbol=sym,
                    )
                )
        elif btn_id == "btn-remove-mount" and isinstance(self._ship, dict):
            mnt = self._selected_mount()
            if mnt:
                self.post_message(
                    self.RemoveMountRequested(
                        ship_symbol=str(self._ship["symbol"]),
                        mount_symbol=str(mnt["symbol"]),
                    )
                )
