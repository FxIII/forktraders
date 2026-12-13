"""M2 integration tests: FleetNavService, `/v2/my/ships*` routes, lazy arrival, warp, jump, cooldown, and Socket.IO."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest
from surrealdb import AsyncSurreal

from forktraders.cli.main import create_account
from forktraders.config import AppSettings
from forktraders.db.client import apply_schema, open_surreal, record_id
from forktraders.domain.errors import ErrorCode
from forktraders.domain.simulation import MarketTradeKind, TradeQuote
from forktraders.main import create_app
from forktraders.schemas.enums import ShipModuleSymbol, SupplyLevel, TradeSymbol
from forktraders.schemas.transactions import MarketTransaction
from forktraders.schemas.world import Construction, MarketTradeGood, Waypoint
from forktraders.services.status_service import perform_universe_reset
from forktraders.sim.default.profile import create_default_registry
from forktraders.sim.registry import SimulationContext


class _MutableClock:
    """Deterministic controllable UTC clock for testing lazy arrival & cooldown expiry."""

    def __init__(self, initial: datetime) -> None:
        self.current = initial

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


class _RecordingMarketSimulator:
    """Minimal MarketSimulator recording `quote_trade` calls for ANTIMATTER jump tests."""

    def __init__(self, price_override: int | None = None) -> None:
        self.price_override = price_override
        self.calls: list[tuple[str, TradeSymbol, MarketTradeKind, int]] = []

    async def quote_trade(
        self,
        waypoint: Waypoint,
        good: MarketTradeGood,
        trade_type: MarketTradeKind,
        units: int,
        now: datetime,  # noqa: ARG002
    ) -> TradeQuote:
        self.calls.append((waypoint.symbol, good.symbol, trade_type, units))
        price = self.price_override if self.price_override is not None else good.purchasePrice
        updated = good.model_copy(update={"purchasePrice": price + 5})
        return TradeQuote(
            price_per_unit=price,
            total_price=price * units,
            updated_good=updated,
        )

    async def evolve_market(
        self,
        waypoint: Waypoint,  # noqa: ARG002
        current_goods: Sequence[MarketTradeGood],
        recent_transactions: Sequence[MarketTransaction],  # noqa: ARG002
        construction: Construction | None,  # noqa: ARG002
        last_updated_at: datetime,  # noqa: ARG002
        now: datetime,  # noqa: ARG002
    ) -> list[MarketTradeGood]:
        return list(current_goods)


def _collect_null_paths(obj: Any, prefix: str = "") -> list[str]:
    found: list[str] = []
    if obj is None:
        found.append(prefix)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            child = f"{prefix}.{k}" if prefix else k
            found.extend(_collect_null_paths(v, child))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            found.extend(_collect_null_paths(v, f"{prefix}[{i}]"))
    return found


@pytest.fixture
def m2_settings() -> AppSettings:
    return AppSettings(
        surreal_url="mem://",
        surreal_ns="test_m2",
        surreal_db="universe",
        jwt_secret="m2-test-jwt-secret-key-32-bytes-minimum!!",
        rate_limit_burst=200,
        rate_limit_per_second=100.0,
    )


@pytest.fixture
async def m2_db(m2_settings: AppSettings) -> AsyncIterator[AsyncSurreal]:
    async with open_surreal(m2_settings) as db:
        await apply_schema(db)
        registry = create_default_registry()
        bundle = registry.build(m2_settings, SimulationContext(db=db))
        await perform_universe_reset(
            db,
            bundle.universe,
            reset_id="reset-m2-nav",
            now=datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC),
        )
        yield db


async def _register_agent(
    client: TestClient,
    db: AsyncSurreal,
    settings: AppSettings,
    *,
    account_id: str,
    symbol: str,
    faction: str = "COSMIC",
) -> tuple[dict[str, str], str]:
    _, acc_token = await create_account(db, settings, account_id=account_id, email=None)
    reg = client.post(
        "/v2/register",
        headers={"Authorization": f"Bearer {acc_token}"},
        json={"symbol": symbol, "faction": faction},
    )
    assert reg.status_code == 201, reg.text
    token = reg.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}, token


async def test_ships_list_get_nav_auth_isolation_and_no_nulls(
    m2_settings: AppSettings,
    m2_db: AsyncSurreal,
) -> None:
    app = create_app(m2_settings, db=m2_db)
    with TestClient(app) as client:
        # Unauthenticated request rejected with 401
        assert client.get("/v2/my/ships").status_code == 401

        hdr_a, _ = await _register_agent(
            client, m2_db, m2_settings, account_id="acc-a", symbol="PILOTA"
        )
        hdr_b, _ = await _register_agent(
            client, m2_db, m2_settings, account_id="acc-b", symbol="PILOTB"
        )

        ships_res = client.get("/v2/my/ships?page=1&limit=1", headers=hdr_a)
        assert ships_res.status_code == 200
        body = ships_res.json()
        assert _collect_null_paths(body) == []
        assert body["meta"]["page"] == 1
        assert body["meta"]["limit"] == 1
        assert body["meta"]["total"] >= 2
        assert len(body["data"]) == 1

        ship_sym = body["data"][0]["symbol"]
        one_res = client.get(f"/v2/my/ships/{ship_sym}", headers=hdr_a)
        assert one_res.status_code == 200
        assert _collect_null_paths(one_res.json()) == []
        assert one_res.json()["data"]["symbol"] == ship_sym

        nav_res = client.get(f"/v2/my/ships/{ship_sym}/nav", headers=hdr_a)
        assert nav_res.status_code == 200
        assert nav_res.json()["data"]["status"] == "DOCKED"

        # Agent B cannot access Agent A's ship
        other_res = client.get(f"/v2/my/ships/{ship_sym}", headers=hdr_b)
        assert other_res.status_code == 404
        assert other_res.json()["error"]["code"] == int(ErrorCode.NOT_FOUND)


async def test_state_machine_preconditions_navigate_lazy_arrival_and_socketio(
    m2_settings: AppSettings,
    m2_db: AsyncSurreal,
) -> None:
    app = create_app(m2_settings, db=m2_db)
    clock = _MutableClock(datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC))

    with TestClient(app) as client:
        app.state.fleet_nav_service._clock = clock
        app.sio.emit = AsyncMock()  # type: ignore[method-assign]

        hdr, _ = await _register_agent(
            client, m2_db, m2_settings, account_id="acc-nav", symbol="NAVIGATOR"
        )
        ships = client.get("/v2/my/ships", headers=hdr).json()["data"]
        # Pick command frigate (has fuel capacity > 0)
        ship = next(s for s in ships if s["fuel"]["capacity"] > 0)
        ship_sym = ship["symbol"]
        origin_sys = ship["nav"]["systemSymbol"]
        origin_wp = ship["nav"]["waypointSymbol"]

        # Find a distant waypoint in the same system and a waypoint in another system
        wps = client.get(f"/v2/systems/{origin_sys}/waypoints?limit=20", headers=hdr).json()["data"]
        origin_obj = next(w for w in wps if w["symbol"] == origin_wp)
        dest_wp = max(
            (w for w in wps if w["symbol"] != origin_wp),
            key=lambda w: (w["x"] - origin_obj["x"]) ** 2 + (w["y"] - origin_obj["y"]) ** 2,
        )["symbol"]
        systems = client.get("/v2/systems?limit=20", headers=hdr).json()["data"]
        other_sys = next(s["symbol"] for s in systems if s["symbol"] != origin_sys)
        other_wps = client.get(f"/v2/systems/{other_sys}/waypoints?limit=20", headers=hdr).json()[
            "data"
        ]
        other_sys_wp = other_wps[0]["symbol"]

        # Idempotent dock while DOCKED
        dock1 = client.post(f"/v2/my/ships/{ship_sym}/dock", headers=hdr)
        assert dock1.status_code == 200
        assert dock1.json()["data"]["nav"]["status"] == "DOCKED"

        # Navigate while DOCKED -> 400 SHIP_NOT_IN_ORBIT
        nav_docked = client.post(
            f"/v2/my/ships/{ship_sym}/navigate",
            headers=hdr,
            json={"waypointSymbol": dest_wp},
        )
        assert nav_docked.status_code == 400
        assert nav_docked.json()["error"]["code"] == int(ErrorCode.SHIP_NOT_IN_ORBIT)
        app.sio.emit.assert_not_awaited()

        # Orbit (and idempotent orbit)
        orb1 = client.post(f"/v2/my/ships/{ship_sym}/orbit", headers=hdr)
        assert orb1.status_code == 200
        assert orb1.json()["data"]["nav"]["status"] == "IN_ORBIT"
        orb2 = client.post(f"/v2/my/ships/{ship_sym}/orbit", headers=hdr)
        assert orb2.status_code == 200
        assert orb2.json()["data"]["nav"]["status"] == "IN_ORBIT"

        # Precondition errors in orbit
        same_dest = client.post(
            f"/v2/my/ships/{ship_sym}/navigate",
            headers=hdr,
            json={"waypointSymbol": origin_wp},
        )
        assert same_dest.status_code == 400
        assert same_dest.json()["error"]["code"] == int(ErrorCode.NAVIGATE_SAME_DESTINATION)

        outside_dest = client.post(
            f"/v2/my/ships/{ship_sym}/navigate",
            headers=hdr,
            json={"waypointSymbol": other_sys_wp},
        )
        assert outside_dest.status_code == 400
        assert outside_dest.json()["error"]["code"] == int(ErrorCode.NAVIGATE_OUTSIDE_SYSTEM)

        missing_dest = client.post(
            f"/v2/my/ships/{ship_sym}/navigate",
            headers=hdr,
            json={"waypointSymbol": "X1-NOPE-Z99"},
        )
        assert missing_dest.status_code == 404
        assert missing_dest.json()["error"]["code"] == int(ErrorCode.NAVIGATE_INVALID_DESTINATION)

        # Valid navigate -> IN_TRANSIT + Socket.IO departure emission
        initial_fuel = ship["fuel"]["current"]
        nav_res = client.post(
            f"/v2/my/ships/{ship_sym}/navigate",
            headers=hdr,
            json={"waypointSymbol": dest_wp},
        )
        assert nav_res.status_code == 200, nav_res.text
        nav_body = nav_res.json()
        assert _collect_null_paths(nav_body) == []
        assert nav_body["data"]["nav"]["status"] == "IN_TRANSIT"
        assert nav_body["data"]["nav"]["waypointSymbol"] == dest_wp
        assert nav_body["data"]["nav"]["route"]["origin"]["symbol"] == origin_wp
        assert nav_body["data"]["nav"]["route"]["destination"]["symbol"] == dest_wp
        assert nav_body["data"]["fuel"]["current"] < initial_fuel
        assert nav_body["data"]["fuel"]["consumed"]["amount"] > 0

        app.sio.emit.assert_awaited_once()
        emit_args, emit_kwargs = app.sio.emit.call_args
        assert emit_args[0] == f"systems.{origin_sys}.departure"
        assert emit_args[1]["shipSymbol"] == ship_sym
        assert emit_kwargs["room"] == f"system:{origin_sys}"

        # While IN_TRANSIT: dock, orbit, navigate all fail with 400
        assert client.post(f"/v2/my/ships/{ship_sym}/dock", headers=hdr).status_code == 400
        assert client.post(f"/v2/my/ships/{ship_sym}/orbit", headers=hdr).status_code == 400
        in_tr = client.post(
            f"/v2/my/ships/{ship_sym}/navigate",
            headers=hdr,
            json={"waypointSymbol": origin_wp},
        )
        assert in_tr.status_code == 400
        assert in_tr.json()["error"]["code"] == int(ErrorCode.NAVIGATE_IN_TRANSIT)

        # Still IN_TRANSIT 1 second later
        clock.advance(1)
        mid_nav = client.get(f"/v2/my/ships/{ship_sym}/nav", headers=hdr)
        assert mid_nav.status_code == 200
        assert mid_nav.json()["data"]["status"] == "IN_TRANSIT"

        # Advance past arrival -> lazy arrival transitions to IN_ORBIT
        arrival_dt = datetime.fromisoformat(nav_body["data"]["nav"]["route"]["arrival"])
        delta_s = int((arrival_dt - clock.current).total_seconds()) + 5
        clock.advance(delta_s)

        arrived = client.get(f"/v2/my/ships/{ship_sym}", headers=hdr)
        assert arrived.status_code == 200
        assert arrived.json()["data"]["nav"]["status"] == "IN_ORBIT"
        assert arrived.json()["data"]["nav"]["waypointSymbol"] == dest_wp

        # Can now dock at destination
        docked = client.post(f"/v2/my/ships/{ship_sym}/dock", headers=hdr)
        assert docked.status_code == 200
        assert docked.json()["data"]["nav"]["status"] == "DOCKED"


async def test_patch_nav_stationary_and_in_transit_recalculation(
    m2_settings: AppSettings,
    m2_db: AsyncSurreal,
) -> None:
    app = create_app(m2_settings, db=m2_db)
    clock = _MutableClock(datetime(2026, 12, 4, 13, 0, 0, tzinfo=UTC))

    with TestClient(app) as client:
        app.state.fleet_nav_service._clock = clock
        hdr, _ = await _register_agent(
            client, m2_db, m2_settings, account_id="acc-patch", symbol="PATCHER"
        )
        ships = client.get("/v2/my/ships", headers=hdr).json()["data"]
        ship = next(s for s in ships if s["fuel"]["capacity"] > 0)
        ship_sym = ship["symbol"]
        origin_sys = ship["nav"]["systemSymbol"]
        origin_wp = ship["nav"]["waypointSymbol"]

        # Stationary PATCH: CRUISE -> DRIFT
        p1 = client.patch(
            f"/v2/my/ships/{ship_sym}/nav",
            headers=hdr,
            json={"flightMode": "DRIFT"},
        )
        assert p1.status_code == 200
        assert p1.json()["data"]["nav"]["flightMode"] == "DRIFT"
        assert p1.json()["data"]["events"] == []

        # Orbit and navigate in DRIFT (slow, long arrival) to a distant waypoint
        client.post(f"/v2/my/ships/{ship_sym}/orbit", headers=hdr)
        wps = client.get(f"/v2/systems/{origin_sys}/waypoints?limit=20", headers=hdr).json()["data"]
        origin_obj = next(w for w in wps if w["symbol"] == origin_wp)
        dest_wp = max(
            (w for w in wps if w["symbol"] != origin_wp),
            key=lambda w: (w["x"] - origin_obj["x"]) ** 2 + (w["y"] - origin_obj["y"]) ** 2,
        )["symbol"]
        nav_res = client.post(
            f"/v2/my/ships/{ship_sym}/navigate",
            headers=hdr,
            json={"waypointSymbol": dest_wp},
        )
        assert nav_res.status_code == 200
        drift_arrival = datetime.fromisoformat(nav_res.json()["data"]["nav"]["route"]["arrival"])
        fuel_before_patch = nav_res.json()["data"]["fuel"]["current"]

        # Advance 2 seconds and switch mid-transit DRIFT -> BURN
        clock.advance(2)
        p2 = client.patch(
            f"/v2/my/ships/{ship_sym}/nav",
            headers=hdr,
            json={"flightMode": "BURN"},
        )
        assert p2.status_code == 200, p2.text
        p2_data = p2.json()["data"]
        assert p2_data["nav"]["status"] == "IN_TRANSIT"
        assert p2_data["nav"]["flightMode"] == "BURN"
        burn_arrival = datetime.fromisoformat(p2_data["nav"]["route"]["arrival"])
        assert burn_arrival < drift_arrival
        assert p2_data["fuel"]["current"] <= fuel_before_patch


async def test_warp_requires_module_and_crosses_systems(
    m2_settings: AppSettings,
    m2_db: AsyncSurreal,
) -> None:
    app = create_app(m2_settings, db=m2_db)
    clock = _MutableClock(datetime(2026, 12, 4, 14, 0, 0, tzinfo=UTC))

    with TestClient(app) as client:
        app.state.fleet_nav_service._clock = clock
        app.sio.emit = AsyncMock()  # type: ignore[method-assign]

        hdr, _ = await _register_agent(
            client, m2_db, m2_settings, account_id="acc-warp", symbol="WARPER"
        )
        ships = client.get("/v2/my/ships", headers=hdr).json()["data"]
        ship = next(s for s in ships if s["fuel"]["capacity"] > 0)
        ship_sym = ship["symbol"]
        origin_sys = ship["nav"]["systemSymbol"]
        origin_wp = ship["nav"]["waypointSymbol"]

        client.post(f"/v2/my/ships/{ship_sym}/orbit", headers=hdr)

        systems = client.get("/v2/systems?limit=20", headers=hdr).json()["data"]
        target_sys = next(s["symbol"] for s in systems if s["symbol"] != origin_sys)
        target_wps = client.get(f"/v2/systems/{target_sys}/waypoints?limit=20", headers=hdr).json()[
            "data"
        ]
        target_wp = target_wps[0]["symbol"]

        # Ensure ship has NO warp drive module first -> 400 SHIP_MISSING_MODULE
        await m2_db.query(
            "UPDATE $ship_id SET modules = [];",
            {"ship_id": record_id("ship", ship_sym)},
        )
        no_mod = client.post(
            f"/v2/my/ships/{ship_sym}/warp",
            headers=hdr,
            json={"waypointSymbol": target_wp},
        )
        assert no_mod.status_code == 400
        assert no_mod.json()["error"]["code"] == int(ErrorCode.SHIP_MISSING_MODULE)

        # Install MODULE_WARP_DRIVE_I and give plenty of fuel directly in SurrealDB
        await m2_db.query(
            """
            UPDATE $ship_id SET
                modules = array::append(modules, {
                    symbol: $mod_sym,
                    name: 'Warp Drive I',
                    description: 'Basic inter-system warp drive.',
                    range: 2000,
                    requirements: { power: 3, crew: 2, slots: 1 }
                }),
                fuel.capacity = 5000,
                fuel.current = 5000;
            """,
            {
                "ship_id": record_id("ship", ship_sym),
                "mod_sym": ShipModuleSymbol.MODULE_WARP_DRIVE_I.value,
            },
        )

        # Same-system warp rejected
        same_wps = client.get(f"/v2/systems/{origin_sys}/waypoints?limit=20", headers=hdr).json()[
            "data"
        ]
        same_sys_wp = next(w["symbol"] for w in same_wps if w["symbol"] != origin_wp)
        same_sys_err = client.post(
            f"/v2/my/ships/{ship_sym}/warp",
            headers=hdr,
            json={"waypointSymbol": same_sys_wp},
        )
        assert same_sys_err.status_code == 400
        assert same_sys_err.json()["error"]["code"] == int(ErrorCode.NAVIGATE_INVALID_DESTINATION)

        # Valid cross-system warp
        warp_res = client.post(
            f"/v2/my/ships/{ship_sym}/warp",
            headers=hdr,
            json={"waypointSymbol": target_wp},
        )
        assert warp_res.status_code == 200, warp_res.text
        warp_data = warp_res.json()["data"]
        assert warp_data["nav"]["status"] == "IN_TRANSIT"
        assert warp_data["nav"]["systemSymbol"] == target_sys
        assert warp_data["nav"]["waypointSymbol"] == target_wp
        assert warp_data["fuel"]["current"] < 5000
        app.sio.emit.assert_awaited_once()

        # Lazy arrival records visited_system edge
        arrival_dt = datetime.fromisoformat(warp_data["nav"]["route"]["arrival"])
        clock.advance(int((arrival_dt - clock.current).total_seconds()) + 5)
        arrived = client.get(f"/v2/my/ships/{ship_sym}", headers=hdr)
        assert arrived.status_code == 200
        assert arrived.json()["data"]["nav"]["status"] == "IN_ORBIT"
        assert arrived.json()["data"]["nav"]["systemSymbol"] == target_sys


async def test_jump_over_jump_connected_with_antimatter_and_cooldown_200_vs_204(
    m2_settings: AppSettings,
    m2_db: AsyncSurreal,
) -> None:
    registry = create_default_registry()
    base_bundle = registry.build(m2_settings, SimulationContext(db=m2_db))
    market_sim = _RecordingMarketSimulator(price_override=2500)
    custom_bundle = replace(base_bundle, market=market_sim)

    app = create_app(m2_settings, sim_bundle=custom_bundle, db=m2_db)
    clock = _MutableClock(datetime(2026, 12, 4, 15, 0, 0, tzinfo=UTC))

    with TestClient(app) as client:
        app.state.fleet_nav_service._clock = clock
        app.sio.emit = AsyncMock()  # type: ignore[method-assign]

        hdr, _ = await _register_agent(
            client, m2_db, m2_settings, account_id="acc-jump", symbol="JUMPER"
        )
        ships = client.get("/v2/my/ships", headers=hdr).json()["data"]
        ship_sym = ships[0]["symbol"]

        # Initially no cooldown -> 204 No Content
        cd_initial = client.get(f"/v2/my/ships/{ship_sym}/cooldown", headers=hdr)
        assert cd_initial.status_code == 204
        assert cd_initial.content == b""

        # Find a connected pair of JUMP_GATE waypoints from the universe
        conn_res = await m2_db.query(
            "SELECT in.symbol AS origin, out.symbol AS dest FROM jump_connected LIMIT 1;"
        )
        assert conn_res and conn_res[0], "Expected at least one jump_connected edge in universe"
        origin_gate = conn_res[0][0]["origin"]
        dest_gate = conn_res[0][0]["dest"]

        origin_wp_res = await m2_db.query(
            "SELECT * FROM $id LIMIT 1;", {"id": record_id("waypoint", origin_gate)}
        )
        origin_wp_row = origin_wp_res[0][0]
        origin_sys = origin_wp_row["system_symbol"]

        # Ensure both gates are complete (not under construction) and seed ANTIMATTER market at origin_gate
        await m2_db.query(
            """
            UPDATE $orig SET is_under_construction = false;
            UPDATE $dest SET is_under_construction = false;
            UPSERT $mkt CONTENT {
                waypoint: $orig,
                symbol: $orig_sym,
                system_symbol: $orig_sys,
                exports: [{ symbol: 'ANTIMATTER', name: 'Antimatter', description: 'Jump fuel' }],
                imports: [],
                exchange: [],
                trade_goods: [{
                    symbol: 'ANTIMATTER',
                    type: 'EXPORT',
                    tradeVolume: 10,
                    supply: $supply,
                    purchasePrice: 2500,
                    sellPrice: 2000
                }],
                last_updated_at: $now_iso,
                version: 1
            };
            UPDATE $ship_id SET
                nav.status = 'IN_ORBIT',
                nav.systemSymbol = $orig_sys,
                nav.waypointSymbol = $orig_sym;
            """,
            {
                "orig": record_id("waypoint", origin_gate),
                "dest": record_id("waypoint", dest_gate),
                "mkt": record_id("market", origin_gate),
                "orig_sym": origin_gate,
                "orig_sys": origin_sys,
                "supply": SupplyLevel.MODERATE.value,
                "now_iso": clock.current.isoformat(),
                "ship_id": record_id("ship", ship_sym),
            },
        )

        # Jump to unconnected gate (pick another waypoint that is a JUMP_GATE not connected, or create one)
        unconnected_gate = f"{origin_sys}-UNCONN-JG"
        await m2_db.query(
            """
            UPSERT $wp CONTENT {
                symbol: $sym,
                system: $sys_ref,
                system_symbol: $sys_sym,
                type: 'JUMP_GATE',
                x: 99,
                y: 99,
                orbitals: [],
                traits: [],
                modifiers: [],
                is_under_construction: false,
                version: 1
            };
            """,
            {
                "wp": record_id("waypoint", unconnected_gate),
                "sym": unconnected_gate,
                "sys_ref": record_id("system", origin_sys),
                "sys_sym": origin_sys,
            },
        )
        bad_jump = client.post(
            f"/v2/my/ships/{ship_sym}/jump",
            headers=hdr,
            json={"waypointSymbol": unconnected_gate},
        )
        assert bad_jump.status_code == 400
        assert bad_jump.json()["error"]["code"] == int(ErrorCode.JUMP_GATE_NOT_CONNECTED)

        # Credits before valid jump
        agent_before = client.get("/v2/my/agent", headers=hdr).json()["data"]
        credits_before = agent_before["credits"]

        # Valid jump over jump_connected + ANTIMATTER purchase via MarketSimulator.quote_trade
        jump_res = client.post(
            f"/v2/my/ships/{ship_sym}/jump",
            headers=hdr,
            json={"waypointSymbol": dest_gate},
        )
        assert jump_res.status_code == 200, jump_res.text
        jump_body = jump_res.json()
        assert _collect_null_paths(jump_body) == []
        jdata = jump_body["data"]
        assert jdata["nav"]["status"] == "IN_ORBIT"
        assert jdata["nav"]["waypointSymbol"] == dest_gate
        assert jdata["cooldown"]["totalSeconds"] > 0
        assert jdata["cooldown"]["remainingSeconds"] > 0
        assert jdata["transaction"]["tradeSymbol"] == "ANTIMATTER"
        assert jdata["transaction"]["units"] == 1
        assert jdata["transaction"]["totalPrice"] == 2500
        assert jdata["agent"]["credits"] == credits_before - 2500

        # MarketSimulator.quote_trade was invoked for ANTIMATTER
        assert market_sim.calls == [
            (origin_gate, TradeSymbol.ANTIMATTER, MarketTradeKind.PURCHASE, 1)
        ]

        # Socket.IO departure emitted to origin system room
        app.sio.emit.assert_awaited_once()
        emit_args, emit_kwargs = app.sio.emit.call_args
        assert emit_args[0] == f"systems.{origin_sys}.departure"
        assert emit_kwargs["room"] == f"system:{origin_sys}"

        # GET /cooldown returns 200 with active cooldown
        cd_active = client.get(f"/v2/my/ships/{ship_sym}/cooldown", headers=hdr)
        assert cd_active.status_code == 200
        assert cd_active.json()["data"]["remainingSeconds"] > 0

        # Attempting to jump again while on cooldown -> 409 COOLDOWN_CONFLICT
        cd_conflict = client.post(
            f"/v2/my/ships/{ship_sym}/jump",
            headers=hdr,
            json={"waypointSymbol": origin_gate},
        )
        assert cd_conflict.status_code == 409
        assert cd_conflict.json()["error"]["code"] == int(ErrorCode.COOLDOWN_CONFLICT)

        # Advance clock past cooldown expiration -> GET /cooldown returns 204 No Content
        clock.advance(jdata["cooldown"]["totalSeconds"] + 5)
        cd_expired = client.get(f"/v2/my/ships/{ship_sym}/cooldown", headers=hdr)
        assert cd_expired.status_code == 204
        assert cd_expired.content == b""


def test_main_wraps_socketio_asgi_path_and_exposes_state(
    m2_settings: AppSettings,
    m2_db: AsyncSurreal,
) -> None:
    app = create_app(m2_settings, db=m2_db)
    assert app.socketio_app.engineio_path == "/v2/my/socket.io/"
    assert app.state.sio is app.sio
    assert app.state.fleet_nav_service is not None
