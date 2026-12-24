"""Shipyard & Ship Outfitting view widget for ForkTraders TUI."""

from __future__ import annotations

from collections.abc import Callable
import math
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, DataTable, Input, Static

from forktraders_tui.ui.widgets.paged_table import PagedDataTable, apply_page_boundary

HINT_LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _hint_cell(letter: str | None, *, active: bool = False) -> Text:
    if letter:
        style = "bold #ffb000" if active else "#4a7360"
        return Text(f"{letter} ", style=style)
    return Text("  ")


def _with_page(title: str, page: int, total_pages: int) -> str:
    return f"{title} ({page + 1}/{total_pages})" if total_pages > 1 else title


class ShipyardView(Vertical):
    """Displays shipyard listings, repair/scrap quotes & actions, and modules/mounts."""

    BINDINGS = [
        Binding("b", "buy_ship", "Buy Ship", show=False),
        Binding("h", "repair", "Repair", show=False),
    ]

    DEFAULT_CSS = """
    ShipyardView {
        height: 1fr;
        padding: 0;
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
        page_size: int | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._ship: dict[str, Any] | None = None
        self._shipyard: dict[str, Any] | None = None
        self._waypoint_symbol: str | None = None
        self._repair_quote: dict[str, Any] | None = None
        self._scrap_quote: dict[str, Any] | None = None
        self._catalog_ships: list[dict[str, Any]] = []
        self._catalog_keys: list[str] = []
        self._visible_catalog_ships: list[dict[str, Any]] = []
        self._modules: list[dict[str, Any]] = []
        self._module_keys: list[str] = []
        self._visible_modules: list[dict[str, Any]] = []
        self._mounts: list[dict[str, Any]] = []
        self._mount_keys: list[str] = []
        self._visible_mounts: list[dict[str, Any]] = []
        self._live_shipyard: bool = False
        self._page_size: int | None = page_size
        self._catalog_page: int = 0
        self._modules_page: int = 0
        self._mounts_page: int = 0
        self._catalog_hints: dict[str, str] = {}
        self._module_hints: dict[str, str] = {}
        self._mount_hints: dict[str, str] = {}
        self._active_hint_target: str | None = None

    def compose(self) -> ComposeResult:
        with Vertical(classes="section-panel", id="shipyard-catalog-panel"):
            yield Static("SHIPYARD CATALOG // NONE", classes="section-title", id="shipyard-header")
            yield Static("", id="shipyard-notice", classes="hidden")
            yield PagedDataTable(id="shipyard-ships-table", cursor_type="row")
            with Horizontal(classes="action-bar", id="shipyard-catalog-actions"):
                yield Button("[b u #ffb000]B[/]uy Ship", id="btn-buy-ship", variant="success", disabled=True)

        with Vertical(classes="section-panel", id="shipyard-service-panel"):
            yield Static("REPAIR & SCRAP // NO SHIP SELECTED", classes="section-title", id="service-header")
            yield Static("Select a docked ship at a shipyard to inspect quotes.", id="shipyard-quotes")
            with Horizontal(classes="action-bar", id="shipyard-service-actions"):
                yield Button("Repair Quote \\[[b u #ffb000]v[/]]", id="btn-repair-quote", disabled=True)
                yield Button("Repair \\[[b u #ffb000]h[/]]", id="btn-repair", variant="warning", disabled=True)
                yield Button("Scrap Quote \\[[b u #ffb000]v[/]]", id="btn-scrap-quote", disabled=True)
                yield Button("Scrap \\[[b u #ffb000]X[/]]", id="btn-scrap", variant="error", disabled=True)

        with Horizontal(id="shipyard-outfit-row"):
            with Vertical(classes="section-panel", id="modules-panel"):
                yield Static("INSTALLED MODULES", classes="section-title", id="modules-header")
                yield PagedDataTable(id="modules-table", cursor_type="row")
                with Horizontal(classes="action-bar", id="modules-actions"):
                    yield Input(
                        placeholder="MODULE_* symbol",
                        classes="outfit-input",
                        id="module-install-input",
                    )
                    yield Button("+ [b u #ffb000]I[/]nstall", id="btn-install-module", variant="success", disabled=True)
                    yield Button("- Remove \\[[b u #ffb000]u[/]]", id="btn-remove-module", variant="error", disabled=True)

            with Vertical(classes="section-panel", id="mounts-panel"):
                yield Static("INSTALLED MOUNTS", classes="section-title", id="mounts-header")
                yield PagedDataTable(id="mounts-table", cursor_type="row")
                with Horizontal(classes="action-bar", id="mounts-actions"):
                    yield Input(
                        placeholder="MOUNT_* symbol",
                        classes="outfit-input",
                        id="mount-install-input",
                    )
                    yield Button("+ [b u #ffb000]I[/]nstall", id="btn-install-mount", variant="success", disabled=True)
                    yield Button("- Remove \\[[b u #ffb000]u[/]]", id="btn-remove-mount", variant="error", disabled=True)

    def on_mount(self) -> None:
        ships_table = self.query_one("#shipyard-ships-table", DataTable)
        ships_table.add_column("", width=2, key="_hint")
        ships_table.add_columns("TYPE", "NAME", "PRICE (CR)", "SUPPLY", "SPEC")

        modules_table = self.query_one("#modules-table", DataTable)
        modules_table.add_column("", width=2, key="_hint")
        modules_table.add_columns("SYMBOL", "NAME", "CAP/RNG")

        mounts_table = self.query_one("#mounts-table", DataTable)
        mounts_table.add_column("", width=2, key="_hint")
        mounts_table.add_columns("SYMBOL", "NAME", "STR")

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
        if target == "modules":
            page_size = self._effective_page_size("#modules-table")
            return max(1, math.ceil(len(self._modules) / page_size))
        if target == "mounts":
            page_size = self._effective_page_size("#mounts-table")
            return max(1, math.ceil(len(self._mounts) / page_size))
        page_size = self._effective_page_size("#shipyard-ships-table")
        return max(1, math.ceil(len(self._catalog_ships) / page_size))

    def _resolve_page_target(self, target: str | None = None) -> str:
        valid_targets = ("catalog", "modules", "mounts")
        resolved = target if target in valid_targets else None
        if resolved is None and self._active_hint_target in valid_targets:
            resolved = self._active_hint_target
        if resolved is None and self.is_mounted:
            if self.query_one("#modules-table", DataTable).has_focus:
                resolved = "modules"
            elif self.query_one("#mounts-table", DataTable).has_focus:
                resolved = "mounts"
            elif self.query_one("#shipyard-ships-table", DataTable).has_focus:
                resolved = "catalog"
        if resolved is None:
            for candidate in valid_targets:
                if self._total_pages(candidate) > 1:
                    resolved = candidate
                    break
            else:
                resolved = "catalog"
        return resolved

    def _step_page(self, delta: int, target: str | None = None) -> tuple[int, int]:
        resolved = self._resolve_page_target(target)
        total_pages = self._total_pages(resolved)
        if resolved == "modules":
            self._modules_page = (self._modules_page + delta) % total_pages
            current = self._modules_page + 1
        elif resolved == "mounts":
            self._mounts_page = (self._mounts_page + delta) % total_pages
            current = self._mounts_page + 1
        else:
            self._catalog_page = (self._catalog_page + delta) % total_pages
            current = self._catalog_page + 1

        if self.is_mounted:
            self._render_state()
        return (current, total_pages)

    def next_page(self, target: str | None = None) -> tuple[int, int]:
        """Advance to the next page for `'catalog'`, `'modules'`, or `'mounts'` (wrapping to page 1)."""
        return self._step_page(1, target)

    def prev_page(self, target: str | None = None) -> tuple[int, int]:
        """Go to the previous page for `'catalog'`, `'modules'`, or `'mounts'` (wrapping to the last page)."""
        return self._step_page(-1, target)

    def on_paged_data_table_page_boundary(self, event: PagedDataTable.PageBoundary) -> None:
        table_targets = {
            "shipyard-ships-table": "catalog",
            "modules-table": "modules",
            "mounts-table": "mounts",
        }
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
        target: str = "catalog",
        hints: dict[str, str] | None = None,
        *,
        predicate: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Assign or apply global a..z hints across all pages for `'catalog'`, `'modules'`, or `'mounts'`."""
        self._catalog_hints = {}
        self._module_hints = {}
        self._mount_hints = {}
        self._active_hint_target = target
        result: dict[str, dict[str, Any]] = {}

        if target == "modules":
            keys, items, store, sym_field = (
                self._module_keys,
                self._modules,
                self._module_hints,
                "symbol",
            )
        elif target == "mounts":
            keys, items, store, sym_field = (
                self._mount_keys,
                self._mounts,
                self._mount_hints,
                "symbol",
            )
        else:
            keys, items, store, sym_field = (
                self._catalog_keys,
                self._catalog_ships,
                self._catalog_hints,
                "type",
            )

        if hints is not None:
            for key, item in zip(keys, items):
                sym = str(item.get(sym_field) or "")
                letter = hints.get(key) or hints.get(sym)
                if letter:
                    store[key] = letter
                    result[letter] = item
        else:
            for idx, (key, item) in enumerate(zip(keys, items)):
                if idx >= len(HINT_LETTERS):
                    break
                if predicate is not None and not predicate(item):
                    continue
                letter = HINT_LETTERS[idx]
                store[key] = letter
                result[letter] = item

        if self.is_mounted:
            self._render_state()
        return result

    def clear_hints(self) -> None:
        """Remove all active hint badges from shipyard, modules, and mounts tables."""
        if (
            not self._catalog_hints
            and not self._module_hints
            and not self._mount_hints
            and self._active_hint_target is None
        ):
            return
        self._catalog_hints = {}
        self._module_hints = {}
        self._mount_hints = {}
        self._active_hint_target = None
        if self.is_mounted:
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
        self._sync_data()
        if self.is_mounted:
            self._render_state()

    def _sync_data(self) -> None:
        ship = self._ship
        shipyard = self._shipyard

        self._catalog_ships = []
        self._catalog_keys = []
        listings = (
            shipyard.get("ships")
            if isinstance(shipyard, dict) and isinstance(shipyard.get("ships"), list)
            else None
        )
        self._live_shipyard = bool(listings)

        if shipyard is not None:
            if listings:
                for idx, entry in enumerate(listings):
                    if not isinstance(entry, dict):
                        continue
                    stype = str(entry.get("type") or "")
                    if not stype:
                        continue
                    self._catalog_ships.append(entry)
                    self._catalog_keys.append(f"{stype}:{idx}")
            else:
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
                        self._catalog_keys.append(f"{stype}:{idx}")

        self._modules = []
        self._module_keys = []
        self._mounts = []
        self._mount_keys = []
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
                    self._module_keys.append(f"{sym}:{idx}")

            mounts = ship.get("mounts", [])
            if isinstance(mounts, list):
                for idx, mnt in enumerate(mounts):
                    if not isinstance(mnt, dict):
                        continue
                    sym = str(mnt.get("symbol") or "")
                    if not sym:
                        continue
                    self._mounts.append(mnt)
                    self._mount_keys.append(f"{sym}:{idx}")

    def _render_state(self) -> None:
        self._sync_data()
        ship = self._ship
        shipyard = self._shipyard

        shipyard_header = self.query_one("#shipyard-header", Static)
        notice = self.query_one("#shipyard-notice", Static)
        ships_table = self.query_one("#shipyard-ships-table", DataTable)
        service_header = self.query_one("#service-header", Static)
        quotes_label = self.query_one("#shipyard-quotes", Static)
        modules_header = self.query_one("#modules-header", Static)
        modules_table = self.query_one("#modules-table", DataTable)
        mounts_header = self.query_one("#mounts-header", Static)
        mounts_table = self.query_one("#mounts-table", DataTable)

        # --- Shipyard Catalog ---
        cat_page_size = self._effective_page_size("#shipyard-ships-table")
        cat_total_pages = max(1, math.ceil(len(self._catalog_ships) / cat_page_size))
        self._catalog_page = min(self._catalog_page, cat_total_pages - 1)
        cat_start = self._catalog_page * cat_page_size
        self._visible_catalog_ships = self._catalog_ships[cat_start : cat_start + cat_page_size]
        visible_catalog_keys = self._catalog_keys[cat_start : cat_start + cat_page_size]

        prev_cat_row = ships_table.cursor_row if ships_table.row_count > 0 else 0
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

        permanent_catalog = {
            key: HINT_LETTERS[idx]
            for idx, key in enumerate(self._catalog_keys)
            if idx < len(HINT_LETTERS)
        }
        with ships_table.prevent(DataTable.RowHighlighted, DataTable.RowSelected):
            ships_table.clear()
            if shipyard is None:
                shipyard_header.update(f"SHIPYARD CATALOG // {wp_label} [NO SHIPYARD]")
                notice.update(f"No shipyard data available at {wp_label}.")
                notice.remove_class("hidden")
            elif self._live_shipyard:
                mod_fee = shipyard.get("modificationsFee")
                fee_str = f"  MOD FEE: {int(mod_fee):,} CR" if isinstance(mod_fee, int) else ""
                shipyard_header.update(
                    _with_page(
                        f"SHIPYARD CATALOG // {wp_label} [LIVE]{fee_str}",
                        self._catalog_page,
                        cat_total_pages,
                    )
                )
                notice.add_class("hidden")
                for key, entry in zip(visible_catalog_keys, self._visible_catalog_ships):
                    stype = str(entry.get("type") or "")
                    frame = entry.get("frame", {}) if isinstance(entry.get("frame"), dict) else {}
                    engine = entry.get("engine", {}) if isinstance(entry.get("engine"), dict) else {}
                    spec = f"{frame.get('symbol', '-')}/{engine.get('symbol', '-')}"
                    active_hint = self._catalog_hints.get(key)
                    ships_table.add_row(
                        _hint_cell(
                            active_hint or permanent_catalog.get(key),
                            active=active_hint is not None,
                        ),
                        stype,
                        str(entry.get("name") or stype),
                        f"{int(entry.get('purchasePrice') or 0):,}",
                        str(entry.get("supply") or "-"),
                        spec,
                        key=key,
                    )
            else:
                shipyard_header.update(
                    _with_page(
                        f"SHIPYARD CATALOG // {wp_label} [FOG OF WAR]",
                        self._catalog_page,
                        cat_total_pages,
                    )
                )
                notice.update(
                    f"FOG OF WAR: No ship present at {wp_label} — ship prices & specs unavailable."
                )
                notice.remove_class("hidden")
                for key, entry in zip(visible_catalog_keys, self._visible_catalog_ships):
                    stype = str(entry.get("type") or "")
                    active_hint = self._catalog_hints.get(key)
                    ships_table.add_row(
                        _hint_cell(
                            active_hint or permanent_catalog.get(key),
                            active=active_hint is not None,
                        ),
                        stype,
                        "-",
                        "N/A",
                        "-",
                        "-",
                        key=key,
                    )
            if ships_table.row_count > 0:
                ships_table.move_cursor(row=min(prev_cat_row, ships_table.row_count - 1))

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
        mod_page_size = self._effective_page_size("#modules-table")
        mod_total_pages = max(1, math.ceil(len(self._modules) / mod_page_size))
        self._modules_page = min(self._modules_page, mod_total_pages - 1)
        mod_start = self._modules_page * mod_page_size
        self._visible_modules = self._modules[mod_start : mod_start + mod_page_size]
        visible_module_keys = self._module_keys[mod_start : mod_start + mod_page_size]
        modules_header.update(_with_page("INSTALLED MODULES", self._modules_page, mod_total_pages))

        prev_mod_row = modules_table.cursor_row if modules_table.row_count > 0 else 0
        permanent_modules = {
            key: HINT_LETTERS[idx]
            for idx, key in enumerate(self._module_keys)
            if idx < len(HINT_LETTERS)
        }
        with modules_table.prevent(DataTable.RowHighlighted, DataTable.RowSelected):
            modules_table.clear()
            for key, mod in zip(visible_module_keys, self._visible_modules):
                sym = str(mod.get("symbol") or "")
                cap = mod.get("capacity")
                rng = mod.get("range")
                meta = f"C:{cap}" if cap is not None else (f"R:{rng}" if rng is not None else "-")
                active_hint = self._module_hints.get(key)
                modules_table.add_row(
                    _hint_cell(
                        active_hint or permanent_modules.get(key),
                        active=active_hint is not None,
                    ),
                    sym,
                    str(mod.get("name") or sym),
                    meta,
                    key=key,
                )
            if modules_table.row_count > 0:
                modules_table.move_cursor(row=min(prev_mod_row, modules_table.row_count - 1))

        mnt_page_size = self._effective_page_size("#mounts-table")
        mnt_total_pages = max(1, math.ceil(len(self._mounts) / mnt_page_size))
        self._mounts_page = min(self._mounts_page, mnt_total_pages - 1)
        mnt_start = self._mounts_page * mnt_page_size
        self._visible_mounts = self._mounts[mnt_start : mnt_start + mnt_page_size]
        visible_mount_keys = self._mount_keys[mnt_start : mnt_start + mnt_page_size]
        mounts_header.update(_with_page("INSTALLED MOUNTS", self._mounts_page, mnt_total_pages))

        prev_mnt_row = mounts_table.cursor_row if mounts_table.row_count > 0 else 0
        permanent_mounts = {
            key: HINT_LETTERS[idx]
            for idx, key in enumerate(self._mount_keys)
            if idx < len(HINT_LETTERS)
        }
        with mounts_table.prevent(DataTable.RowHighlighted, DataTable.RowSelected):
            mounts_table.clear()
            for key, mnt in zip(visible_mount_keys, self._visible_mounts):
                sym = str(mnt.get("symbol") or "")
                strength = mnt.get("strength")
                active_hint = self._mount_hints.get(key)
                mounts_table.add_row(
                    _hint_cell(
                        active_hint or permanent_mounts.get(key),
                        active=active_hint is not None,
                    ),
                    sym,
                    str(mnt.get("name") or sym),
                    str(strength) if strength is not None else "-",
                    key=key,
                )
            if mounts_table.row_count > 0:
                mounts_table.move_cursor(row=min(prev_mnt_row, mounts_table.row_count - 1))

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
        if 0 <= idx < len(self._visible_catalog_ships):
            return self._visible_catalog_ships[idx]
        if self._visible_catalog_ships:
            return self._visible_catalog_ships[0]
        return self._catalog_ships[0]

    def _selected_module(self) -> dict[str, Any] | None:
        if not self._modules:
            return None
        table = self.query_one("#modules-table", DataTable)
        idx = table.cursor_row
        if 0 <= idx < len(self._visible_modules):
            return self._visible_modules[idx]
        if self._visible_modules:
            return self._visible_modules[0]
        return self._modules[0]

    def _selected_mount(self) -> dict[str, Any] | None:
        if not self._mounts:
            return None
        table = self.query_one("#mounts-table", DataTable)
        idx = table.cursor_row
        if 0 <= idx < len(self._visible_mounts):
            return self._visible_mounts[idx]
        if self._visible_mounts:
            return self._visible_mounts[0]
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
