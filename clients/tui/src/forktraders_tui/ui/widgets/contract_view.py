"""Contracts & Waypoint Construction view widget for ForkTraders TUI."""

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


def _system_from_waypoint(waypoint_symbol: str) -> str:
    parts = waypoint_symbol.split("-")
    if len(parts) >= 2:
        return f"{parts[0]}-{parts[1]}"
    return ""


class ContractView(Vertical):
    """Displays agent contracts and current waypoint JumpGate construction status."""

    BINDINGS = [
        Binding("g", "negotiate", "Negotiate", show=False),
        Binding("v", "accept", "Accept", show=False),
        Binding("l", "deliver", "Deliver", show=False),
        Binding("h", "fulfill", "Fulfill", show=False),
        Binding("u", "supply", "Supply", show=False),
    ]

    DEFAULT_CSS = """
    ContractView {
        height: 1fr;
        padding: 0;
        background: #090d0c;
        color: #39ff9c;
    }

    ContractView .section-panel {
        height: 1fr;
        background: #0f1714;
        border: solid #1f3b2f;
        padding: 0 1;
        margin-bottom: 0;
    }

    ContractView .section-title {
        text-style: bold;
        color: #39ff9c;
        height: 1;
    }

    ContractView #contract-detail {
        color: #40e0d0;
        height: auto;
        padding: 0 1;
        background: #090d0c;
        margin-top: 1;
    }

    ContractView #construction-empty {
        color: #ffb000;
        height: auto;
    }

    ContractView #construction-empty.hidden {
        display: none;
    }

    ContractView DataTable {
        height: 1fr;
        background: #090d0c;
    }

    ContractView .action-bar {
        height: auto;
        padding-top: 1;
    }

    ContractView .action-bar Button {
        margin-right: 1;
        min-width: 14;
    }
    """

    class NegotiateContractRequested(Message):
        """User requested negotiating a new contract with the selected ship."""

        def __init__(self, ship_symbol: str) -> None:
            super().__init__()
            self.ship_symbol = ship_symbol

    class AcceptContractRequested(Message):
        """User requested accepting the selected contract."""

        def __init__(self, contract_id: str) -> None:
            super().__init__()
            self.contract_id = contract_id

    class DeliverContractRequested(Message):
        """User requested delivering cargo toward the selected contract."""

        def __init__(
            self,
            contract_id: str,
            ship_symbol: str,
            trade_symbol: str,
            max_units: int,
        ) -> None:
            super().__init__()
            self.contract_id = contract_id
            self.ship_symbol = ship_symbol
            self.trade_symbol = trade_symbol
            self.max_units = max_units

    class FulfillContractRequested(Message):
        """User requested fulfilling the selected contract."""

        def __init__(self, contract_id: str) -> None:
            super().__init__()
            self.contract_id = contract_id

    class SupplyConstructionRequested(Message):
        """User requested supplying materials to the waypoint construction site."""

        def __init__(
            self,
            system_symbol: str,
            waypoint_symbol: str,
            ship_symbol: str,
            trade_symbol: str,
            max_units: int,
        ) -> None:
            super().__init__()
            self.system_symbol = system_symbol
            self.waypoint_symbol = waypoint_symbol
            self.ship_symbol = ship_symbol
            self.trade_symbol = trade_symbol
            self.max_units = max_units

    def __init__(
        self,
        *,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
        page_size: int | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._contracts: list[dict[str, Any]] = []
        self._visible_contracts: list[dict[str, Any]] = []
        self._ship: dict[str, Any] | None = None
        self._construction: dict[str, Any] | None = None
        self._waypoint_symbol: str | None = None
        self._materials: list[dict[str, Any]] = []
        self._visible_materials: list[dict[str, Any]] = []
        self._page_size: int | None = page_size
        self._contracts_page: int = 0
        self._construction_page: int = 0
        self._contract_hints: dict[str, str] = {}
        self._material_hints: dict[str, str] = {}
        self._active_hint_target: str | None = None

    def compose(self) -> ComposeResult:
        with Vertical(classes="section-panel", id="contracts-panel"):
            yield Static("AGENT CONTRACTS", classes="section-title", id="contracts-header")
            yield PagedDataTable(id="contracts-table", cursor_type="row")
            yield Static("Select a contract to inspect delivery terms.", id="contract-detail")
            with Horizontal(classes="action-bar", id="contracts-actions"):
                yield Button("Ne[b u #ffb000]g[/]otiate", id="btn-negotiate", disabled=True)
                yield Button("Accept \\[[b u #ffb000]v[/]]", id="btn-accept", variant="success", disabled=True)
                yield Button("De[b u #ffb000]l[/]iver", id="btn-deliver", variant="primary", disabled=True)
                yield Button("Fulfill \\[[b u #ffb000]h[/]]", id="btn-fulfill", variant="warning", disabled=True)

        with Vertical(classes="section-panel", id="construction-panel"):
            yield Static("WAYPOINT CONSTRUCTION // NONE", classes="section-title", id="construction-header")
            yield Static(
                "No active construction site at the current waypoint.",
                id="construction-empty",
            )
            yield PagedDataTable(id="construction-table", cursor_type="row")
            with Horizontal(classes="action-bar", id="construction-actions"):
                yield Button("S[b u #ffb000]u[/]pply", id="btn-supply", variant="success", disabled=True)

    def on_mount(self) -> None:
        contracts_table = self.query_one("#contracts-table", DataTable)
        contracts_table.add_column("", width=2, key="_hint")
        contracts_table.add_columns("ID", "FACTION", "TYPE", "STATUS", "PAY (ACC/FUL)", "DELIVERY")

        construction_table = self.query_one("#construction-table", DataTable)
        construction_table.add_column("", width=2, key="_hint")
        construction_table.add_columns("MATERIAL", "FULFILLED", "REQUIRED", "REMAINING")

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
        if target == "construction":
            page_size = self._effective_page_size("#construction-table")
            return max(1, math.ceil(len(self._materials) / page_size))
        page_size = self._effective_page_size("#contracts-table")
        return max(1, math.ceil(len(self._contracts) / page_size))

    def _resolve_page_target(self, target: str | None = None) -> str:
        resolved = target if target in ("contracts", "construction") else None
        if resolved is None and self._active_hint_target in ("contracts", "construction"):
            resolved = self._active_hint_target
        if resolved is None and self.is_mounted:
            if self.query_one("#construction-table", DataTable).has_focus:
                resolved = "construction"
            elif self.query_one("#contracts-table", DataTable).has_focus:
                resolved = "contracts"
        if resolved is None:
            if self._total_pages("contracts") > 1:
                resolved = "contracts"
            elif self._total_pages("construction") > 1:
                resolved = "construction"
            else:
                resolved = "contracts"
        return resolved

    def _step_page(self, delta: int, target: str | None = None) -> tuple[int, int]:
        resolved = self._resolve_page_target(target)
        total_pages = self._total_pages(resolved)
        if resolved == "construction":
            self._construction_page = (self._construction_page + delta) % total_pages
            current = self._construction_page + 1
        else:
            self._contracts_page = (self._contracts_page + delta) % total_pages
            current = self._contracts_page + 1

        if self.is_mounted:
            self._render_state()
        return (current, total_pages)

    def next_page(self, target: str | None = None) -> tuple[int, int]:
        """Advance to the next page for `'contracts'` or `'construction'` (wrapping to page 1)."""
        return self._step_page(1, target)

    def prev_page(self, target: str | None = None) -> tuple[int, int]:
        """Go to the previous page for `'contracts'` or `'construction'` (wrapping to the last page)."""
        return self._step_page(-1, target)

    def on_paged_data_table_page_boundary(self, event: PagedDataTable.PageBoundary) -> None:
        table_targets = {"contracts-table": "contracts", "construction-table": "construction"}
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
        target: str = "contracts",
        hints: dict[str, str] | None = None,
        *,
        predicate: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Assign or apply global a..z hints across all pages for `'contracts'` or `'construction'`."""
        self._contract_hints = {}
        self._material_hints = {}
        self._active_hint_target = target
        result: dict[str, dict[str, Any]] = {}

        if target == "construction":
            if hints is not None:
                for mat in self._materials:
                    sym = str(mat.get("tradeSymbol") or "")
                    letter = hints.get(sym)
                    if letter:
                        self._material_hints[sym] = letter
                        result[letter] = mat
            else:
                for idx, mat in enumerate(self._materials):
                    if idx >= len(HINT_LETTERS):
                        break
                    if predicate is not None and not predicate(mat):
                        continue
                    sym = str(mat.get("tradeSymbol") or "")
                    if not sym:
                        continue
                    letter = HINT_LETTERS[idx]
                    self._material_hints[sym] = letter
                    result[letter] = mat
        else:
            if hints is not None:
                for contract in self._contracts:
                    cid = str(contract.get("id") or "")
                    letter = hints.get(cid)
                    if letter:
                        self._contract_hints[cid] = letter
                        result[letter] = contract
            else:
                for idx, contract in enumerate(self._contracts):
                    if idx >= len(HINT_LETTERS):
                        break
                    if predicate is not None and not predicate(contract):
                        continue
                    cid = str(contract.get("id") or "")
                    if not cid:
                        continue
                    letter = HINT_LETTERS[idx]
                    self._contract_hints[cid] = letter
                    result[letter] = contract

        if self.is_mounted:
            self._render_state()
        return result

    def clear_hints(self) -> None:
        """Remove all active hint badges from contracts and construction tables."""
        if not self._contract_hints and not self._material_hints and self._active_hint_target is None:
            return
        self._contract_hints = {}
        self._material_hints = {}
        self._active_hint_target = None
        if self.is_mounted:
            self._render_state()

    def update(
        self,
        contracts: list[dict[str, Any]],
        ship: dict[str, Any] | None = None,
        construction: dict[str, Any] | None = None,
        *,
        waypoint_symbol: str | None = None,
    ) -> None:
        """Refresh contracts list and waypoint construction materials."""
        self._contracts = list(reversed(contracts))
        self._ship = ship
        self._construction = construction
        self._waypoint_symbol = waypoint_symbol
        self._sync_materials()
        if self.is_mounted:
            self._render_state()

    def _sync_materials(self) -> None:
        self._materials = []
        if not self._construction:
            return
        materials = self._construction.get("materials", [])
        if isinstance(materials, list):
            for mat in materials:
                if not isinstance(mat, dict):
                    continue
                sym = str(mat.get("tradeSymbol") or "")
                if not sym:
                    continue
                self._materials.append(mat)

    def _render_state(self) -> None:
        self._sync_materials()
        contracts_header = self.query_one("#contracts-header", Static)
        contracts_table = self.query_one("#contracts-table", DataTable)
        construction_table = self.query_one("#construction-table", DataTable)
        construction_header = self.query_one("#construction-header", Static)
        construction_empty = self.query_one("#construction-empty", Static)

        # --- Contracts ---
        c_page_size = self._effective_page_size("#contracts-table")
        c_total_pages = max(1, math.ceil(len(self._contracts) / c_page_size))
        self._contracts_page = min(self._contracts_page, c_total_pages - 1)
        c_start = self._contracts_page * c_page_size
        self._visible_contracts = self._contracts[c_start : c_start + c_page_size]
        contracts_header.update(_with_page("AGENT CONTRACTS", self._contracts_page, c_total_pages))

        prev_c_row = contracts_table.cursor_row if contracts_table.row_count > 0 else 0
        with contracts_table.prevent(DataTable.RowHighlighted, DataTable.RowSelected):
            contracts_table.clear()
            for contract in self._visible_contracts:
                cid = str(contract.get("id") or "")
                faction = str(contract.get("factionSymbol") or "-")
                ctype = str(contract.get("type") or "-")
                if contract.get("fulfilled"):
                    status = "FULFILLED"
                elif contract.get("accepted"):
                    status = "ACCEPTED"
                else:
                    status = "OPEN"

                terms = contract.get("terms", {}) if isinstance(contract.get("terms"), dict) else {}
                payment = terms.get("payment", {}) if isinstance(terms.get("payment"), dict) else {}
                on_acc = int(payment.get("onAccepted") or 0)
                on_ful = int(payment.get("onFulfilled") or 0)
                pay_str = f"{on_acc:,} / {on_ful:,}"

                delivers = terms.get("deliver", [])
                if isinstance(delivers, list) and delivers:
                    d0 = delivers[0]
                    del_str = (
                        f"{d0.get('tradeSymbol', '?')} "
                        f"{d0.get('unitsFulfilled', 0)}/{d0.get('unitsRequired', 0)} "
                        f"@ {d0.get('destinationSymbol', '?')}"
                    )
                else:
                    del_str = "-"

                short_id = cid[:10] + "…" if len(cid) > 11 else cid
                permanent_contracts = {
                    str(c.get("id") or ""): HINT_LETTERS[idx]
                    for idx, c in enumerate(self._contracts)
                    if idx < len(HINT_LETTERS) and c.get("id")
                }
                active_hint = self._contract_hints.get(cid)
                contracts_table.add_row(
                    _hint_cell(
                        active_hint or permanent_contracts.get(cid),
                        active=active_hint is not None,
                    ),
                    short_id,
                    faction,
                    ctype,
                    status,
                    pay_str,
                    del_str,
                    key=cid,
                )
            if contracts_table.row_count > 0:
                contracts_table.move_cursor(row=min(prev_c_row, contracts_table.row_count - 1))

        # --- Construction ---
        m_page_size = self._effective_page_size("#construction-table")
        m_total_pages = max(1, math.ceil(len(self._materials) / m_page_size))
        self._construction_page = min(self._construction_page, m_total_pages - 1)
        m_start = self._construction_page * m_page_size
        self._visible_materials = self._materials[m_start : m_start + m_page_size]

        prev_m_row = construction_table.cursor_row if construction_table.row_count > 0 else 0
        wp_label = (
            self._waypoint_symbol
            or (
                str(self._construction.get("symbol"))
                if isinstance(self._construction, dict) and self._construction.get("symbol")
                else ""
            )
            or (
                str(self._ship.get("nav", {}).get("waypointSymbol") or "")
                if self._ship
                else ""
            )
            or "NONE"
        )

        with construction_table.prevent(DataTable.RowHighlighted, DataTable.RowSelected):
            construction_table.clear()
            if not self._construction:
                construction_header.update(f"WAYPOINT CONSTRUCTION // {wp_label}")
                construction_empty.update(f"No active construction site at {wp_label}.")
                construction_empty.remove_class("hidden")
            else:
                is_complete = bool(self._construction.get("isComplete"))
                state_badge = "COMPLETE" if is_complete else "UNDER CONSTRUCTION"
                construction_header.update(
                    _with_page(
                        f"WAYPOINT CONSTRUCTION // {wp_label} [{state_badge}]",
                        self._construction_page,
                        m_total_pages,
                    )
                )
                construction_empty.add_class("hidden")
                permanent_materials = {
                    str(m.get("tradeSymbol") or ""): HINT_LETTERS[idx]
                    for idx, m in enumerate(self._materials)
                    if idx < len(HINT_LETTERS) and m.get("tradeSymbol")
                }
                for mat in self._visible_materials:
                    sym = str(mat.get("tradeSymbol") or "")
                    fulfilled = int(mat.get("fulfilled") or 0)
                    required = int(mat.get("required") or 0)
                    remaining = max(0, required - fulfilled)
                    active_hint = self._material_hints.get(sym)
                    construction_table.add_row(
                        _hint_cell(
                            active_hint or permanent_materials.get(sym),
                            active=active_hint is not None,
                        ),
                        sym,
                        str(fulfilled),
                        str(required),
                        str(remaining),
                        key=sym,
                    )
            if construction_table.row_count > 0:
                construction_table.move_cursor(
                    row=min(prev_m_row, construction_table.row_count - 1)
                )

        self._update_contract_detail_and_buttons()

    def _selected_contract(self) -> dict[str, Any] | None:
        if not self._contracts:
            return None
        table = self.query_one("#contracts-table", DataTable)
        idx = table.cursor_row
        if 0 <= idx < len(self._visible_contracts):
            return self._visible_contracts[idx]
        if self._visible_contracts:
            return self._visible_contracts[0]
        return self._contracts[0]

    def _selected_material(self) -> dict[str, Any] | None:
        if not self._materials:
            return None
        table = self.query_one("#construction-table", DataTable)
        idx = table.cursor_row
        if 0 <= idx < len(self._visible_materials):
            return self._visible_materials[idx]
        if self._visible_materials:
            return self._visible_materials[0]
        return self._materials[0]

    def _ship_cargo_units(self, trade_symbol: str) -> int:
        if not self._ship:
            return 0
        inventory = self._ship.get("cargo", {}).get("inventory", [])
        if not isinstance(inventory, list):
            return 0
        for item in inventory:
            if isinstance(item, dict) and item.get("symbol") == trade_symbol:
                return int(item.get("units") or 0)
        return 0

    def _next_unfulfilled_delivery(self, contract: dict[str, Any]) -> dict[str, Any] | None:
        terms = contract.get("terms", {}) if isinstance(contract.get("terms"), dict) else {}
        delivers = terms.get("deliver", [])
        if not isinstance(delivers, list):
            return None
        for item in delivers:
            if not isinstance(item, dict):
                continue
            req = int(item.get("unitsRequired") or 0)
            ful = int(item.get("unitsFulfilled") or 0)
            if ful < req:
                return item
        return None

    def _all_deliveries_fulfilled(self, contract: dict[str, Any]) -> bool:
        terms = contract.get("terms", {}) if isinstance(contract.get("terms"), dict) else {}
        delivers = terms.get("deliver", [])
        if not isinstance(delivers, list) or not delivers:
            return False
        return all(
            int(item.get("unitsFulfilled") or 0) >= int(item.get("unitsRequired") or 0)
            for item in delivers
            if isinstance(item, dict)
        )

    def _update_contract_detail_and_buttons(self) -> None:
        detail = self.query_one("#contract-detail", Static)
        contract = self._selected_contract()
        ship_docked = bool(
            self._ship and self._ship.get("nav", {}).get("status") == "DOCKED"
        )

        if contract is None:
            detail.update("No active contracts. Dock at a faction waypoint and press [G] Negotiate.")
        else:
            terms = contract.get("terms", {}) if isinstance(contract.get("terms"), dict) else {}
            deadline = str(terms.get("deadline") or "-")
            delivers = terms.get("deliver", [])
            parts: list[str] = [f"ID: {contract.get('id', '-')}  |  DEADLINE: {deadline}"]
            if isinstance(delivers, list):
                for item in delivers:
                    if isinstance(item, dict):
                        parts.append(
                            f"DELIVER {item.get('tradeSymbol', '?')} "
                            f"{item.get('unitsFulfilled', 0)}/{item.get('unitsRequired', 0)} "
                            f"-> {item.get('destinationSymbol', '?')}"
                        )
            detail.update("  ||  ".join(parts))

        can_accept = bool(
            contract and not contract.get("accepted") and not contract.get("fulfilled")
        )
        pending_delivery = (
            self._next_unfulfilled_delivery(contract)
            if contract and contract.get("accepted") and not contract.get("fulfilled")
            else None
        )
        can_deliver = bool(self._ship and pending_delivery is not None)
        can_fulfill = bool(
            contract
            and contract.get("accepted")
            and not contract.get("fulfilled")
            and self._all_deliveries_fulfilled(contract)
        )

        mat = self._selected_material()
        can_supply = bool(
            self._ship
            and self._construction
            and not self._construction.get("isComplete")
            and mat is not None
            and int(mat.get("fulfilled") or 0) < int(mat.get("required") or 0)
        )

        self.query_one("#btn-negotiate", Button).disabled = not ship_docked
        self.query_one("#btn-accept", Button).disabled = not can_accept
        self.query_one("#btn-deliver", Button).disabled = not can_deliver
        self.query_one("#btn-fulfill", Button).disabled = not can_fulfill
        self.query_one("#btn-supply", Button).disabled = not can_supply

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id in ("contracts-table", "construction-table"):
            self._update_contract_detail_and_buttons()

    def action_negotiate(self) -> None:
        if not self._ship:
            return
        if self._ship.get("nav", {}).get("status") != "DOCKED":
            return
        self.post_message(
            self.NegotiateContractRequested(ship_symbol=str(self._ship["symbol"]))
        )

    def action_accept(self) -> None:
        contract = self._selected_contract()
        if not contract or contract.get("accepted") or contract.get("fulfilled"):
            return
        cid = str(contract.get("id") or "")
        if cid:
            self.post_message(self.AcceptContractRequested(contract_id=cid))

    def action_deliver(self) -> None:
        contract = self._selected_contract()
        if not contract or not self._ship:
            return
        if not contract.get("accepted") or contract.get("fulfilled"):
            return
        delivery = self._next_unfulfilled_delivery(contract)
        if not delivery:
            return
        trade_sym = str(delivery.get("tradeSymbol") or "")
        remaining = max(
            1,
            int(delivery.get("unitsRequired") or 0)
            - int(delivery.get("unitsFulfilled") or 0),
        )
        cargo_units = self._ship_cargo_units(trade_sym)
        max_units = min(remaining, cargo_units) if cargo_units > 0 else remaining
        self.post_message(
            self.DeliverContractRequested(
                contract_id=str(contract["id"]),
                ship_symbol=str(self._ship["symbol"]),
                trade_symbol=trade_sym,
                max_units=max_units,
            )
        )

    def action_fulfill(self) -> None:
        contract = self._selected_contract()
        if not contract or not contract.get("accepted") or contract.get("fulfilled"):
            return
        if not self._all_deliveries_fulfilled(contract):
            return
        self.post_message(self.FulfillContractRequested(contract_id=str(contract["id"])))

    def action_supply(self) -> None:
        if not self._ship or not self._construction:
            return
        if self._construction.get("isComplete"):
            return
        mat = self._selected_material()
        if not mat:
            return
        trade_sym = str(mat.get("tradeSymbol") or "")
        remaining = max(
            0, int(mat.get("required") or 0) - int(mat.get("fulfilled") or 0)
        )
        if remaining <= 0:
            return
        wp_sym = (
            str(self._construction.get("symbol") or "")
            or self._waypoint_symbol
            or str(self._ship.get("nav", {}).get("waypointSymbol") or "")
        )
        sys_sym = _system_from_waypoint(wp_sym) or str(
            self._ship.get("nav", {}).get("systemSymbol") or ""
        )
        cargo_units = self._ship_cargo_units(trade_sym)
        max_units = min(remaining, cargo_units) if cargo_units > 0 else remaining
        self.post_message(
            self.SupplyConstructionRequested(
                system_symbol=sys_sym,
                waypoint_symbol=wp_sym,
                ship_symbol=str(self._ship["symbol"]),
                trade_symbol=trade_sym,
                max_units=max_units,
            )
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-negotiate":
            self.action_negotiate()
        elif btn_id == "btn-accept":
            self.action_accept()
        elif btn_id == "btn-deliver":
            self.action_deliver()
        elif btn_id == "btn-fulfill":
            self.action_fulfill()
        elif btn_id == "btn-supply":
            self.action_supply()
