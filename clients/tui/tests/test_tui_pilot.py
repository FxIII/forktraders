"""Async Textual App.run_test() pilot tests for ForkTradersTuiApp."""

from __future__ import annotations

import ast
import copy
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from textual.widgets import ContentSwitcher, Input, Static

from forktraders_tui.app import ForkTradersTuiApp
from forktraders_tui.config import ProfileStore, TuiProfile
from forktraders_tui.events import EventBus, SocketDeparture
from forktraders_tui.ui.modals.amount_modal import AmountModal
from forktraders_tui.ui.modals.confirm_modal import ConfirmModal
from forktraders_tui.ui.modals.flight_mode_modal import FlightModeModal
from forktraders_tui.ui.modals.login_modal import LoginModal
from forktraders_tui.ui.modals.procedure_modal import ProcedureModal
from forktraders_tui.ui.widgets.comms_log import CommsLog
from forktraders_tui.ui.widgets.fleet_roster import FleetRoster
from forktraders_tui.ui.widgets.sector_radar import SectorRadar


def _make_ship(
    symbol: str = "AGENT-1",
    *,
    waypoint: str = "X1-TEST-A1",
    status: str = "DOCKED",
    flight_mode: str = "CRUISE",
    cargo_inventory: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    inv = cargo_inventory if cargo_inventory is not None else [
        {"symbol": "IRON_ORE", "name": "Iron Ore", "description": "Ore", "units": 10}
    ]
    total_units = sum(item.get("units", 0) for item in inv)
    return {
        "symbol": symbol,
        "registration": {"name": symbol, "factionSymbol": "COSMIC", "role": "COMMAND"},
        "nav": {
            "systemSymbol": "X1-TEST",
            "waypointSymbol": waypoint,
            "status": status,
            "flightMode": flight_mode,
            "route": {
                "destination": {"symbol": waypoint, "type": "PLANET", "x": 0, "y": 0},
                "origin": {"symbol": waypoint, "type": "PLANET", "x": 0, "y": 0},
                "departureTime": "2026-01-01T00:00:00Z",
                "arrival": "2026-01-01T00:00:00Z",
            },
        },
        "fuel": {"current": 300, "capacity": 400},
        "cargo": {"capacity": 40, "units": total_units, "inventory": inv},
        "cooldown": {"shipSymbol": symbol, "totalSeconds": 0, "remainingSeconds": 0},
        "frame": {"symbol": "FRAME_FRIGATE", "condition": 0.95},
        "reactor": {"symbol": "REACTOR_FISSION_I", "condition": 1.0},
        "engine": {"symbol": "ENGINE_ION_DRIVE_II", "condition": 0.9},
        "modules": [
            {"symbol": "MODULE_CARGO_HOLD_I", "name": "Cargo Hold I", "capacity": 40}
        ],
        "mounts": [
            {"symbol": "MOUNT_MINING_LASER_I", "name": "Mining Laser I", "strength": 10}
        ],
    }


def _make_mock_client() -> AsyncMock:
    """Create a mocked SpaceTradersClient with stateful ship/agent/market/contract/shipyard data."""
    agent = {
        "symbol": "TESTER",
        "headquarters": "X1-TEST-A1",
        "credits": 150000,
        "startingFaction": "COSMIC",
        "shipCount": 2,
    }
    ships = {
        "TESTER-1": _make_ship("TESTER-1", waypoint="X1-TEST-A1", status="DOCKED"),
        "TESTER-2": _make_ship("TESTER-2", waypoint="X1-TEST-B2", status="IN_ORBIT", cargo_inventory=[]),
    }
    waypoints = [
        {
            "symbol": "X1-TEST-A1",
            "type": "PLANET",
            "x": 0,
            "y": 0,
            "traits": [{"symbol": "MARKETPLACE"}, {"symbol": "SHIPYARD"}],
        },
        {
            "symbol": "X1-TEST-B2",
            "type": "ASTEROID",
            "x": 20,
            "y": -10,
            "traits": [{"symbol": "COMMON_METAL_DEPOSITS"}],
        },
    ]
    market = {
        "symbol": "X1-TEST-A1",
        "exports": [{"symbol": "FUEL", "name": "Fuel"}],
        "imports": [{"symbol": "IRON_ORE", "name": "Iron Ore"}],
        "exchange": [],
        "tradeGoods": [
            {
                "symbol": "FUEL",
                "type": "EXPORT",
                "tradeVolume": 100,
                "supply": "ABUNDANT",
                "purchasePrice": 70,
                "sellPrice": 60,
            },
            {
                "symbol": "IRON_ORE",
                "type": "IMPORT",
                "tradeVolume": 50,
                "supply": "MODERATE",
                "purchasePrice": 120,
                "sellPrice": 100,
            },
        ],
    }
    shipyard = {
        "symbol": "X1-TEST-A1",
        "shipTypes": [{"type": "SHIP_MINING_DRONE"}],
        "ships": [
            {
                "type": "SHIP_MINING_DRONE",
                "name": "Mining Drone",
                "purchasePrice": 45000,
                "supply": "HIGH",
                "frame": {"symbol": "FRAME_DRONE"},
                "engine": {"speed": 15},
            }
        ],
    }
    contracts = [
        {
            "id": "contract-1",
            "factionSymbol": "COSMIC",
            "type": "PROCUREMENT",
            "accepted": False,
            "fulfilled": False,
            "terms": {
                "deadline": "2026-12-31T00:00:00Z",
                "payment": {"onAccepted": 5000, "onFulfilled": 20000},
                "deliver": [
                    {
                        "tradeSymbol": "IRON_ORE",
                        "destinationSymbol": "X1-TEST-A1",
                        "unitsRequired": 10,
                        "unitsFulfilled": 0,
                    }
                ],
            },
        }
    ]

    client = AsyncMock()
    client.token = "test-token"
    client.set_token = lambda tok: setattr(client, "token", tok)
    client.aclose = AsyncMock(return_value=None)

    client.get_my_agent = AsyncMock(side_effect=lambda: copy.deepcopy(agent))
    client.get_my_ships = AsyncMock(side_effect=lambda: [copy.deepcopy(s) for s in ships.values()])
    client.get_ship = AsyncMock(side_effect=lambda sym: copy.deepcopy(ships[sym]))
    client.get_system = AsyncMock(return_value={"symbol": "X1-TEST", "type": "RED_STAR", "x": 0, "y": 0})
    client.get_waypoints = AsyncMock(side_effect=lambda _sys: copy.deepcopy(waypoints))
    client.get_market = AsyncMock(side_effect=lambda _sys, _wp: copy.deepcopy(market))
    client.get_shipyard = AsyncMock(side_effect=lambda _sys, _wp: copy.deepcopy(shipyard))
    client.get_contracts = AsyncMock(side_effect=lambda: copy.deepcopy(contracts))

    async def _orbit(sym: str) -> dict[str, Any]:
        ships[sym]["nav"]["status"] = "IN_ORBIT"
        return {"nav": copy.deepcopy(ships[sym]["nav"])}

    async def _dock(sym: str) -> dict[str, Any]:
        ships[sym]["nav"]["status"] = "DOCKED"
        return {"nav": copy.deepcopy(ships[sym]["nav"])}

    async def _navigate(sym: str, wp: str) -> dict[str, Any]:
        ships[sym]["nav"]["status"] = "IN_TRANSIT"
        ships[sym]["nav"]["waypointSymbol"] = wp
        ships[sym]["nav"]["route"]["destination"]["symbol"] = wp
        return {
            "nav": copy.deepcopy(ships[sym]["nav"]),
            "fuel": copy.deepcopy(ships[sym]["fuel"]),
        }

    async def _patch_nav(sym: str, mode: str) -> dict[str, Any]:
        ships[sym]["nav"]["flightMode"] = mode
        return {"nav": copy.deepcopy(ships[sym]["nav"])}

    async def _extract(sym: str) -> dict[str, Any]:
        ships[sym]["cooldown"]["remainingSeconds"] = 60
        return {
            "cooldown": copy.deepcopy(ships[sym]["cooldown"]),
            "cargo": copy.deepcopy(ships[sym]["cargo"]),
            "extraction": {"shipSymbol": sym, "yield": {"symbol": "IRON_ORE", "units": 4}},
        }

    async def _purchase(sym: str, trade_sym: str, units: int) -> dict[str, Any]:
        agent["credits"] -= 70 * units
        return {
            "agent": copy.deepcopy(agent),
            "cargo": copy.deepcopy(ships[sym]["cargo"]),
            "transaction": {"tradeSymbol": trade_sym, "units": units, "totalPrice": 70 * units},
        }

    async def _sell(sym: str, trade_sym: str, units: int) -> dict[str, Any]:
        agent["credits"] += 100 * units
        return {
            "agent": copy.deepcopy(agent),
            "cargo": copy.deepcopy(ships[sym]["cargo"]),
            "transaction": {"tradeSymbol": trade_sym, "units": units, "totalPrice": 100 * units},
        }

    async def _accept_contract(cid: str) -> dict[str, Any]:
        contracts[0]["accepted"] = True
        agent["credits"] += 5000
        return {"agent": copy.deepcopy(agent), "contract": copy.deepcopy(contracts[0])}

    async def _fulfill_contract(cid: str) -> dict[str, Any]:
        contracts[0]["fulfilled"] = True
        agent["credits"] += 20000
        return {"agent": copy.deepcopy(agent), "contract": copy.deepcopy(contracts[0])}

    async def _purchase_ship(ship_type: str, wp: str) -> dict[str, Any]:
        new_ship = _make_ship("TESTER-3", waypoint=wp, status="DOCKED", cargo_inventory=[])
        ships["TESTER-3"] = new_ship
        agent["credits"] -= 45000
        return {"agent": copy.deepcopy(agent), "ship": copy.deepcopy(new_ship)}

    client.orbit = AsyncMock(side_effect=_orbit)
    client.dock = AsyncMock(side_effect=_dock)
    client.navigate = AsyncMock(side_effect=_navigate)
    client.patch_nav = AsyncMock(side_effect=_patch_nav)
    client.extract = AsyncMock(side_effect=_extract)
    client.purchase = AsyncMock(side_effect=_purchase)
    client.sell = AsyncMock(side_effect=_sell)
    client.accept_contract = AsyncMock(side_effect=_accept_contract)
    client.fulfill_contract = AsyncMock(side_effect=_fulfill_contract)
    client.purchase_ship = AsyncMock(side_effect=_purchase_ship)
    client.get_repair = AsyncMock(return_value={"transaction": {"totalPrice": 1200}})
    client.repair_ship = AsyncMock(
        side_effect=lambda sym: {"agent": copy.deepcopy(agent), "ship": copy.deepcopy(ships[sym])}
    )
    client.get_scrap = AsyncMock(return_value={"transaction": {"totalPrice": 15000}})
    client.scrap_ship = AsyncMock(
        side_effect=lambda sym: {"agent": copy.deepcopy(agent), "transaction": {"totalPrice": 15000}}
    )
    client.transfer = AsyncMock(
        side_effect=lambda sym, trade_sym, units, target: {"cargo": copy.deepcopy(ships[sym]["cargo"])}
    )

    return client


@pytest.mark.asyncio
async def test_startup_configured_profile_loads_fleet_and_logs_events() -> None:
    client = _make_mock_client()
    bus = EventBus()
    profile = TuiProfile(base_url="http://localhost:8080", token="jwt-123", agent_symbol="TESTER")
    app = ForkTradersTuiApp(
        profile=profile,
        client=client,
        event_bus=bus,
        auto_connect_socket=False,
    )

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause()
        assert app.store.agent["symbol"] == "TESTER"
        assert set(app.store.ships.keys()) == {"TESTER-1", "TESTER-2"}
        assert app.store.selected_ship_symbol == "TESTER-1"
        assert app.store.selected_waypoint_symbol == "X1-TEST-A1"

        # SocketDeparture event flows into CommsLog without crashing
        await bus.publish(
            SocketDeparture(
                system_symbol="X1-TEST",
                payload={"shipSymbol": "OTHER-1", "destination": "X1-TEST-B2"},
            )
        )
        await pilot.pause()
        comms = app.query_one("#comms-log", CommsLog)
        assert comms is not None


@pytest.mark.asyncio
async def test_startup_unconfigured_opens_login_modal_and_connects(tmp_path: Path) -> None:
    client = _make_mock_client()
    profile_store = ProfileStore(path=tmp_path / "profile.json", env={})
    empty_profile = TuiProfile(base_url="http://localhost:8080", token="", agent_symbol="")
    app = ForkTradersTuiApp(
        profile=empty_profile,
        profile_store=profile_store,
        client=client,
        auto_connect_socket=False,
    )

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, LoginModal)

        app.screen.query_one("#login-agent-token", Input).value = "fresh-jwt-token"
        await pilot.click("#btn-login-submit")
        await pilot.pause()

        assert not isinstance(app.screen, LoginModal)
        assert app.profile.token == "fresh-jwt-token"
        assert profile_store.load().token == "fresh-jwt-token"
        assert app.store.agent["symbol"] == "TESTER"
        client.get_my_agent.assert_awaited()


@pytest.mark.asyncio
async def test_ship_waypoint_selection_and_bridge_commands() -> None:
    client = _make_mock_client()
    profile = TuiProfile(base_url="http://localhost:8080", token="jwt-123", agent_symbol="TESTER")
    app = ForkTradersTuiApp(profile=profile, client=client, auto_connect_socket=False)

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause()

        # Select second ship via FleetRoster message
        app.post_message(FleetRoster.ShipSelected("TESTER-2"))
        await pilot.pause()
        await pilot.pause()
        assert app.store.selected_ship_symbol == "TESTER-2"

        # Select back to TESTER-1 and select destination waypoint X1-TEST-B2
        app.post_message(FleetRoster.ShipSelected("TESTER-1"))
        await pilot.pause()
        await pilot.pause()
        app.post_message(SectorRadar.WaypointSelected("X1-TEST-B2"))
        await pilot.pause()
        assert app.store.selected_ship_symbol == "TESTER-1"
        assert app.store.selected_waypoint_symbol == "X1-TEST-B2"

        # Orbit (o), Navigate (#cmd-navigate button), Extract (e), Dock (d)
        await pilot.press("o")
        await pilot.pause()
        client.orbit.assert_awaited_once_with("TESTER-1")
        assert app.store.ships["TESTER-1"]["nav"]["status"] == "IN_ORBIT"

        await pilot.click("#cmd-navigate")
        await pilot.pause()
        client.navigate.assert_awaited_once_with("TESTER-1", "X1-TEST-B2")
        assert app.store.ships["TESTER-1"]["nav"]["waypointSymbol"] == "X1-TEST-B2"

        await pilot.press("e")
        await pilot.pause()
        client.extract.assert_awaited_once_with("TESTER-1")

        await pilot.press("d")
        await pilot.pause()
        client.dock.assert_awaited_once_with("TESTER-1")
        assert app.store.ships["TESTER-1"]["nav"]["status"] == "DOCKED"

        # FlightModeModal via 'm' hotkey
        await pilot.press("m")
        await pilot.pause()
        assert isinstance(app.screen, FlightModeModal)
        await pilot.press("b")  # BURN
        await pilot.pause()
        client.patch_nav.assert_awaited_once_with("TESTER-1", "BURN")


@pytest.mark.asyncio
async def test_tabs_market_contracts_and_shipyard_actions() -> None:
    client = _make_mock_client()
    profile = TuiProfile(base_url="http://localhost:8080", token="jwt-123", agent_symbol="TESTER")
    app = ForkTradersTuiApp(profile=profile, client=client, auto_connect_socket=False)

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause()
        switcher = app.query_one("#right-pane", ContentSwitcher)
        assert switcher.current == "ops-view"

        # [2] Market & Cargo: Buy via AmountModal
        await pilot.press("2")
        await pilot.pause()
        assert switcher.current == "market-view"

        await pilot.click("#btn-buy")
        await pilot.pause()
        assert isinstance(app.screen, AmountModal)
        app.screen.query_one("#amount-input", Input).value = "5"
        await pilot.click("#btn-confirm")
        await pilot.pause()
        client.purchase.assert_awaited_once_with("TESTER-1", "FUEL", 5)

        # Sell via AmountModal
        await pilot.click("#btn-sell")
        await pilot.pause()
        assert isinstance(app.screen, AmountModal)
        app.screen.query_one("#amount-input", Input).value = "4"
        await pilot.click("#btn-confirm")
        await pilot.pause()
        client.sell.assert_awaited_once_with("TESTER-1", "IRON_ORE", 4)

        # [3] Contracts: Accept
        await pilot.press("3")
        await pilot.pause()
        assert switcher.current == "contract-view"
        await pilot.click("#btn-accept")
        await pilot.pause()
        client.accept_contract.assert_awaited_once_with("contract-1")

        # [4] Shipyard & Fit: Repair Quote & Buy Ship
        await pilot.press("4")
        await pilot.pause()
        assert switcher.current == "shipyard-view"

        await pilot.click("#btn-repair-quote")
        await pilot.pause()
        client.get_repair.assert_awaited_once_with("TESTER-1")

        await pilot.click("#btn-buy-ship")
        await pilot.pause()
        client.purchase_ship.assert_awaited_once_with("SHIP_MINING_DRONE", "X1-TEST-A1")

        # Back to [1] Ops
        await pilot.press("1")
        await pilot.pause()
        assert switcher.current == "ops-view"


@pytest.mark.asyncio
async def test_attach_pause_and_detach_ship_procedure_via_modal(tmp_path: Path) -> None:
    proc_file = tmp_path / "auto_miner.py"
    proc_file.write_text(
        """
class AutoMiner:
    name = "AutoMiner"

    def __init__(self) -> None:
        self._state = "INIT"

    @property
    def state_label(self) -> str:
        return self._state

    async def on_start(self, ctx) -> None:
        self._state = "MINING"
        await ctx.log("AutoMiner started")

    async def on_event(self, event, ctx) -> None:
        self._state = "EVENT_SEEN"

    async def on_stop(self, ctx) -> None:
        self._state = "STOPPED"
""",
        encoding="utf-8",
    )

    client = _make_mock_client()
    profile = TuiProfile(base_url="http://localhost:8080", token="jwt-123", agent_symbol="TESTER")
    app = ForkTradersTuiApp(profile=profile, client=client, auto_connect_socket=False)

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause()

        # Open ProcedureModal with [a] and attach our .py script
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, ProcedureModal)

        app.screen.query_one("#proc-path-input", Input).value = str(proc_file)
        await pilot.click("#btn-attach")
        await pilot.pause()

        assert not isinstance(app.screen, ProcedureModal)
        assert app.procedure_runner.is_active("TESTER-1") is True
        proc_name, state_label, is_active = app.procedure_runner.status_for("TESTER-1")
        assert proc_name == "AutoMiner"
        assert state_label == "MINING"
        assert is_active is True

        # Manual command pauses the active procedure before executing
        await pilot.press("o")
        await pilot.pause()
        assert app.procedure_runner.is_paused("TESTER-1") is True
        client.orbit.assert_awaited_once_with("TESTER-1")

        # Open ProcedureModal again and detach
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, ProcedureModal)
        await pilot.click("#btn-detach")
        await pilot.pause()

        from forktraders_tui.procedures.protocol import ManualProcedure

        assert isinstance(app.procedure_runner.get_procedure("TESTER-1"), ManualProcedure)
        assert app.procedure_runner.is_active("TESTER-1") is False
        assert app.procedure_runner.status_for("TESTER-1") == (None, "MANUAL", False)


def test_zero_forktraders_server_imports_in_tui_src() -> None:
    """Ensure clients/tui/src/ never imports from the server package `forktraders`."""
    src_root = Path(__file__).resolve().parents[1] / "src" / "forktraders_tui"
    assert src_root.is_dir()

    py_files = sorted(src_root.rglob("*.py"))
    assert len(py_files) > 0

    violations: list[str] = []
    for path in py_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "forktraders" or alias.name.startswith("forktraders."):
                        violations.append(f"{path}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "forktraders" or mod.startswith("forktraders."):
                    violations.append(f"{path}: from {mod} import ...")

    assert violations == [], f"Forbidden server imports found: {violations}"


@pytest.mark.asyncio
async def test_navigate_chord_including_page_2_hint_without_turning_page() -> None:
    client = _make_mock_client()
    many_waypoints = [
        {
            "symbol": f"X1-TEST-W{i}",
            "type": "PLANET" if i == 1 else "ASTEROID",
            "x": i * 5,
            "y": i * 3,
            "traits": [{"symbol": "MARKETPLACE"}] if i == 1 else [],
        }
        for i in range(1, 9)
    ]
    # Place TESTER-1 in orbit at X1-TEST-W1
    base_ships = await client.get_my_ships()
    base_ships[0]["nav"]["waypointSymbol"] = "X1-TEST-W1"
    base_ships[0]["nav"]["status"] = "IN_ORBIT"
    client.get_my_ships = AsyncMock(side_effect=lambda: copy.deepcopy(base_ships))
    client.get_waypoints = AsyncMock(side_effect=lambda _sys: copy.deepcopy(many_waypoints))

    profile = TuiProfile(base_url="http://localhost:8080", token="jwt-123", agent_symbol="TESTER")
    app = ForkTradersTuiApp(profile=profile, client=client, auto_connect_socket=False)

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause()
        radar = app.query_one("#sector-radar", SectorRadar)
        radar._page_size = 4
        radar.update_from_store(app.store)
        await pilot.pause()

        # Page 1 has W1 (PLANET, fixed 'a', excluded), W2 (Xa), W3 (Xb), W4 (Xc).
        # Page 2 has W5 (Xd), W6 (Xe), W7 (Xf), W8 (Xg).
        await pilot.press("n")
        await pilot.pause()
        assert app._chord_state == "CHOOSING_TARGET"
        bar = app.query_one("#command-bar", Static)
        assert "NAVIGATE" in str(bar.render())
        assert "1/2" in str(bar.render())

        # Press 'X' then 'd' (quadrant X asteroid on page 2) directly without pressing Space
        await pilot.press("X")
        await pilot.pause()
        assert app._chord_prefix == "X"
        await pilot.press("d")
        await pilot.pause()
        client.navigate.assert_awaited_once_with("TESTER-1", "X1-TEST-W5")
        assert app._chord_state == "IDLE"
        assert radar._hints == {}


@pytest.mark.asyncio
async def test_space_pagination_wraps_1_of_2_to_2_of_2_to_1_of_2() -> None:
    client = _make_mock_client()
    many_waypoints = [
        {"symbol": f"X1-TEST-W{i}", "type": "ASTEROID", "x": i * 5, "y": 0, "traits": []}
        for i in range(1, 9)
    ]
    client.get_waypoints = AsyncMock(side_effect=lambda _sys: copy.deepcopy(many_waypoints))

    profile = TuiProfile(base_url="http://localhost:8080", token="jwt-123", agent_symbol="TESTER")
    app = ForkTradersTuiApp(profile=profile, client=client, auto_connect_socket=False)

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause()
        radar = app.query_one("#sector-radar", SectorRadar)
        radar._page_size = 4
        radar.update_from_store(app.store)
        await pilot.pause()

        header = radar.query_one("#waypoints-header", Static)
        assert "(1/2)" in str(header.render())

        await pilot.press("space")
        await pilot.pause()
        assert "(2/2)" in str(header.render())

        await pilot.press("space")
        await pilot.pause()
        assert "(1/2)" in str(header.render())

        # Also test Space while in an active chord
        await pilot.press("n")
        await pilot.pause()
        bar = app.query_one("#command-bar", Static)
        assert "pag 1/2" in str(bar.render())

        await pilot.press("space")
        await pilot.pause()
        assert "pag 2/2" in str(bar.render())

        await pilot.press("space")
        await pilot.pause()
        assert "pag 1/2" in str(bar.render())

        await pilot.press("escape")
        await pilot.pause()
        assert app._chord_state == "IDLE"


@pytest.mark.asyncio
async def test_market_buy_chord_bam_and_ban_shortcuts() -> None:
    client = _make_mock_client()
    profile = TuiProfile(base_url="http://localhost:8080", token="jwt-123", agent_symbol="TESTER")
    app = ForkTradersTuiApp(profile=profile, client=client, auto_connect_socket=False)

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause()
        await pilot.press("2")
        await pilot.pause()

        # bam<Enter>: Buy -> 'a' (FUEL) -> 'm' (Max = 30 free cargo) -> Enter
        await pilot.press("b")
        await pilot.pause()
        assert app._chord_state == "CHOOSING_TARGET"

        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, AmountModal)

        await pilot.press("m")
        await pilot.pause()
        assert app.screen.query_one("#amount-input", Input).value == "30"

        await pilot.press("enter")
        await pilot.pause()
        assert not isinstance(app.screen, AmountModal)
        client.purchase.assert_awaited_with("TESTER-1", "FUEL", 30)

        # ban<Enter>: Buy -> 'a' (FUEL) -> 'n' (Min = 1) -> Enter
        await pilot.press("b")
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, AmountModal)

        await pilot.press("m")
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
        assert app.screen.query_one("#amount-input", Input).value == "1"

        await pilot.press("enter")
        await pilot.pause()
        assert not isinstance(app.screen, AmountModal)
        client.purchase.assert_awaited_with("TESTER-1", "FUEL", 1)
        assert client.purchase.await_count == 2


@pytest.mark.asyncio
async def test_tab_keys_1_to_4_interrupt_active_chord() -> None:
    client = _make_mock_client()
    profile = TuiProfile(base_url="http://localhost:8080", token="jwt-123", agent_symbol="TESTER")
    app = ForkTradersTuiApp(profile=profile, client=client, auto_connect_socket=False)

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause()
        switcher = app.query_one("#right-pane", ContentSwitcher)
        radar = app.query_one("#sector-radar", SectorRadar)

        # Start navigate chord on ops-view, then interrupt with '2'
        await pilot.press("n")
        await pilot.pause()
        assert app._chord_state == "CHOOSING_TARGET"
        assert radar._hints != {}

        await pilot.press("2")
        await pilot.pause()
        assert switcher.current == "market-view"
        assert app._chord_state == "IDLE"
        assert radar._hints == {}

        # Start buy chord on market-view, then interrupt with '4'
        await pilot.press("b")
        await pilot.pause()
        assert app._chord_state == "CHOOSING_TARGET"

        await pilot.press("4")
        await pilot.pause()
        assert switcher.current == "shipyard-view"
        assert app._chord_state == "IDLE"


@pytest.mark.asyncio
async def test_shipyard_scrap_uppercase_X_confirm_y_and_n() -> None:
    client = _make_mock_client()
    profile = TuiProfile(base_url="http://localhost:8080", token="jwt-123", agent_symbol="TESTER")
    app = ForkTradersTuiApp(profile=profile, client=client, auto_connect_socket=False)

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause()
        await pilot.press("4")
        await pilot.pause()

        # Lowercase 'x' must NOT trigger scrap or confirmation
        await pilot.press("x")
        await pilot.pause()
        assert app._chord_state == "IDLE"
        client.scrap_ship.assert_not_awaited()

        # Uppercase 'X' opens ConfirmModal, 'n' cancels
        await pilot.press("X")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmModal)

        await pilot.press("n")
        await pilot.pause()
        assert not isinstance(app.screen, ConfirmModal)
        client.scrap_ship.assert_not_awaited()

        # Uppercase 'X' followed by 'y' executes scrap_ship
        await pilot.press("X")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmModal)

        await pilot.press("y")
        await pilot.pause()
        assert not isinstance(app.screen, ConfirmModal)
        client.scrap_ship.assert_awaited_once_with("TESTER-1")


@pytest.mark.asyncio
async def test_shipyard_outfit_install_and_remove_chords() -> None:
    client = _make_mock_client()
    client.install_module = AsyncMock(return_value={})
    client.install_mount = AsyncMock(return_value={})
    client.remove_module = AsyncMock(return_value={})
    client.remove_mount = AsyncMock(return_value={})

    profile = TuiProfile(base_url="http://localhost:8080", token="jwt-123", agent_symbol="TESTER")
    app = ForkTradersTuiApp(profile=profile, client=client, auto_connect_socket=False)

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause()
        ship = app.store.ships["TESTER-1"]
        ship["modules"] = [{"symbol": "MODULE_CARGO_HOLD_I", "name": "Cargo Hold I", "capacity": 15}]
        ship["mounts"] = [{"symbol": "MOUNT_MINING_LASER_I", "name": "Mining Laser I", "strength": 3}]
        ship["cargo"] = {
            "capacity": 40,
            "units": 2,
            "inventory": [
                {"symbol": "MODULE_WARP_DRIVE_I", "name": "Warp Drive I", "units": 1},
                {"symbol": "MOUNT_SURVEYOR_I", "name": "Surveyor I", "units": 1},
            ],
        }
        app._refresh_all_views()
        await pilot.press("4")
        await pilot.pause()

        # 'i' + 'a' installs first available item from cargo (MODULE_WARP_DRIVE_I)
        await pilot.press("i")
        await pilot.pause()
        assert app._chord_verb == "install"
        await pilot.press("a")
        await pilot.pause()
        client.install_module.assert_awaited_once_with("TESTER-1", "MODULE_WARP_DRIVE_I")

        # 'i' + 'b' installs second available item from cargo (MOUNT_SURVEYOR_I)
        await pilot.press("i")
        await pilot.pause()
        await pilot.press("b")
        await pilot.pause()
        client.install_mount.assert_awaited_once_with("TESTER-1", "MOUNT_SURVEYOR_I")

        # 'u' + 'a' removes first installed item (MODULE_CARGO_HOLD_I)
        await pilot.press("u")
        await pilot.pause()
        assert app._chord_verb == "remove"
        await pilot.press("a")
        await pilot.pause()
        client.remove_module.assert_awaited_once_with("TESTER-1", "MODULE_CARGO_HOLD_I")

        # 'u' + 'b' removes second installed item (MOUNT_MINING_LASER_I)
        await pilot.press("u")
        await pilot.pause()
        await pilot.press("b")
        await pilot.pause()
        client.remove_mount.assert_awaited_once_with("TESTER-1", "MOUNT_MINING_LASER_I")


@pytest.mark.asyncio
async def test_fleet_chord_f_plus_hint_switches_ship() -> None:
    client = _make_mock_client()
    profile = TuiProfile(base_url="http://localhost:8080", token="jwt-123", agent_symbol="TESTER")
    app = ForkTradersTuiApp(profile=profile, client=client, auto_connect_socket=False)

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause()
        assert app.store.selected_ship_symbol == "TESTER-1"
        fleet = app.query_one("#fleet-roster", FleetRoster)

        await pilot.press("f")
        await pilot.pause()
        assert app._chord_state == "CHOOSING_TARGET"
        assert fleet._hints == {"TESTER-1": "a", "TESTER-2": "b"}

        await pilot.press("b")
        await pilot.pause()
        await pilot.pause()
        assert app.store.selected_ship_symbol == "TESTER-2"
        assert app._chord_state == "IDLE"
        assert fleet._hints == {}


@pytest.mark.asyncio
async def test_global_bridge_keys_and_navigate_from_market_tab() -> None:
    client = _make_mock_client()
    profile = TuiProfile(base_url="http://localhost:8080", token="jwt-123", agent_symbol="TESTER")
    app = ForkTradersTuiApp(profile=profile, client=client, auto_connect_socket=False)

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause()
        switcher = app.query_one("#right-pane", ContentSwitcher)
        radar = app.query_one("#sector-radar", SectorRadar)

        await pilot.press("2")
        await pilot.pause()
        assert switcher.current == "market-view"

        await pilot.press("o")
        await pilot.pause()
        client.orbit.assert_awaited_once_with("TESTER-1")

        await pilot.press("y")
        await pilot.pause()
        client.survey.assert_awaited_once_with("TESTER-1")

        await pilot.press("d")
        await pilot.pause()
        client.dock.assert_awaited_once_with("TESTER-1")

        await pilot.press("r")
        await pilot.pause()
        client.refuel.assert_awaited_once_with("TESTER-1", units=None, from_cargo=None)

        await pilot.press("j")
        await pilot.pause()
        assert isinstance(app.screen, AmountModal)
        await pilot.press("escape")
        await pilot.pause()

        await pilot.press("n")
        await pilot.pause()
        assert switcher.current == "ops-view"
        assert app._chord_state == "CHOOSING_TARGET"
        assert radar._hints != {}


@pytest.mark.asyncio
async def test_contracts_and_shipyard_conflict_free_keys() -> None:
    client = _make_mock_client()
    profile = TuiProfile(base_url="http://localhost:8080", token="jwt-123", agent_symbol="TESTER")
    app = ForkTradersTuiApp(profile=profile, client=client, auto_connect_socket=False)

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause()

        await pilot.press("3")
        await pilot.pause()
        await pilot.press("v")
        await pilot.pause()
        client.accept_contract.assert_awaited_once_with("contract-1")

        await pilot.press("l")
        await pilot.pause()
        assert isinstance(app.screen, AmountModal)
        await pilot.press("escape")
        await pilot.pause()

        await pilot.press("4")
        await pilot.pause()
        await pilot.press("v")
        await pilot.pause()
        client.get_repair.assert_awaited_once_with("TESTER-1")

        await pilot.press("h")
        await pilot.pause()
        client.repair_ship.assert_awaited_once_with("TESTER-1")
