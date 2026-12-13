"""Contracts & Waypoint Construction view widget for ForkTraders TUI."""

from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, DataTable, Static


def _system_from_waypoint(waypoint_symbol: str) -> str:
    parts = waypoint_symbol.split("-")
    if len(parts) >= 2:
        return f"{parts[0]}-{parts[1]}"
    return ""


class ContractView(Vertical):
    """Displays agent contracts and current waypoint JumpGate construction status."""

    BINDINGS = [
        Binding("g", "negotiate", "Negotiate", show=False),
        Binding("a", "accept", "Accept", show=False),
        Binding("d", "deliver", "Deliver", show=False),
        Binding("f", "fulfill", "Fulfill", show=False),
        Binding("u", "supply", "Supply", show=False),
    ]

    DEFAULT_CSS = """
    ContractView {
        height: 1fr;
        padding: 0 1;
        background: #090d0c;
        color: #39ff9c;
    }

    ContractView .section-panel {
        height: 1fr;
        background: #0f1714;
        border: tall #1f3b2f;
        padding: 0 1;
        margin-bottom: 1;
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
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._contracts: list[dict[str, Any]] = []
        self._ship: dict[str, Any] | None = None
        self._construction: dict[str, Any] | None = None
        self._waypoint_symbol: str | None = None
        self._materials: list[dict[str, Any]] = []

    def compose(self) -> ComposeResult:
        with Vertical(classes="section-panel", id="contracts-panel"):
            yield Static("AGENT CONTRACTS", classes="section-title", id="contracts-header")
            yield DataTable(id="contracts-table", cursor_type="row")
            yield Static("Select a contract to inspect delivery terms.", id="contract-detail")
            with Horizontal(classes="action-bar", id="contracts-actions"):
                yield Button("[G] Negotiate", id="btn-negotiate", disabled=True)
                yield Button("[A] Accept", id="btn-accept", variant="success", disabled=True)
                yield Button("[D] Deliver", id="btn-deliver", variant="primary", disabled=True)
                yield Button("[F] Fulfill", id="btn-fulfill", variant="warning", disabled=True)

        with Vertical(classes="section-panel", id="construction-panel"):
            yield Static("WAYPOINT CONSTRUCTION // NONE", classes="section-title", id="construction-header")
            yield Static(
                "No active construction site at the current waypoint.",
                id="construction-empty",
            )
            yield DataTable(id="construction-table", cursor_type="row")
            with Horizontal(classes="action-bar", id="construction-actions"):
                yield Button("[U] Supply", id="btn-supply", variant="success", disabled=True)

    def on_mount(self) -> None:
        contracts_table = self.query_one("#contracts-table", DataTable)
        contracts_table.add_columns("ID", "FACTION", "TYPE", "STATUS", "PAY (ACC/FUL)", "DELIVERY")

        construction_table = self.query_one("#construction-table", DataTable)
        construction_table.add_columns("MATERIAL", "FULFILLED", "REQUIRED", "REMAINING")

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
        self._contracts = list(contracts)
        self._ship = ship
        self._construction = construction
        self._waypoint_symbol = waypoint_symbol
        if self.is_mounted:
            self._render_state()

    def _render_state(self) -> None:
        contracts_table = self.query_one("#contracts-table", DataTable)
        construction_table = self.query_one("#construction-table", DataTable)
        construction_header = self.query_one("#construction-header", Static)
        construction_empty = self.query_one("#construction-empty", Static)

        contracts_table.clear()
        for contract in self._contracts:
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
            contracts_table.add_row(short_id, faction, ctype, status, pay_str, del_str, key=cid)

        # --- Construction ---
        construction_table.clear()
        self._materials = []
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

        if not self._construction:
            construction_header.update(f"WAYPOINT CONSTRUCTION // {wp_label}")
            construction_empty.update(f"No active construction site at {wp_label}.")
            construction_empty.remove_class("hidden")
        else:
            is_complete = bool(self._construction.get("isComplete"))
            state_badge = "COMPLETE" if is_complete else "UNDER CONSTRUCTION"
            construction_header.update(f"WAYPOINT CONSTRUCTION // {wp_label} [{state_badge}]")
            construction_empty.add_class("hidden")
            materials = self._construction.get("materials", [])
            if isinstance(materials, list):
                for mat in materials:
                    if not isinstance(mat, dict):
                        continue
                    sym = str(mat.get("tradeSymbol") or "")
                    if not sym:
                        continue
                    fulfilled = int(mat.get("fulfilled") or 0)
                    required = int(mat.get("required") or 0)
                    remaining = max(0, required - fulfilled)
                    self._materials.append(mat)
                    construction_table.add_row(
                        sym,
                        str(fulfilled),
                        str(required),
                        str(remaining),
                        key=sym,
                    )

        self._update_contract_detail_and_buttons()

    def _selected_contract(self) -> dict[str, Any] | None:
        if not self._contracts:
            return None
        table = self.query_one("#contracts-table", DataTable)
        idx = table.cursor_row
        if 0 <= idx < len(self._contracts):
            return self._contracts[idx]
        return self._contracts[0]

    def _selected_material(self) -> dict[str, Any] | None:
        if not self._materials:
            return None
        table = self.query_one("#construction-table", DataTable)
        idx = table.cursor_row
        if 0 <= idx < len(self._materials):
            return self._materials[idx]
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
