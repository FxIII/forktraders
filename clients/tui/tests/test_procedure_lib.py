"""Unit tests for ProcedureContext extensions and procedures.lib helpers."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from forktraders_tui.events import EventBus
from forktraders_tui.procedures.lib import (
    cargo_free,
    choose_flight_mode,
    find_nearest_marketplace,
    find_nearest_refuel,
    has_mount,
    is_stripped,
    pick_best_asteroid,
    pick_best_survey,
    plan_in_transit_speedup,
    sellable_cargo,
)
from forktraders_tui.procedures.protocol import ProcedureContext, ProcedureRunner
from forktraders_tui.store import StateStore


class _DummyClient:
    pass


def _make_waypoints() -> list[dict[str, Any]]:
    return [
        {"symbol": "SYS-A1", "type": "PLANET", "x": 0, "y": 0, "traits": [{"symbol": "MARKETPLACE"}]},
        {"symbol": "SYS-A2", "type": "PLANET", "x": 100, "y": 0, "traits": [{"symbol": "MARKETPLACE"}]},
        {
            "symbol": "SYS-AST1",
            "type": "ASTEROID",
            "x": 20,
            "y": 0,
            "traits": [{"symbol": "COMMON_METAL_DEPOSITS"}],
            "modifiers": [{"symbol": "STRIPPED"}],
        },
        {
            "symbol": "SYS-AST2",
            "type": "ENGINEERED_ASTEROID",
            "x": 40,
            "y": 0,
            "traits": [{"symbol": "PRECIOUS_METAL_DEPOSITS"}],
            "modifiers": [],
        },
    ]


def test_choose_flight_mode_handles_probe_and_fuel_levels() -> None:
    probe = {"fuel": {"current": 0, "capacity": 0}}
    assert choose_flight_mode(probe, 200.0) == "BURN"
    assert choose_flight_mode(probe, 200.0, prefer_fast=False) == "CRUISE"

    low_fuel = {"fuel": {"current": 15, "capacity": 100}}
    assert choose_flight_mode(low_fuel, 50.0) == "DRIFT"
    assert choose_flight_mode({"fuel": {"current": 60, "capacity": 100}}, 50.0) == "CRUISE"
    assert choose_flight_mode({"fuel": {"current": 120, "capacity": 200}}, 50.0) == "BURN"


def test_plan_in_transit_speedup_drift_to_cruise_and_cruise_to_burn() -> None:
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    waypoints = _make_waypoints()

    # 100u route taking 100s in DRIFT, 30 fuel available (reserve 1 -> 29 max range for CRUISE)
    ship_drift = {
        "nav": {
            "status": "IN_TRANSIT",
            "flightMode": "DRIFT",
            "route": {
                "origin": {"symbol": "SYS-A1"},
                "destination": {"symbol": "SYS-A2"},
                "departureTime": now.isoformat(),
                "arrival": (now + timedelta(seconds=100)).isoformat(),
            },
        },
        "fuel": {"current": 30, "capacity": 100},
    }
    plan = plan_in_transit_speedup(ship_drift, waypoints, target_mode="CRUISE", now=now)
    assert plan is not None
    assert plan.target_mode == "CRUISE"
    assert 70.0 <= plan.wait_seconds <= 72.0
    assert plan.estimated_extra_fuel <= 29

    # 100u route taking 40s in CRUISE, 41 fuel available (reserve 1 -> 40 -> 20u BURN range)
    ship_cruise = {
        "nav": {
            "status": "IN_TRANSIT",
            "flightMode": "CRUISE",
            "route": {
                "origin": {"symbol": "SYS-A1"},
                "destination": {"symbol": "SYS-A2"},
                "departureTime": now.isoformat(),
                "arrival": (now + timedelta(seconds=40)).isoformat(),
            },
        },
        "fuel": {"current": 41, "capacity": 100},
    }
    burn_plan = plan_in_transit_speedup(ship_cruise, waypoints, target_mode="BURN", now=now)
    assert burn_plan is not None
    assert burn_plan.target_mode == "BURN"
    assert 31.0 <= burn_plan.wait_seconds <= 33.0
    assert burn_plan.estimated_extra_fuel <= 40

    # Probe cannot use speedup
    probe_transit = {**ship_drift, "fuel": {"current": 0, "capacity": 0}}
    assert plan_in_transit_speedup(probe_transit, waypoints, target_mode="CRUISE", now=now) is None


def test_find_nearest_refuel_and_marketplace() -> None:
    waypoints = _make_waypoints()
    ship = {"nav": {"waypointSymbol": "SYS-AST1"}}

    # SYS-A1 is 20u away, SYS-A2 is 80u away, but SYS-A2 is known to sell FUEL
    markets = {"SYS-A2": {"tradeGoods": [{"symbol": "FUEL"}]}}
    refuel_wp = find_nearest_refuel(ship, waypoints, markets=markets)
    assert refuel_wp is not None
    assert refuel_wp["symbol"] == "SYS-A2"

    # Without market intel, picks closest MARKETPLACE (SYS-A1)
    assert find_nearest_refuel(ship, waypoints, markets=None)["symbol"] == "SYS-A1"

    # Marketplace buying IRON_ORE
    markets_goods = {"SYS-A2": {"imports": [{"symbol": "IRON_ORE"}]}}
    buyer = find_nearest_marketplace(ship, waypoints, markets=markets_goods, buying_symbol="IRON_ORE")
    assert buyer is not None
    assert buyer["symbol"] == "SYS-A2"


def test_mining_and_cargo_helpers() -> None:
    waypoints = _make_waypoints()
    ship = {
        "nav": {"waypointSymbol": "SYS-A1"},
        "cargo": {
            "capacity": 40,
            "units": 10,
            "inventory": [
                {"symbol": "IRON_ORE", "units": 6},
                {"symbol": "ANTIMATTER", "units": 4},
            ],
        },
        "mounts": [{"symbol": "MOUNT_MINING_LASER_I"}],
    }
    assert cargo_free(ship) == 30
    assert has_mount(ship, "MOUNT_MINING_LASER_") is True
    assert is_stripped(waypoints[2]) is True
    assert is_stripped(waypoints[3]) is False

    best_ast = pick_best_asteroid(ship, waypoints)
    assert best_ast is not None
    assert best_ast["symbol"] == "SYS-AST2"

    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    surveys = [
        {
            "symbol": "SYS-AST2",
            "expiration": (now - timedelta(seconds=10)).isoformat(),
            "size": "LARGE",
            "deposits": [{"symbol": "GOLD_ORE"}],
        },
        {
            "symbol": "SYS-AST2",
            "expiration": (now + timedelta(minutes=5)).isoformat(),
            "size": "MODERATE",
            "deposits": [{"symbol": "IRON_ORE"}, {"symbol": "GOLD_ORE"}],
        },
    ]
    chosen = pick_best_survey(surveys, "SYS-AST2", preferred_goods={"GOLD_ORE"}, now=now)
    assert chosen is not None
    assert chosen["size"] == "MODERATE"

    market = {"imports": [{"symbol": "IRON_ORE"}]}
    assert sellable_cargo(ship, market, keep_symbols={"ANTIMATTER"}) == [("IRON_ORE", 6)]


class _DummyProc:
    name = "dummy"
    state_label = "RUNNING"

    async def on_start(self, ctx: ProcedureContext) -> None:
        return None

    async def on_event(self, event: Any, ctx: ProcedureContext) -> None:
        return None

    async def on_stop(self, ctx: ProcedureContext) -> None:
        return None


@pytest.mark.asyncio
async def test_procedure_context_params_and_scheduled_cancellation() -> None:
    bus = EventBus()
    store = StateStore(_DummyClient(), bus)  # type: ignore[arg-type]
    store.ships["SHIP-1"] = {"symbol": "SHIP-1", "nav": {"systemSymbol": "SYS"}}
    runner = ProcedureRunner(store, bus)

    fired = False

    async def _cb(_ctx: ProcedureContext) -> None:
        nonlocal fired
        fired = True

    proc = _DummyProc()
    await runner.attach("SHIP-1", proc, params={"target": "SYS-AST2"})
    entry = runner._entries["SHIP-1"]
    assert entry.context.params == {"target": "SYS-AST2"}
    assert entry.context.ships == store.ships
    assert entry.context.ship.nav.systemSymbol == "SYS"
    assert entry.context.markets == store.markets

    entry.context.schedule_after(0.5, _cb)
    assert len(entry.context._scheduled_tasks) == 1

    await runner.pause_for_manual("SHIP-1")
    await asyncio.sleep(0)
    assert len(entry.context._scheduled_tasks) == 0
    assert fired is False

    await runner.shutdown()


def test_discover_user_procedures_and_builtins(tmp_path: Any) -> None:
    from forktraders_tui.procedures.builtins import create_builtin_procedure, list_builtin_procedures
    from forktraders_tui.procedures.loader import discover_user_procedures

    (tmp_path / "b_proc.py").write_text("# b", encoding="utf-8")
    (tmp_path / "a_proc.py").write_text("# a", encoding="utf-8")
    (tmp_path / "_helper.py").write_text("# ignored", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("ignored", encoding="utf-8")

    found = discover_user_procedures(tmp_path)
    assert [p.name for p in found] == ["a_proc.py", "b_proc.py"]

    builtins = {b.name for b in list_builtin_procedures()}
    assert {"auto_miner", "auto_siphoner", "probe_scout"} <= builtins
    miner = create_builtin_procedure("auto_miner")
    assert miner.name == "auto_miner"
    siphoner = create_builtin_procedure("auto_siphoner")
    assert siphoner.name == "auto_siphoner"
    scout = create_builtin_procedure("probe_scout")
    assert scout.name == "probe_scout"


def test_seed_default_procedures_does_not_overwrite_and_resolve_editor(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from forktraders_tui.procedures.loader import (
        load_procedure_from_file,
        resolve_editor,
        seed_default_procedures,
    )

    custom = tmp_path / "auto_miner.py"
    custom.write_text("# user edited\n", encoding="utf-8")

    created = seed_default_procedures(tmp_path)
    created_names = {p.name for p in created}
    assert created_names == {"auto_siphoner.py", "auto_stack.py", "probe_scout.py"}
    assert custom.read_text(encoding="utf-8") == "# user edited\n"
    assert load_procedure_from_file(tmp_path / "probe_scout.py").name == "probe_scout"

    monkeypatch.setenv("VISUAL", "nvim -u NONE")
    assert resolve_editor() == ["nvim", "-u", "NONE"]


def test_plan_burn_route_finds_optimal_refuel_stops_or_none() -> None:
    from forktraders_tui.procedures.lib import plan_burn_route

    # Ship has fuel_capacity=100 -> max BURN leg is 50u.
    # Direct A -> Target is 80u (unreachable in one BURN leg).
    # Via F1 (40u + 40u) is reachable in 2 BURN legs.
    # Via F2 (45u + 45u) is slower.
    waypoints = [
        {"symbol": "X1-A", "x": 0, "y": 0, "traits": []},
        {"symbol": "X1-F1", "x": 40, "y": 0, "traits": [{"symbol": "FUEL_STATION"}]},
        {"symbol": "X1-F2", "x": 40, "y": 20, "traits": [{"symbol": "MARKETPLACE"}]},
        {"symbol": "X1-T", "x": 80, "y": 0, "traits": []},
        {"symbol": "X1-FAR", "x": 300, "y": 0, "traits": []},
    ]
    ship = {
        "symbol": "SHIP-1",
        "nav": {"waypointSymbol": "X1-A"},
        "fuel": {"current": 100, "capacity": 100},
        "engine": {"speed": 30},
    }

    assert plan_burn_route(ship, waypoints, "X1-A") == []
    assert plan_burn_route(ship, waypoints, "X1-F1") == ["X1-F1"]
    assert plan_burn_route(ship, waypoints, "X1-T") == ["X1-F1", "X1-T"]
    assert plan_burn_route(ship, waypoints, "X1-FAR") is None


def test_plan_fastest_route_chooses_cruise_or_burn_refuel_and_tracks_fuel() -> None:
    from forktraders_tui.procedures.lib import plan_fastest_route

    # Ship has fuel_capacity=100, speed=10 (BURN ~12.5/10*d+15, CRUISE ~25/10*d+15).
    # X1-A(0,0) -> X1-T(90,0):
    #   Direct CRUISE = 90*2.5 + 15 = 240s (uses 90 fuel -> 10 left if initial_fuel=100)
    #   Via X1-F1(45,0) in BURN = (45*1.25+15) + 2 + (45*1.25+15) = 71 + 2 + 71 = 144s (uses 90 fuel -> 10 left)
    #   Via X1-F1(45,0) if initial_fuel=60: A->F1 in CRUISE (45 fuel, 128s) + 2s + F1->T in BURN (90 fuel, 71s) = 201s < 240s? Wait: 60 fuel cannot even CRUISE 90u directly!
    waypoints = [
        {"symbol": "X1-A", "x": 0, "y": 0, "traits": []},
        {"symbol": "X1-F1", "x": 45, "y": 0, "traits": [{"symbol": "FUEL_STATION"}]},
        {"symbol": "X1-T", "x": 90, "y": 0, "traits": []},
        {"symbol": "X1-FAR", "x": 300, "y": 0, "traits": []},
    ]
    ship = {
        "symbol": "SHIP-1",
        "nav": {"waypointSymbol": "X1-A"},
        "fuel": {"current": 100, "capacity": 100},
        "engine": {"speed": 10},
    }

    # Already there
    same = plan_fastest_route(ship, waypoints, "X1-A", initial_fuel=42)
    assert same is not None
    assert same.waypoints == []
    assert same.estimated_final_fuel == 42

    # 100 fuel -> 2x BURN via F1 is faster than 1x CRUISE direct, final fuel = 100 - 2*45 = 10
    via_f1 = plan_fastest_route(ship, waypoints, "X1-T")
    assert via_f1 is not None
    assert via_f1.waypoints == ["X1-F1", "X1-T"]
    assert via_f1.estimated_final_fuel == 10
    assert [leg.flight_mode for leg in via_f1.legs] == ["BURN", "BURN"]

    # With initial_fuel=60 and origin_waypoint="X1-A", A->F1 uses CRUISE (45 fuel), then refuels to 100 and BURNs to T (90 fuel -> 10 left)
    low_fuel = plan_fastest_route(
        ship,
        waypoints,
        "X1-T",
        origin_waypoint="X1-A",
        initial_fuel=60,
    )
    assert low_fuel is not None
    assert low_fuel.waypoints == ["X1-F1", "X1-T"]
    assert [leg.flight_mode for leg in low_fuel.legs] == ["CRUISE", "BURN"]
    assert low_fuel.estimated_final_fuel == 10

    # Short hop where direct CRUISE is faster than detouring to F1
    waypoints_detour = [
        {"symbol": "X1-A", "x": 0, "y": 0, "traits": []},
        {"symbol": "X1-F1", "x": 0, "y": 40, "traits": [{"symbol": "FUEL_STATION"}]},
        {"symbol": "X1-SHORT", "x": 35, "y": 0, "traits": []},
    ]
    direct_cruise = plan_fastest_route(ship, waypoints_detour, "X1-SHORT", initial_fuel=50)
    assert direct_cruise is not None
    assert direct_cruise.waypoints == ["X1-SHORT"]
    assert direct_cruise.legs[0].flight_mode == "CRUISE"
    assert direct_cruise.estimated_final_fuel == 15

    assert plan_fastest_route(ship, waypoints, "X1-FAR") is None


@pytest.mark.asyncio
async def test_resync_all_clears_stale_and_refreshes_details() -> None:
    from forktraders_tui.procedures.lib import resync_all

    refreshed_details: list[tuple[str, str]] = []
    refresh_all_calls = 0

    class _MockStore:
        def __init__(self) -> None:
            self.markets: dict[str, Any] = {"OLD-MKT": {"symbol": "OLD-MKT"}}
            self.shipyards: dict[str, Any] = {"OLD-SY": {"symbol": "OLD-SY"}}
            self.constructions: dict[str, Any] = {"OLD-CON": {"symbol": "OLD-CON"}}
            self.contracts: list[dict[str, Any]] = []
            self.waypoints: dict[str, list[dict[str, Any]]] = {}

        async def refresh_all(self) -> None:
            nonlocal refresh_all_calls
            refresh_all_calls += 1
            self.contracts = [{"id": "c-new"}]
            self.waypoints = {
                "X1-SYS": [
                    {"symbol": "X1-M1", "type": "PLANET", "traits": [{"symbol": "MARKETPLACE"}]},
                    {"symbol": "X1-S1", "type": "ORBITAL_STATION", "traits": [{"symbol": "SHIPYARD"}]},
                    {"symbol": "X1-AST", "type": "ASTEROID", "traits": []},
                    {"symbol": "X1-GATE", "type": "JUMP_GATE", "traits": []},
                ]
            }

        async def refresh_waypoint_details(self, sys_sym: str, wp_sym: str) -> None:
            refreshed_details.append((sys_sym, wp_sym))
            if wp_sym == "X1-M1":
                self.markets[wp_sym] = {"symbol": wp_sym}
            elif wp_sym == "X1-S1":
                self.shipyards[wp_sym] = {"symbol": wp_sym}

    store = _MockStore()
    summary = await resync_all(store)

    assert refresh_all_calls == 1
    assert "OLD-MKT" not in store.markets
    assert "OLD-SY" not in store.shipyards
    assert "OLD-CON" not in store.constructions
    assert refreshed_details == [
        ("X1-SYS", "X1-M1"),
        ("X1-SYS", "X1-S1"),
        ("X1-SYS", "X1-GATE"),
    ]
    assert summary == {
        "systems": 1,
        "waypoints": 4,
        "markets": 1,
        "shipyards": 1,
        "contracts": 1,
    }



