"""Unit tests for StateStore, ProcedureRunner, and dynamic procedure loader."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from forktraders_tui.client import SpaceTradersClient
from forktraders_tui.events import (
    AgentUpdated,
    ApiErrorEvent,
    ContractUpdated,
    CooldownReady,
    EventBus,
    MarketUpdated,
    ProcedureStateChanged,
    ShipArrived,
    ShipUpdated,
    ShipyardUpdated,
    TuiEvent,
)
from forktraders_tui.procedures.loader import ProcedureLoadError, load_procedure_from_file
from forktraders_tui.procedures.protocol import (
    ProcedureContext,
    ProcedureRunner,
    ShipProcedure,
)
from forktraders_tui.store import StateStore


class FakeClock:
    """Mutable UTC clock for deterministic tick() and countdown tests."""

    def __init__(self, initial: datetime) -> None:
        self.current = initial

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


def _make_ship(
    symbol: str,
    *,
    status: str = "IN_ORBIT",
    waypoint: str = "X1-A1-A1",
    system: str = "X1-A1",
    arrival: str | None = None,
    cooldown_expiration: str | None = None,
    cooldown_remaining: int = 0,
) -> dict[str, Any]:
    nav: dict[str, Any] = {
        "systemSymbol": system,
        "waypointSymbol": waypoint,
        "status": status,
        "flightMode": "CRUISE",
        "route": {
            "destination": {"symbol": waypoint, "systemSymbol": system},
            "origin": {"symbol": "X1-A1-A0", "systemSymbol": system},
        },
    }
    if arrival is not None:
        nav["route"]["arrival"] = arrival
    cooldown: dict[str, Any] = {
        "shipSymbol": symbol,
        "totalSeconds": 60 if cooldown_expiration else 0,
        "remainingSeconds": cooldown_remaining,
    }
    if cooldown_expiration is not None:
        cooldown["expiration"] = cooldown_expiration
    return {
        "symbol": symbol,
        "nav": nav,
        "cooldown": cooldown,
        "fuel": {"current": 100, "capacity": 100},
        "cargo": {"capacity": 40, "units": 0, "inventory": []},
        "modules": [],
        "mounts": [],
    }


def _json_response(data: Any, status_code: int = 200) -> httpx.Response:
    return httpx.Response(status_code, json={"data": data})


# ---------------------------------------------------------------------------
# StateStore: refresh, countdowns, 1s tick(), and commands
# ---------------------------------------------------------------------------


async def test_store_refresh_all_and_waypoint_details() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v2/my/agent":
            return _json_response({"symbol": "TESTER", "credits": 150000, "headquarters": "X1-A1-A1"})
        if path == "/v2/my/ships":
            return httpx.Response(
                200,
                json={
                    "data": [_make_ship("TESTER-1"), _make_ship("TESTER-2")],
                    "meta": {"total": 2, "page": 1, "limit": 20},
                },
            )
        if path == "/v2/my/contracts":
            return httpx.Response(
                200,
                json={
                    "data": [{"id": "c-1", "accepted": False}],
                    "meta": {"total": 1, "page": 1, "limit": 20},
                },
            )
        if path == "/v2/systems/X1-A1":
            return _json_response({"symbol": "X1-A1", "waypoints": []})
        if path == "/v2/systems/X1-A1/waypoints":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "symbol": "X1-A1-A1",
                            "type": "PLANET",
                            "traits": [{"symbol": "MARKETPLACE"}, {"symbol": "SHIPYARD"}],
                        }
                    ],
                    "meta": {"total": 1, "page": 1, "limit": 20},
                },
            )
        if path == "/v2/systems/X1-A1/waypoints/X1-A1-A1/market":
            return _json_response({"symbol": "X1-A1-A1", "tradeGoods": []})
        if path == "/v2/systems/X1-A1/waypoints/X1-A1-A1/shipyard":
            return _json_response({"symbol": "X1-A1-A1", "shipTypes": [{"type": "SHIP_PROBE"}]})
        return httpx.Response(404, json={"error": {"message": "Not found", "code": 404}})

    bus = EventBus()
    received: list[TuiEvent] = []
    bus.subscribe_all(received.append)

    async with SpaceTradersClient(
        "http://localhost:8080",
        "tok",
        transport=httpx.MockTransport(handler),
    ) as client:
        store = StateStore(client, bus)
        await store.refresh_all()
        await store.refresh_waypoint_details("X1-A1", "X1-A1-A1")

    assert store.agent["symbol"] == "TESTER"
    assert set(store.ships.keys()) == {"TESTER-1", "TESTER-2"}
    assert store.selected_ship_symbol == "TESTER-1"
    assert len(store.contracts) == 1
    assert "X1-A1" in store.systems
    assert len(store.waypoints["X1-A1"]) == 1
    assert "X1-A1-A1" in store.markets
    assert "X1-A1-A1" in store.shipyards

    assert any(isinstance(e, AgentUpdated) for e in received)
    assert any(isinstance(e, MarketUpdated) for e in received)
    assert any(isinstance(e, ShipyardUpdated) for e in received)
    assert any(isinstance(e, ContractUpdated) for e in received)


async def test_store_tick_fires_ship_arrived_and_cooldown_ready_with_simulated_clock() -> None:
    t0 = datetime(2026, 12, 13, 14, 0, 0, tzinfo=UTC)
    clock = FakeClock(t0)

    ship_1_calls = 0
    ship_2_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal ship_1_calls, ship_2_calls
        if request.url.path == "/v2/my/ships/S-1":
            ship_1_calls += 1
            return _json_response(_make_ship("S-1", status="IN_ORBIT", waypoint="X1-A1-B2"))
        if request.url.path == "/v2/my/ships/S-2":
            ship_2_calls += 1
            return _json_response(_make_ship("S-2", status="IN_ORBIT", cooldown_remaining=0))
        return httpx.Response(404)

    bus = EventBus()
    events: list[TuiEvent] = []
    bus.subscribe_all(events.append)

    async with SpaceTradersClient(
        "http://localhost:8080",
        "tok",
        transport=httpx.MockTransport(handler),
    ) as client:
        store = StateStore(client, bus, clock=clock)
        store.ships = {
            "S-1": _make_ship(
                "S-1",
                status="IN_TRANSIT",
                waypoint="X1-A1-B2",
                arrival=(t0 + timedelta(seconds=10)).isoformat().replace("+00:00", "Z"),
            ),
            "S-2": _make_ship(
                "S-2",
                status="IN_ORBIT",
                cooldown_expiration=(t0 + timedelta(seconds=20)).isoformat().replace("+00:00", "Z"),
                cooldown_remaining=20,
            ),
        }
        store.selected_ship_symbol = "S-1"

        assert store.remaining_transit_seconds("S-1") == 10
        assert store.remaining_cooldown_seconds("S-2") == 20

        # Before either timer expires: tick() does nothing
        clock.advance(5)
        await store.tick()
        assert store.remaining_transit_seconds("S-1") == 5
        assert store.remaining_cooldown_seconds("S-2") == 15
        assert ship_1_calls == 0
        assert ship_2_calls == 0
        assert events == []

        # Advance to t0 + 10s: S-1 arrives, S-2 still cooling down
        clock.advance(5)
        await store.tick()
        assert ship_1_calls == 1
        assert ship_2_calls == 0
        arrived_events = [e for e in events if isinstance(e, ShipArrived)]
        assert len(arrived_events) == 1
        assert arrived_events[0].ship_symbol == "S-1"
        assert arrived_events[0].waypoint_symbol == "X1-A1-B2"
        assert store.ships["S-1"]["nav"]["status"] == "IN_ORBIT"

        # Another tick before t0 + 20s must not re-fire ShipArrived
        clock.advance(5)
        await store.tick()
        assert ship_1_calls == 1
        assert len([e for e in events if isinstance(e, ShipArrived)]) == 1

        # Advance to t0 + 20s: S-2 cooldown expires
        clock.advance(5)
        await store.tick()
        assert ship_2_calls == 1
        cd_events = [e for e in events if isinstance(e, CooldownReady)]
        assert len(cd_events) == 1
        assert cd_events[0].ship_symbol == "S-2"

        # Another tick must not re-fire CooldownReady
        clock.advance(5)
        await store.tick()
        assert ship_2_calls == 1
        assert len([e for e in events if isinstance(e, CooldownReady)]) == 1


async def test_store_commands_update_state_and_emit_api_error_event() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v2/my/ships/S-1/orbit":
            return _json_response({"nav": {"status": "IN_ORBIT", "waypointSymbol": "X1-A1-A1", "systemSymbol": "X1-A1", "flightMode": "CRUISE"}})
        if path == "/v2/my/ships/S-1/extract":
            return _json_response(
                {
                    "cooldown": {"shipSymbol": "S-1", "totalSeconds": 60, "remainingSeconds": 60},
                    "cargo": {"capacity": 40, "units": 3, "inventory": [{"symbol": "IRON_ORE", "units": 3}]},
                    "extraction": {"symbol": "S-1", "yield": {"symbol": "IRON_ORE", "units": 3}},
                }
            )
        if path == "/v2/my/ships/S-1/sell":
            body = json.loads(request.content)
            assert body == {"symbol": "IRON_ORE", "units": 3}
            return _json_response(
                {
                    "agent": {"symbol": "TESTER", "credits": 200500},
                    "cargo": {"capacity": 40, "units": 0, "inventory": []},
                }
            )
        if path == "/v2/my/ships/S-1/dock":
            return httpx.Response(
                400,
                json={"error": {"message": "Ship is in transit", "code": 4214}},
            )
        return httpx.Response(404)

    bus = EventBus()
    events: list[TuiEvent] = []
    bus.subscribe_all(events.append)

    async with SpaceTradersClient(
        "http://localhost:8080",
        "tok",
        transport=httpx.MockTransport(handler),
    ) as client:
        store = StateStore(client, bus)
        store.ships["S-1"] = _make_ship("S-1", status="DOCKED")

        await store.orbit("S-1")
        assert store.ships["S-1"]["nav"]["status"] == "IN_ORBIT"

        await store.extract("S-1")
        assert store.ships["S-1"]["cargo"]["units"] == 3
        assert store.ships["S-1"]["cooldown"]["remainingSeconds"] == 60

        await store.sell("S-1", "IRON_ORE", 3)
        assert store.agent["credits"] == 200500
        assert store.ships["S-1"]["cargo"]["units"] == 0

        res = await store.dock("S-1")
        assert res is None

    errors = [e for e in events if isinstance(e, ApiErrorEvent)]
    assert len(errors) == 1
    assert errors[0].code == 4214
    assert errors[0].ship_symbol == "S-1"


# ---------------------------------------------------------------------------
# ProcedureRunner & ProcedureContext
# ---------------------------------------------------------------------------


class RecordingProcedure:
    """Test ShipProcedure recording lifecycle and routed events."""

    name = "recorder"

    def __init__(self) -> None:
        self.state = "INIT"
        self.started = False
        self.stopped = False
        self.seen_events: list[TuiEvent] = []
        self.done_event = asyncio.Event()

    @property
    def state_label(self) -> str:
        return self.state

    async def on_start(self, ctx: ProcedureContext) -> None:
        self.started = True
        self.state = "WAIT_ARRIVAL"
        ctx.log("Procedure started")
        await ctx.orbit()

    async def on_event(self, event: TuiEvent, ctx: ProcedureContext) -> None:
        self.seen_events.append(event)
        if isinstance(event, ShipArrived):
            self.state = "MINING"
            self.done_event.set()

    async def on_stop(self, ctx: ProcedureContext) -> None:
        self.stopped = True
        self.state = "STOPPED"


async def test_procedure_runner_attach_routing_pause_and_detach() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/orbit"):
            return _json_response({"nav": {"status": "IN_ORBIT", "waypointSymbol": "X1-A1-A1", "systemSymbol": "X1-A1", "flightMode": "CRUISE"}})
        return httpx.Response(404)

    bus = EventBus()
    state_events: list[ProcedureStateChanged] = []
    bus.subscribe(ProcedureStateChanged, state_events.append)

    async with SpaceTradersClient(
        "http://localhost:8080",
        "tok",
        transport=httpx.MockTransport(handler),
    ) as client:
        store = StateStore(client, bus)
        store.ships = {
            "S-1": _make_ship("S-1", status="DOCKED"),
            "S-2": _make_ship("S-2", status="DOCKED"),
        }
        store.waypoints["X1-A1"] = [{"symbol": "X1-A1-A1", "type": "PLANET"}]
        runner = ProcedureRunner(store, bus)

        proc_1 = RecordingProcedure()
        proc_2 = RecordingProcedure()
        assert isinstance(proc_1, ShipProcedure)

        await runner.attach("S-1", proc_1)
        await runner.attach("S-2", proc_2)
        await asyncio.sleep(0.02)

        assert proc_1.started is True
        assert proc_2.started is True
        assert runner.is_active("S-1") is True
        assert store.ships["S-1"]["nav"]["status"] == "IN_ORBIT"

        # Event for S-1 must route ONLY to proc_1
        await bus.publish(ShipArrived(ship_symbol="S-1", waypoint_symbol="X1-A1-B2"))
        await asyncio.wait_for(proc_1.done_event.wait(), timeout=1.0)
        await asyncio.sleep(0.01)

        assert any(isinstance(e, ShipArrived) for e in proc_1.seen_events)
        assert not any(isinstance(e, ShipArrived) for e in proc_2.seen_events)

        # Pause S-1 for manual override: events must not be delivered while paused
        await runner.pause_for_manual("S-1")
        assert runner.is_paused("S-1") is True
        assert runner.is_active("S-1") is False

        await bus.publish(CooldownReady(ship_symbol="S-1"))
        await asyncio.sleep(0.02)
        assert not any(isinstance(e, CooldownReady) for e in proc_1.seen_events)

        # Resume S-1 and verify CooldownReady is routed again
        await runner.resume("S-1")
        assert runner.is_active("S-1") is True
        await bus.publish(CooldownReady(ship_symbol="S-1"))
        await asyncio.sleep(0.02)
        assert any(isinstance(e, CooldownReady) for e in proc_1.seen_events)

        # Detach stops procedure, emits DETACHED, and returns ship to passive manual control
        await runner.detach("S-1")
        assert proc_1.stopped is True
        from forktraders_tui.procedures.protocol import ManualProcedure

        manual_proc = runner.get_procedure("S-1")
        assert isinstance(manual_proc, ManualProcedure)
        assert runner.is_active("S-1") is False
        assert runner.status_for("S-1") == (None, "MANUAL", False)
        assert runner._entries["S-1"].task is None
        assert runner._entries["S-1"].queue is None
        assert manual_proc.api is not None
        assert manual_proc.api.ship_symbol == "S-1"
        assert manual_proc.ctx is runner.ship_ctx("S-1")

        # pause_for_manual on manual procedure is a no-op
        await runner.pause_for_manual("S-1")
        assert runner.is_paused("S-1") is False

        # switch_to("manual") transitions an active procedure back to passive manual
        await runner._entries["S-2"].context.switch_to("manual")
        await asyncio.sleep(0.05)
        assert proc_2.stopped is True
        assert isinstance(runner.get_procedure("S-2"), ManualProcedure)
        assert runner._entries["S-2"].task is None
        assert runner._entries["S-2"].queue is None

        await runner.shutdown()

    assert any(e.ship_symbol == "S-1" and e.state_label == "DETACHED" and not e.active for e in state_events)


# ---------------------------------------------------------------------------
# Dynamic Procedure Loader
# ---------------------------------------------------------------------------


def test_load_procedure_from_file_with_factory_and_class(tmp_path: Path) -> None:
    factory_script = tmp_path / "miner_factory.py"
    factory_script.write_text(
        """
from forktraders_tui.events import TuiEvent
from forktraders_tui.procedures.protocol import ProcedureContext

class AutoMiner:
    name = "auto_miner"
    @property
    def state_label(self) -> str:
        return "IDLE"
    async def on_start(self, ctx: ProcedureContext) -> None:
        pass
    async def on_event(self, event: TuiEvent, ctx: ProcedureContext) -> None:
        pass
    async def on_stop(self, ctx: ProcedureContext) -> None:
        pass

def create_procedure() -> AutoMiner:
    return AutoMiner()
""",
        encoding="utf-8",
    )

    proc = load_procedure_from_file(factory_script)
    assert isinstance(proc, ShipProcedure)
    assert proc.name == "auto_miner"
    assert proc.state_label == "IDLE"

    class_only_script = tmp_path / "trader_class.py"
    class_only_script.write_text(
        """
from forktraders_tui.events import TuiEvent
from forktraders_tui.procedures.protocol import ProcedureContext

class AutoTrader:
    name = "auto_trader"
    @property
    def state_label(self) -> str:
        return "TRADING"
    async def on_start(self, ctx: ProcedureContext) -> None:
        pass
    async def on_event(self, event: TuiEvent, ctx: ProcedureContext) -> None:
        pass
    async def on_stop(self, ctx: ProcedureContext) -> None:
        pass
""",
        encoding="utf-8",
    )

    proc2 = load_procedure_from_file(class_only_script)
    assert isinstance(proc2, ShipProcedure)
    assert proc2.name == "auto_trader"
    assert proc2.state_label == "TRADING"


def test_load_procedure_from_file_errors(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.py"
    with pytest.raises(FileNotFoundError):
        load_procedure_from_file(missing)

    empty_script = tmp_path / "empty.py"
    empty_script.write_text("X = 42\n", encoding="utf-8")
    with pytest.raises(ProcedureLoadError):
        load_procedure_from_file(empty_script)


def test_no_forktraders_server_imports() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "forktraders_tui"
    for py_file in (
        root / "store.py",
        root / "procedures" / "protocol.py",
        root / "procedures" / "loader.py",
    ):
        source = py_file.read_text(encoding="utf-8")
        assert "import forktraders." not in source
        assert "import forktraders " not in source
        assert "from forktraders." not in source
        assert "from forktraders " not in source
