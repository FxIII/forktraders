"""Tests for the [6] REPL view and async Python evaluator."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from textual.widgets import TextArea

from forktraders_tui.app import ForkTradersTuiApp
from forktraders_tui.config import TuiProfile
from forktraders_tui.ui.widgets.repl_view import ReplView, execute_repl_code


async def test_execute_repl_code_expr_assign_and_await() -> None:
    ns: dict[str, object] = {}

    has_val, val, out, err = await execute_repl_code("1 + 2 * 3", ns)
    assert has_val is True
    assert val == 7
    assert out == ""
    assert err == ""

    has_val, val, _, _ = await execute_repl_code("x = 40\ny = x + 2", ns)
    assert has_val is False
    assert ns["x"] == 40
    assert ns["y"] == 42

    has_val, val, out, _ = await execute_repl_code("print('hi')\ny + 8", ns)
    assert has_val is True
    assert val == 50
    assert out.strip() == "hi"

    async def _double(n: int) -> int:
        await asyncio.sleep(0)
        return n * 2

    ns["double"] = _double
    has_val, val, _, _ = await execute_repl_code("res = await double(y)\nres", ns)
    assert has_val is True
    assert val == 84
    assert ns["res"] == 84


async def test_repl_tab_focus_escape_and_tab_switch() -> None:
    client = SimpleNamespace(
        set_token=lambda _tok: None,
        aclose=AsyncMock(return_value=None),
        get_my_agent=AsyncMock(
            return_value={"symbol": "TEST", "credits": 1000, "headquarters": "X1-TEST-A1"}
        ),
        get_my_ships=AsyncMock(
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
        ),
        get_contracts=AsyncMock(return_value=[]),
        get_market=AsyncMock(return_value={"symbol": "X1-TEST-A1", "tradeGoods": []}),
        get_shipyard=AsyncMock(return_value=None),
        get_construction=AsyncMock(return_value=None),
        get_system=AsyncMock(return_value={"symbol": "X1-TEST", "type": "RED_STAR", "x": 0, "y": 0}),
        get_waypoints=AsyncMock(
            return_value=[{"symbol": "X1-TEST-A1", "type": "ASTEROID", "x": 0, "y": 0, "traits": []}]
        ),
    )
    profile = TuiProfile(name="test", base_url="http://localhost:9999", token="tok", agent_symbol="TEST")
    app = ForkTradersTuiApp(profile=profile, client=client, auto_connect_socket=False)  # type: ignore[arg-type]

    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.05)
        app.store.selected_ship_symbol = "PROBE-1"

        await pilot.press("6")
        await pilot.pause(0.05)
        assert app._active_tab == "repl-view"
        repl = app.query_one("#repl-view", ReplView)
        inp = repl.query_one("#repl-input", TextArea)
        assert app.focused is inp

        # Typing digits goes into TextArea and does NOT switch tabs
        await pilot.press("1", "+", "2")
        await pilot.pause(0.02)
        assert app._active_tab == "repl-view"
        assert inp.text == "1+2"

        # Shift+Enter inserts newline without executing; Enter executes multiline block
        inp.load_text("if True:")
        inp.move_cursor(inp.document.end)
        await pilot.press("shift+enter")
        await pilot.pause(0.02)
        assert "\n    " in inp.text
        inp.load_text("a = 10\nb = 32\nctx.total = a + b")
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert app.procedure_runner.ship_ctx("PROBE-1").total == 42

        # Execute Python expression touching live ctx and Box-wrapped globals
        inp.load_text("ctx.tag = ship.nav.waypointSymbol; ships.PROBE_1.symbol")
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert app.procedure_runner.ship_ctx("PROBE-1").tag == "X1-TEST-A1"

        # Dict indexing still works alongside dot access
        inp.load_text("ctx.sym = ship['symbol']; ctx.sym")
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert app.procedure_runner.ship_ctx("PROBE-1").sym == "PROBE-1"

        # Bare ship has passive ManualProcedure with live proc.api and full globals
        inp.load_text(
            "self = proc\n"
            "ctx.from_manual = (self.name, self.api.ship_symbol, agent.symbol, len(self.api.waypoints))"
        )
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert tuple(app.procedure_runner.ship_ctx("PROBE-1").from_manual) == (
            "manual",
            "PROBE-1",
            "TEST",
            1,
        )

        # QueryList works on wrapped ship.cargo.inventory and live aligned globals
        inp.load_text(
            "ctx.q = ("
            "type(ship.cargo.inventory).__name__, "
            "wps.where(type='ASTEROID').symbol.to_list(), "
            "ship is proc.api.ship, "
            "wps is proc.api.wps, "
            "waypoints is proc.api.waypoints, "
            "wp is proc.api.wp, "
            "api is proc.api, "
            "client is store.client"
            ")"
        )
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert tuple(app.procedure_runner.ship_ctx("PROBE-1").q) == (
            "QueryList",
            ["X1-TEST-A1"],
            True,
            True,
            True,
            True,
            True,
            True,
        )

        # reset() clears user-defined variables that shadowed globals
        inp.load_text("custom_var = 99")
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert repl._user_ns["custom_var"] == 99
        inp.load_text("reset()")
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert "custom_var" not in repl._user_ns

        # Esc exits Input focus -> pressing 'i' re-enters Input
        await pilot.press("escape")
        await pilot.pause(0.02)
        assert app.focused is repl
        assert app._active_tab == "repl-view"

        await pilot.press("i")
        await pilot.pause(0.02)
        assert app.focused is inp

        # Esc again -> '1' switches back to ops-view
        await pilot.press("escape")
        await pilot.pause(0.02)
        await pilot.press("1")
        await pilot.pause(0.05)
        assert app._active_tab == "ops-view"

        # Go back to REPL (focus inside TextArea) and click [1] OPS tab directly
        await pilot.press("6")
        await pilot.pause(0.05)
        assert app._active_tab == "repl-view"
        assert app.focused is inp
        await pilot.click("#tab-ops")
        await pilot.pause(0.05)
        assert app._active_tab == "ops-view"
        assert app.focused is not inp


async def test_repl_call_helper_injects_live_scope() -> None:
    from box import Box

    ns_context = {
        "ship": {"symbol": "SHIP-9"},
        "contracts": [{"id": "c-1"}],
        "markets": {"X1-A1": {"symbol": "X1-A1"}},
        "ctx": Box({"count": 0}, default_box=True),
    }
    repl = ReplView(context_provider=lambda: ns_context)
    exec_ns = repl._build_exec_namespace()

    def sync_fn(ship, contracts, bonus=1):
        return (ship.symbol, len(contracts), bonus)

    async def async_fn(markets, ctx):
        await asyncio.sleep(0)
        ctx["count"] += 1
        return list(markets.keys())

    exec_ns["sync_fn"] = sync_fn
    exec_ns["async_fn"] = async_fn

    has_val, val, _, _ = await execute_repl_code("call(sync_fn, bonus=5)", exec_ns)
    assert has_val is True
    assert val == ("SHIP-9", 1, 5)

    has_val, val, _, _ = await execute_repl_code("await call(async_fn)", exec_ns)
    assert has_val is True
    assert val == ["X1-A1"]
    assert ns_context["ctx"]["count"] == 1

