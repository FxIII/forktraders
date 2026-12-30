"""Tests for YamlFSM, SpaceTradersFSM, FleetBus autowiring, and [5] AUTO tab."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from forktraders_tui.events import EventBus, MarketUpdated, ShipArrived
from forktraders_tui.procedures.builtins import AutoMiner, AutoSiphoner, ProbeScout
from forktraders_tui.procedures.fsm import YamlFSM
from forktraders_tui.procedures.protocol import ProcedureRunner
from forktraders_tui.store import StateStore


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def get_ship(self, ship_symbol: str) -> dict[str, Any]:
        return {"symbol": ship_symbol}

    async def get_system_waypoints(self, system_symbol: str) -> list[dict[str, Any]]:
        return []

    async def get_market(self, system_symbol: str, waypoint_symbol: str) -> dict[str, Any]:
        self.calls.append(("get_market", (system_symbol, waypoint_symbol)))
        return {"symbol": waypoint_symbol, "tradeGoods": []}

    async def get_shipyard(self, system_symbol: str, waypoint_symbol: str) -> dict[str, Any]:
        self.calls.append(("get_shipyard", (system_symbol, waypoint_symbol)))
        return {"symbol": waypoint_symbol, "ships": []}

    async def get_construction(self, system_symbol: str, waypoint_symbol: str) -> dict[str, Any]:
        return {}

    async def patch_nav(self, ship_symbol: str, flight_mode: str) -> dict[str, Any]:
        self.calls.append(("patch_nav", (ship_symbol, flight_mode)))
        return {"flightMode": flight_mode}

    async def navigate(self, ship_symbol: str, waypoint_symbol: str) -> dict[str, Any]:
        self.calls.append(("navigate", (ship_symbol, waypoint_symbol)))
        return {
            "nav": {
                "symbol": ship_symbol,
                "systemSymbol": "X1-TEST",
                "waypointSymbol": waypoint_symbol,
                "status": "IN_TRANSIT",
                "route": {
                    "destination": {"symbol": waypoint_symbol},
                    "arrival": "2099-01-01T00:00:00Z",
                },
            },
            "fuel": {"current": 90, "capacity": 100},
        }


def _make_store_and_bus() -> tuple[StateStore, EventBus, _FakeClient]:
    bus = EventBus()
    client = _FakeClient()
    store = StateStore(client=client, event_bus=bus, clock=lambda: datetime(2026, 1, 1, tzinfo=UTC))
    store.waypoints["X1-TEST"] = [
        {
            "symbol": "X1-TEST-A1",
            "type": "ASTEROID",
            "x": 0,
            "y": 0,
            "traits": [{"symbol": "COMMON_METAL_DEPOSITS"}],
        },
        {
            "symbol": "X1-TEST-M1",
            "type": "PLANET",
            "x": 10,
            "y": 0,
            "traits": [{"symbol": "MARKETPLACE"}],
        },
        {
            "symbol": "X1-TEST-M2",
            "type": "PLANET",
            "x": 30,
            "y": 0,
            "traits": [{"symbol": "SHIPYARD"}],
        },
    ]
    return store, bus, client


async def test_compact_yaml_fsm_transitions_pre_guard_post_and_ui() -> None:
    class CounterFSM(YamlFSM):
        """
        initial: resetted
        transitions:
          - resetted - reset/init -> counting
          - (counting, paused) - count/incr[limit_reached]:on_overflow -> terminated
          - counting - inc_only/incr -> .
          - counting - pause -> paused:
              key: p
              label: Pause
          - quit -> terminated:
              key: q
              label: Quit
        """

        name = "counter"

        def init(self, initial: int = 0, max_val: int = 3) -> None:
            self.ctx.val = initial
            self.ctx.max = max_val
            self.ctx.overflowed = False

        def incr(self, delta: int = 1) -> None:
            self.ctx.val += delta

        def limit_reached(self, *_: Any) -> bool:
            return self.ctx.val >= self.ctx.max

        def on_overflow(self, *_: Any) -> None:
            self.ctx.overflowed = True

    fsm = CounterFSM()
    assert fsm.current == "resetted"
    assert [a.event for a in fsm.ui_transitions()] == ["quit"]

    assert await fsm.fire("reset", 0, 3) is True
    assert fsm.current == "counting"
    assert [a.event for a in fsm.ui_transitions()] == ["pause", "quit"]

    # Guard returns False -> stays in counting, pre still incremented val to 1
    assert await fsm.fire("count", 1) is False
    assert fsm.current == "counting"
    assert fsm.ctx.val == 1

    # In-place transition `-> .`
    assert await fsm.fire("inc_only", 1) is True
    assert fsm.current == "counting"
    assert fsm.ctx.val == 2

    # Now limit_reached passes -> moves to terminated and runs post
    assert await fsm.fire("count", 1) is True
    assert fsm.current == "terminated"
    assert fsm.ctx.overflowed is True
    assert fsm.all_states() == ["resetted", "counting", "paused", "terminated"]


async def test_fleet_bus_atomic_claim_job_prevents_double_dispatch() -> None:
    class Dispatcher(YamlFSM):
        """
        initial: ready
        transitions:
          - ready - send -> done
        """

        name = "dispatcher"

        async def ready(self) -> None:
            await self.emit_fleet("need_pickup", job_id="M1:X1-TEST-A1", waypoint="X1-TEST-A1")

    class Shuttle(YamlFSM):
        """
        initial: waiting
        transitions:
          - waiting - fleet:need_pickup[claim_job]:accept -> navigating
        """

        name = "shuttle"

        def claim_job(self, ev: dict[str, Any]) -> bool:
            return self.api.claim_job(str(ev.get("job_id") or ""))

        def accept(self, ev: dict[str, Any]) -> None:
            self.ctx.job_id = ev["job_id"]
            self.ctx.target = ev["waypoint"]

    store, bus, _ = _make_store_and_bus()
    for sym in ("MINER-1", "SHUTTLE-1", "SHUTTLE-2"):
        store.ships[sym] = {
            "symbol": sym,
            "nav": {"systemSymbol": "X1-TEST", "waypointSymbol": "X1-TEST-M1", "status": "IN_ORBIT"},
            "fuel": {"current": 100, "capacity": 100},
            "cargo": {"units": 0, "capacity": 40, "inventory": []},
        }

    runner = ProcedureRunner(store, bus)
    s1 = Shuttle()
    s2 = Shuttle()
    await runner.attach("SHUTTLE-1", s1)
    await runner.attach("SHUTTLE-2", s2)
    await asyncio.sleep(0.02)

    await runner.attach("MINER-1", Dispatcher())
    await asyncio.sleep(0.05)

    states = {s1.current, s2.current}
    assert states == {"navigating", "waiting"}
    await runner.shutdown()


async def test_autowired_its_me_guard_and_probe_scout_ui() -> None:
    store, bus, client = _make_store_and_bus()
    store.ships["PROBE-1"] = {
        "symbol": "PROBE-1",
        "nav": {
            "systemSymbol": "X1-TEST",
            "waypointSymbol": "X1-TEST-A1",
            "status": "IN_ORBIT",
            "flightMode": "CRUISE",
        },
        "fuel": {"current": 0, "capacity": 0},
        "cargo": {"units": 0, "capacity": 0, "inventory": []},
    }
    store.ships["OTHER-1"] = {
        "symbol": "OTHER-1",
        "nav": {"systemSymbol": "X1-TEST", "waypointSymbol": "X1-TEST-A1", "status": "IN_ORBIT"},
        "fuel": {"current": 0, "capacity": 0},
        "cargo": {"units": 0, "capacity": 0, "inventory": []},
    }

    runner = ProcedureRunner(store, bus)
    probe = ProbeScout()
    await runner.attach("PROBE-1", probe)
    await asyncio.sleep(0.05)

    # Probe should be navigating toward nearest market/shipyard (X1-TEST-M1)
    assert probe.current == "navigating"
    assert probe.ctx.target == "X1-TEST-M1"
    assert any(c[0] == "navigate" for c in client.calls)

    # Arrived event for OTHER-1 must NOT transition PROBE-1 (blocked by [its_me])
    await bus.publish(ShipArrived(ship_symbol="OTHER-1", waypoint_symbol="X1-TEST-M1"))
    await asyncio.sleep(0.03)
    assert probe.current == "navigating"

    # UI pause transition via ProcedureRunner.fire_ui_event
    assert await runner.fire_ui_event("PROBE-1", "pause") is True
    assert probe.current == "paused"
    assert [a.event for a in probe.ui_transitions()] == ["resume"]

    # MarketUpdated[here] guard check (after navigate, PROBE-1's nav.waypointSymbol is X1-TEST-M1)
    assert probe.here(MarketUpdated(system_symbol="X1-TEST", waypoint_symbol="X1-TEST-M1", market={})) is True
    assert probe.here(MarketUpdated(system_symbol="X1-TEST", waypoint_symbol="X1-TEST-A1", market={})) is False

    await runner.shutdown()


def test_templates_instantiate_cleanly() -> None:
    miner = AutoMiner()
    siphoner = AutoSiphoner()
    probe = ProbeScout()
    assert miner.name == "auto_miner"
    assert siphoner.name == "auto_siphoner"
    assert probe.name == "probe_scout"
    assert "navigating" in miner.all_states()
    assert "harvesting" in siphoner.all_states()
    assert "scanning" in probe.all_states()


async def test_auto_tab_renders_and_triggers_ui_transition() -> None:
    from unittest.mock import AsyncMock

    from forktraders_tui.app import ForkTradersTuiApp
    from forktraders_tui.config import TuiProfile
    from forktraders_tui.ui.widgets.auto_view import AutoView

    client = _FakeClient()
    client.set_token = lambda _tok: None  # type: ignore[attr-defined]
    client.aclose = AsyncMock(return_value=None)  # type: ignore[attr-defined]
    client.get_my_agent = AsyncMock(  # type: ignore[attr-defined]
        return_value={"symbol": "TEST", "credits": 1000, "headquarters": "X1-TEST-A1"}
    )
    client.get_my_ships = AsyncMock(  # type: ignore[attr-defined]
        return_value=[
            {
                "symbol": "PROBE-1",
                "nav": {
                    "systemSymbol": "X1-TEST",
                    "waypointSymbol": "X1-TEST-A1",
                    "status": "IN_ORBIT",
                    "flightMode": "CRUISE",
                    "route": {
                        "destination": {"symbol": "X1-TEST-A1"},
                        "origin": {"symbol": "X1-TEST-A1"},
                        "departureTime": "2026-01-01T00:00:00Z",
                        "arrival": "2026-01-01T00:00:00Z",
                    },
                },
                "fuel": {"current": 0, "capacity": 0},
                "cargo": {"units": 0, "capacity": 0, "inventory": []},
                "cooldown": {"shipSymbol": "PROBE-1", "totalSeconds": 0, "remainingSeconds": 0},
                "registration": {"role": "SATELLITE", "factionSymbol": "COSMIC"},
            }
        ]
    )
    client.get_contracts = AsyncMock(return_value=[])  # type: ignore[attr-defined]
    client.get_system = AsyncMock(  # type: ignore[attr-defined]
        return_value={"symbol": "X1-TEST", "type": "RED_STAR", "x": 0, "y": 0}
    )
    client.get_waypoints = AsyncMock(  # type: ignore[attr-defined]
        return_value=[
            {"symbol": "X1-TEST-A1", "type": "ASTEROID", "x": 0, "y": 0, "traits": []},
            {"symbol": "X1-TEST-M1", "type": "PLANET", "x": 10, "y": 0, "traits": [{"symbol": "MARKETPLACE"}]},
        ]
    )
    profile = TuiProfile(name="test", base_url="http://localhost:9999", token="tok", agent_symbol="TEST")
    app = ForkTradersTuiApp(profile=profile, client=client, auto_connect_socket=False)
    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.05)
        app.store.selected_ship_symbol = "PROBE-1"
        await app.procedure_runner.attach("PROBE-1", ProbeScout())
        await pilot.pause(0.05)

        await pilot.press("5")
        await pilot.pause(0.05)
        assert app._active_tab == "auto-view"
        auto_view = app.query_one("#auto-view", AutoView)
        assert auto_view.query_one("#btn-fsm-pause") is not None

        # Press 'p' in [5] AUTO -> triggers Pause UI transition
        await pilot.press("p")
        await pilot.pause(0.05)
        proc = app.procedure_runner.get_procedure("PROBE-1")
        assert isinstance(proc, YamlFSM)
        assert proc.current == "paused"
        assert auto_view.query_one("#btn-fsm-resume") is not None


async def test_yaml_fsm_dependency_injection_and_live_store_updates() -> None:
    store, bus, _client = _make_store_and_bus()
    store.agent = {"symbol": "TEST", "credits": 500}
    store.ships["MINER-1"] = {
        "symbol": "MINER-1",
        "nav": {
            "systemSymbol": "X1-TEST",
            "waypointSymbol": "X1-TEST-A1",
            "status": "IN_ORBIT",
            "flightMode": "CRUISE",
        },
        "cargo": {"units": 2, "capacity": 10, "inventory": [{"symbol": "IRON_ORE", "units": 2}]},
        "fuel": {"current": 100, "capacity": 100},
    }
    store.markets["X1-TEST-M1"] = {"symbol": "X1-TEST-M1", "tradeGoods": []}
    runner = ProcedureRunner(store, bus)

    class DiFSM(YamlFSM):
        """
        initial: scanning
        transitions:
          - scanning - found[has_asteroid]:record -> ready
          - ready - arrived/log_arrival[is_here]:finish -> done
        """

        name = "di_fsm"

        def on_attach(self, ctx: Any, agent: Any, lib: Any) -> None:
            ctx.attached_agent = agent.symbol
            ctx.has_lib = callable(lib.distance)

        async def scanning(
            self,
            ship: Any,
            wp: Any,
            wps: Any,
            waypoints: Any,
            markets: Any,
            api: Any,
            ctx: Any,
        ) -> str:
            before_wp = ship.nav.waypointSymbol
            # Navigate updates store.ships["MINER-1"] in-place -> `ship` stays live!
            await api.navigate("X1-TEST-M1")
            after_wp = ship.nav.waypointSymbol
            ctx.live_nav = (before_wp, after_wp, ship is api.ship, wps is api.wps)
            ctx.scan_info = (
                ship.symbol,
                wp.symbol if wp else None,
                wps.where(type="ASTEROID").symbol.to_list(),
                list(waypoints.keys()),
                list(markets.keys()),
                api.ship_symbol,
            )
            return "found"

        def has_asteroid(self, wps: Any) -> bool:
            return len(wps.where(type="ASTEROID")) == 1

        def record(self, ctx: Any, proc: Any) -> None:
            ctx.recorded_by = proc.name

        def log_arrival(self, ev: Any, ctx: Any, ship: Any) -> None:
            ctx.arrival_ev = (ev.waypoint_symbol, ship.symbol)

        def is_here(self, wp: Any) -> bool:
            return wp is not None and wp.symbol == "X1-TEST-M1"

        def finish(self, ctx: Any, waypoints: Any) -> None:
            ctx.systems = list(waypoints.keys())

    fsm = DiFSM()
    await runner.attach("MINER-1", fsm)
    await asyncio.sleep(0.05)

    assert fsm.current == "ready"
    assert fsm.ctx.attached_agent == "TEST"
    assert fsm.ctx.has_lib is True
    assert fsm.ctx.live_nav == ("X1-TEST-A1", "X1-TEST-M1", True, True)
    assert fsm.ctx.scan_info == (
        "MINER-1",
        "X1-TEST-A1",
        ["X1-TEST-A1"],
        ["X1-TEST"],
        ["X1-TEST-M1"],
        "MINER-1",
    )
    assert fsm.ctx.recorded_by == "di_fsm"

    # Fire event with positional payload: mixes `ev` + DI params, and `is_here(wp)` ignores extra `ev`
    ev = ShipArrived(ship_symbol="MINER-1", waypoint_symbol="X1-TEST-M1")
    assert await fsm.fire("arrived", ev) is True
    assert fsm.current == "done"
    assert fsm.ctx.arrival_ev == ("X1-TEST-M1", "MINER-1")
    assert fsm.ctx.systems == ["X1-TEST"]

    await runner.shutdown()


async def test_harvesting_uses_ctx_survey_and_clears_invalid() -> None:
    from datetime import datetime, timedelta, timezone
    from unittest.mock import AsyncMock

    from box import Box

    from forktraders_tui.procedures.fsm import SpaceTradersFSM

    class HarvestFSM(SpaceTradersFSM):
        """
        initial: harvesting
        transitions:
          - harvesting - done -> harvesting
        """

        name = "harvest_test"

    fsm = HarvestFSM()
    api = AsyncMock()
    api.waypoint_symbol = "X1-TEST-A1"
    api.current_waypoint = {"symbol": "X1-TEST-A1", "type": "ASTEROID"}
    api.ship = {"symbol": "MINER-1", "nav": {"status": "IN_ORBIT", "waypointSymbol": "X1-TEST-A1"}}
    api.now = datetime(2026, 12, 30, 12, 0, 0, tzinfo=timezone.utc)
    api.extract = AsyncMock(return_value={"extraction": {}})
    api.extract_survey = AsyncMock(return_value={"extraction": {}})

    fsm.api = api
    fsm.ctx = Box({"cycles": 0}, default_box=True)

    # 1. Default: no ctx.harvesting.survey -> extract()
    assert await fsm.harvesting() == "done"
    api.extract.assert_awaited_once()
    api.extract_survey.assert_not_awaited()
    assert fsm.ctx.cycles == 1

    # 2. Valid ctx.harvesting.survey -> extract_survey(survey)
    future_exp = (api.now + timedelta(minutes=10)).isoformat()
    valid_survey = {"signature": "sig-1", "symbol": "X1-TEST-A1", "expiration": future_exp, "deposits": []}
    other_survey = {"signature": "sig-2", "symbol": "X1-TEST-A1", "expiration": future_exp, "deposits": []}
    api.surveys = {"X1-TEST-A1": [valid_survey, other_survey]}
    fsm.ctx.harvesting.survey = valid_survey
    assert await fsm.harvesting() == "done"
    api.extract_survey.assert_awaited_once_with(valid_survey)
    assert fsm.ctx.cycles == 2
    assert fsm.ctx.harvesting.survey is not None

    # 3. API failure (exhausted/non-existent survey) -> clears ctx.harvesting.survey = None & removes from pool
    api.extract_survey.reset_mock()
    api.extract_survey.return_value = None
    assert await fsm.harvesting() == "done"
    api.extract_survey.assert_awaited_once_with(valid_survey)
    assert fsm.ctx.harvesting.survey is None
    assert fsm.ctx.cycles == 2
    assert [s["signature"] for s in api.surveys["X1-TEST-A1"]] == ["sig-2"]

    # 4. Expired ctx.harvesting.survey -> clears ctx.harvesting.survey = None and falls back to extract()
    api.extract.reset_mock()
    past_exp = (api.now - timedelta(minutes=1)).isoformat()
    fsm.ctx.harvesting.survey = {"signature": "sig-old", "symbol": "X1-TEST-A1", "expiration": past_exp, "deposits": []}
    assert await fsm.harvesting() == "done"
    assert fsm.ctx.harvesting.survey is None
    api.extract.assert_awaited_once()
    assert fsm.ctx.cycles == 3
