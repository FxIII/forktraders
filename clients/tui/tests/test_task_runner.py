"""Tests for TaskRunner queue execution, prompt hooks, and auto-refuel."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from forktraders_tui.events import EventBus, ShipArrived
from forktraders_tui.fsm_studio.model import builtin_catalog, parse_procedure_file
from forktraders_tui.procedures.protocol import ProcedureRunner
from pathlib import Path


class _FakeStore:
    def __init__(self) -> None:
        self.ships: dict[str, dict[str, Any]] = {
            "SHIP-1": {
                "symbol": "SHIP-1",
                "nav": {
                    "systemSymbol": "X1-TEST",
                    "waypointSymbol": "X1-TEST-A1",
                    "status": "IN_ORBIT",
                    "flightMode": "CRUISE",
                },
                "fuel": {"current": 40, "capacity": 100},
                "cargo": {
                    "units": 15,
                    "capacity": 40,
                    "inventory": [
                        {"symbol": "IRON_ORE", "units": 10},
                        {"symbol": "COPPER_ORE", "units": 5},
                    ],
                },
            }
        }
        self.agent: dict[str, Any] = {"symbol": "AGENT", "credits": 10000}
        self.waypoints: dict[str, list[dict[str, Any]]] = {
            "X1-TEST": [
                {
                    "symbol": "X1-TEST-A1",
                    "type": "PLANET",
                    "x": 0,
                    "y": 0,
                    "traits": [{"symbol": "MARKETPLACE"}],
                },
                {
                    "symbol": "X1-TEST-B2",
                    "type": "STATION",
                    "x": 10,
                    "y": 0,
                    "traits": [{"symbol": "FUEL_STATION"}],
                },
            ]
        }
        self.markets: dict[str, dict[str, Any]] = {}
        self.shipyards: dict[str, dict[str, Any]] = {}
        self.constructions: dict[str, dict[str, Any]] = {}
        self.contracts: list[dict[str, Any]] = [
            {
                "id": "contract-12345",
                "accepted": True,
                "fulfilled": False,
                "terms": {
                    "deliver": [
                        {
                            "tradeSymbol": "IRON_ORE",
                            "destinationSymbol": "X1-TEST-B2",
                            "unitsRequired": 8,
                            "unitsFulfilled": 0,
                        }
                    ]
                },
            }
        ]
        self.calls: list[tuple[Any, ...]] = []
        self.logs: list[str] = []

    def now(self) -> datetime:
        return datetime.now(UTC)

    def append_log(self, msg: str) -> None:
        self.logs.append(msg)

    def remaining_transit_seconds(self, ship_symbol: str) -> int:
        return 0

    def remaining_cooldown_seconds(self, ship_symbol: str) -> int:
        return 0

    async def orbit(self, ship_symbol: str) -> None:
        self.calls.append(("orbit", ship_symbol))
        self.ships[ship_symbol]["nav"]["status"] = "IN_ORBIT"

    async def dock(self, ship_symbol: str) -> None:
        self.calls.append(("dock", ship_symbol))
        self.ships[ship_symbol]["nav"]["status"] = "DOCKED"

    async def refuel(self, ship_symbol: str, *, units: int | None = None, from_cargo: bool | None = None) -> None:
        self.calls.append(("refuel", ship_symbol, units))
        self.ships[ship_symbol]["fuel"]["current"] = self.ships[ship_symbol]["fuel"]["capacity"]

    async def patch_nav(self, ship_symbol: str, mode: str) -> None:
        self.calls.append(("patch_nav", ship_symbol, mode))
        self.ships[ship_symbol]["nav"]["flightMode"] = mode

    async def navigate(self, ship_symbol: str, wp: str) -> None:
        self.calls.append(("navigate", ship_symbol, wp))
        self.ships[ship_symbol]["nav"]["status"] = "IN_TRANSIT"
        self.ships[ship_symbol]["nav"]["route"] = {"destination": {"symbol": wp}}

    async def sell(self, ship_symbol: str, symbol: str, units: int) -> None:
        self.calls.append(("sell", ship_symbol, symbol, units))
        inv = self.ships[ship_symbol]["cargo"]["inventory"]
        for item in inv:
            if item["symbol"] == symbol:
                item["units"] = max(0, item["units"] - units)
        self.ships[ship_symbol]["cargo"]["inventory"] = [i for i in inv if i["units"] > 0]

    async def deliver_contract(self, contract_id: str, ship_symbol: str, symbol: str, units: int) -> None:
        self.calls.append(("deliver_contract", contract_id, ship_symbol, symbol, units))
        inv = self.ships[ship_symbol]["cargo"]["inventory"]
        for item in inv:
            if item["symbol"] == symbol:
                item["units"] = max(0, item["units"] - units)
        self.ships[ship_symbol]["cargo"]["inventory"] = [i for i in inv if i["units"] > 0]


def test_auto_stack_parses_cleanly_in_fsm_studio() -> None:
    tpl = (
        Path(__file__).resolve().parent.parent
        / "src"
        / "forktraders_tui"
        / "procedures"
        / "templates"
        / "auto_stack.py"
    )
    doc = parse_procedure_file(tpl, source_kind="template", readonly=True)
    assert doc["parse_error"] is None
    assert [d for d in doc["diagnostics"] if d["level"] == "error"] == []

    cat = builtin_catalog()
    assert any(s["name"] == "executing" for s in cat["states"])
    assert any(g["name"] == "has_queued_tasks" for g in cat["guards"])
    assert any(h["name"] == "enqueue_goto" for h in cat["hooks"])


async def test_shared_ship_ctx_persists_across_switch_to() -> None:
    from forktraders_tui.procedures.fsm import SpaceTradersFSM

    class FirstFSM(SpaceTradersFSM):
        """
        initial: ready
        transitions:
          - ready - start:handoff -> idle
        """

        name = "first_fsm"

        async def handoff(self, *_: Any, **__: Any) -> None:
            self.ctx.shared_note = "from-first"
            self.ctx.surveys = [{"signature": "s1"}]
            self.ctx.queue.append({"op": "deliver"})
            self.ctx.first_fsm = {"saved_step": 42}
            await self.api.switch_to(SecondFSM())

    class SecondFSM(SpaceTradersFSM):
        """
        initial: idle
        transitions:
          - idle - start -> idle
        """

        name = "second_fsm"

    store = _FakeStore()
    bus = EventBus()
    runner = ProcedureRunner(store, bus)  # type: ignore[arg-type]

    # Pre-seed a value on ship_ctx before attaching
    ship_ctx = runner.ship_ctx("SHIP-1")
    ship_ctx.home = "X1-TEST-A1"

    await runner.attach("SHIP-1", FirstFSM())
    await asyncio.sleep(0.08)

    active = runner.get_procedure("SHIP-1")
    assert active is not None
    assert active.name == "second_fsm"
    assert active.ctx is ship_ctx
    assert active.ctx.home == "X1-TEST-A1"
    assert active.ctx.shared_note == "from-first"
    assert active.ctx.surveys == [{"signature": "s1"}]
    assert active.ctx.queue == [{"op": "deliver"}]
    assert active.ctx.first_fsm == {"saved_step": 42}


async def test_auto_stack_uses_autostack_namespace_and_executes_sequence() -> None:
    from forktraders_tui.procedures.templates.auto_stack import AutoStack

    store = _FakeStore()
    bus = EventBus()
    runner = ProcedureRunner(store, bus)  # type: ignore[arg-type]

    answers: list[Any] = ["X1-TEST-B2", "COPPER_ORE", 4]

    async def fake_prompt(kind: str, spec: dict[str, Any]) -> Any:
        return answers.pop(0) if answers else None

    runner.set_prompt_handler(fake_prompt)
    proc = AutoStack()
    await runner.attach("SHIP-1", proc)
    await asyncio.sleep(0.02)

    assert proc.current == "idle"
    assert isinstance(proc.ctx.autostack, dict)
    assert proc.ctx.autostack["queue"] == []

    # Enqueue goto -> starts executing -> waits for arrival
    await runner.fire_ui_event("SHIP-1", "add_goto")
    await asyncio.sleep(0.05)
    assert proc.current == "waiting"
    assert proc.ctx.autostack["last_target"] == "X1-TEST-B2"

    # Enqueue deliver & sell while in transit (stored inside ctx.autostack)
    await runner.fire_ui_event("SHIP-1", "add_deliver")
    await runner.fire_ui_event("SHIP-1", "add_sell")
    await asyncio.sleep(0.05)
    assert len(proc.ctx.autostack["queue"]) == 2
    assert proc.ctx.queue == []  # does not touch shared root queue

    # Arrive -> executes deliver & sell sequentially -> idle
    store.ships["SHIP-1"]["nav"]["status"] = "IN_ORBIT"
    store.ships["SHIP-1"]["nav"]["waypointSymbol"] = "X1-TEST-B2"
    await bus.publish(ShipArrived(ship_symbol="SHIP-1", waypoint_symbol="X1-TEST-B2"))
    await asyncio.sleep(0.1)

    assert ("deliver_contract", "contract-12345", "SHIP-1", "IRON_ORE", 8) in store.calls
    assert ("sell", "SHIP-1", "COPPER_ORE", 4) in store.calls
    assert proc.current == "idle"
    assert proc.ctx.autostack["queue"] == []


async def test_auto_stack_call_op_with_int_ref_and_di() -> None:
    from forktraders_tui.procedures.templates.auto_stack import AutoStack
    from forktraders_tui.ui.widgets.auto_view import _format_ctx_value

    store = _FakeStore()
    bus = EventBus()
    runner = ProcedureRunner(store, bus)  # type: ignore[arg-type]
    proc = AutoStack()
    await runner.attach("SHIP-1", proc)
    await asyncio.sleep(0.02)

    seen: list[tuple[str, int]] = []

    async def custom_step(ship: Any, ctx: Any) -> None:
        seen.append((ship.symbol, len(ctx.autostack.procs)))

    proc.ctx.autostack.procs[74631] = custom_step
    proc.ctx.autostack.queue.append({"op": "call", "ref": 74631})

    auto_ref = proc.register_proc(lambda api: seen.append((api.ship_symbol, 99)), append=True)
    assert isinstance(auto_ref, int)
    assert 10000 <= auto_ref <= 99999

    # Formatting ctx with callable values must not crash UI rendering
    rendered_all = _format_ctx_value(proc.ctx.autostack.to_dict())
    assert rendered_all.startswith('{"queue":')
    rendered_procs = _format_ctx_value(proc.ctx.autostack.procs.to_dict())
    assert "custom_step" in rendered_procs

    await runner.fire_ui_event("SHIP-1", "resume")
    await asyncio.sleep(0.05)

    assert ("SHIP-1", 2) in seen
    assert ("SHIP-1", 99) in seen
    assert proc.current == "idle"
    assert proc.ctx.autostack["queue"] == []



