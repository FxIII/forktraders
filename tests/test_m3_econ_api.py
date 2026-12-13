"""M3 integration & concurrency tests: markets, shipyards, cargo, refuel, modifications, and OCC."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest
from surrealdb import AsyncSurreal

from forktraders.cli.main import create_account
from forktraders.config import AppSettings
from forktraders.db.client import apply_schema, open_surreal, record_id
from forktraders.domain.errors import ErrorCode
from forktraders.main import create_app
from forktraders.schemas.enums import TradeSymbol, WaypointTraitSymbol
from forktraders.services.fleet_cargo import FleetCargoService
from forktraders.services.fleet_nav import FleetNavService
from forktraders.services.fleet_shipyard import FleetShipyardService
from forktraders.services.market_service import MarketService
from forktraders.services.shipyard_service import ShipyardService
from forktraders.services.status_service import perform_universe_reset
from forktraders.sim.default.profile import create_default_registry
from forktraders.sim.registry import SimulationContext


class _MutableClock:
    """Deterministic controllable UTC clock for testing lazy arrival & market/shipyard visibility."""

    def __init__(self, initial: datetime) -> None:
        self.current = initial

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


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
def m3_settings() -> AppSettings:
    return AppSettings(
        surreal_url="mem://",
        surreal_ns="test_m3",
        surreal_db="universe",
        jwt_secret="m3-test-jwt-secret-key-32-bytes-minimum!!",
        rate_limit_burst=500,
        rate_limit_per_second=250.0,
    )


@pytest.fixture
async def m3_db(m3_settings: AppSettings) -> AsyncIterator[AsyncSurreal]:
    async with open_surreal(m3_settings) as db:
        await apply_schema(db)
        registry = create_default_registry()
        bundle = registry.build(m3_settings, SimulationContext(db=db))
        await perform_universe_reset(
            db,
            bundle.universe,
            reset_id="reset-m3-econ",
            now=datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC),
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
) -> tuple[dict[str, str], dict[str, Any]]:
    _, acc_token = await create_account(db, settings, account_id=account_id, email=None)
    reg = client.post(
        "/v2/register",
        headers={"Authorization": f"Bearer {acc_token}"},
        json={"symbol": symbol, "faction": faction},
    )
    assert reg.status_code == 201, reg.text
    payload = reg.json()["data"]
    token = payload["token"]
    return {"Authorization": f"Bearer {token}"}, payload


def _install_clock(app: Any, clock: _MutableClock) -> None:
    db = app.state.db
    bundle = app.state.sim_bundle
    app.state.market_service = MarketService(db, bundle.market, clock=clock)
    app.state.shipyard_service = ShipyardService(db, bundle.shipyard, clock=clock)
    app.state.fleet_nav_service = FleetNavService(
        db,
        bundle.navigation,
        bundle.market,
        app.state.departure_publisher,
        clock=clock,
    )
    app.state.fleet_cargo_service = FleetCargoService(db, bundle.market, clock=clock)
    app.state.fleet_shipyard_service = FleetShipyardService(db, bundle.shipyard, clock=clock)


def _find_waypoints_by_trait(
    client: TestClient,
    system_symbol: str,
    trait: WaypointTraitSymbol,
) -> list[dict[str, Any]]:
    resp = client.get(f"/v2/systems/{system_symbol}/waypoints", params={"limit": 20})
    assert resp.status_code == 200, resp.text
    waypoints = resp.json()["data"]
    return [
        wp
        for wp in waypoints
        if any(t["symbol"] == trait.value for t in wp.get("traits", []))
    ]


# ---------------------------------------------------------------------------
# 1. Supply chain + Market/Shipyard fog-of-war & lazy arrival
# ---------------------------------------------------------------------------


async def test_supply_chain_and_market_shipyard_fog_of_war_with_lazy_arrival(
    m3_settings: AppSettings,
    m3_db: AsyncSurreal,
) -> None:
    clock = _MutableClock(datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC))
    app = create_app(m3_settings, db=m3_db)
    with TestClient(app) as client:
        _install_clock(app, clock)

        # Supply chain requires AgentToken
        assert client.get("/v2/market/supply-chain").status_code == 401

        hdr_a, reg_a = await _register_agent(
            client, m3_db, m3_settings, account_id="acc-fow-a", symbol="FOWA"
        )
        hdr_b, _ = await _register_agent(
            client, m3_db, m3_settings, account_id="acc-fow-b", symbol="FOWB"
        )

        sc_resp = client.get("/v2/market/supply-chain", headers=hdr_a)
        assert sc_resp.status_code == 200, sc_resp.text
        sc_body = sc_resp.json()
        assert _collect_null_paths(sc_body) == []
        export_map = sc_body["data"]["exportToImportMap"]
        assert isinstance(export_map, dict) and len(export_map) > 0

        ship_a = reg_a["ships"][0]
        ship_sym = ship_a["symbol"]
        sys_sym = ship_a["nav"]["systemSymbol"]
        start_wp = ship_a["nav"]["waypointSymbol"]

        # Find a shipyard waypoint (and a market waypoint) different from start_wp
        shipyard_wps = _find_waypoints_by_trait(client, sys_sym, WaypointTraitSymbol.SHIPYARD)
        market_wps = _find_waypoints_by_trait(client, sys_sym, WaypointTraitSymbol.MARKETPLACE)
        assert shipyard_wps, "Expected at least one shipyard waypoint in starter system"
        assert market_wps, "Expected at least one marketplace waypoint in starter system"

        target_sy = next((w for w in shipyard_wps if w["symbol"] != start_wp), shipyard_wps[0])
        target_sy_sym = target_sy["symbol"]
        # Pick a remote market (ideally same waypoint if it has both traits, else another market)
        target_mkt = next(
            (w for w in market_wps if w["symbol"] == target_sy_sym),
            next((w for w in market_wps if w["symbol"] != start_wp), market_wps[0]),
        )
        target_mkt_sym = target_mkt["symbol"]

        # Invalid token fails fast with 401 on optional-auth market/shipyard routes
        bad_hdr = {"Authorization": "Bearer not-a-valid-jwt"}
        assert (
            client.get(
                f"/v2/systems/{sys_sym}/waypoints/{target_mkt_sym}/market",
                headers=bad_hdr,
            ).status_code
            == 401
        )
        assert (
            client.get(
                f"/v2/systems/{sys_sym}/waypoints/{target_sy_sym}/shipyard",
                headers=bad_hdr,
            ).status_code
            == 401
        )

        # Anonymous access succeeds and hides fog-of-war details (no null keys!)
        anon_mkt = client.get(f"/v2/systems/{sys_sym}/waypoints/{target_mkt_sym}/market")
        assert anon_mkt.status_code == 200, anon_mkt.text
        assert _collect_null_paths(anon_mkt.json()) == []
        assert "tradeGoods" not in anon_mkt.json()["data"]
        assert "transactions" not in anon_mkt.json()["data"]

        anon_sy = client.get(f"/v2/systems/{sys_sym}/waypoints/{target_sy_sym}/shipyard")
        assert anon_sy.status_code == 200, anon_sy.text
        assert _collect_null_paths(anon_sy.json()) == []
        assert "ships" not in anon_sy.json()["data"]
        assert "transactions" not in anon_sy.json()["data"]
        assert len(anon_sy.json()["data"]["shipTypes"]) > 0

        # Non-marketplace/non-shipyard check: pick a waypoint without SHIPYARD
        all_wps = client.get(f"/v2/systems/{sys_sym}/waypoints", params={"limit": 20}).json()["data"]
        no_sy_wp = next(
            (
                w
                for w in all_wps
                if not any(t["symbol"] == WaypointTraitSymbol.SHIPYARD.value for t in w["traits"])
            ),
            None,
        )
        if no_sy_wp is not None:
            err_sy = client.get(
                f"/v2/systems/{sys_sym}/waypoints/{no_sy_wp['symbol']}/shipyard",
                headers=hdr_a,
            )
            assert err_sy.status_code == 400

        # Navigate ship_a to target_sy_sym (if not already there) and test lazy arrival visibility
        if target_sy_sym != start_wp:
            assert client.post(f"/v2/my/ships/{ship_sym}/orbit", headers=hdr_a).status_code == 200
            nav_resp = client.post(
                f"/v2/my/ships/{ship_sym}/navigate",
                headers=hdr_a,
                json={"waypointSymbol": target_sy_sym},
            )
            assert nav_resp.status_code == 200, nav_resp.text
            arrival_iso = nav_resp.json()["data"]["nav"]["route"]["arrival"]
            arrival_dt = datetime.fromisoformat(arrival_iso.replace("Z", "+00:00"))

            # While IN_TRANSIT before arrival: agent A still sees fog-of-war view
            mid_sy = client.get(
                f"/v2/systems/{sys_sym}/waypoints/{target_sy_sym}/shipyard",
                headers=hdr_a,
            )
            assert mid_sy.status_code == 200
            assert "ships" not in mid_sy.json()["data"]

            # Advance clock past arrival WITHOUT calling /my/ships first -> lazy arrival kicks in!
            delta = int((arrival_dt - clock.current).total_seconds()) + 5
            clock.advance(delta)

            arrived_sy = client.get(
                f"/v2/systems/{sys_sym}/waypoints/{target_sy_sym}/shipyard",
                headers=hdr_a,
            )
            assert arrived_sy.status_code == 200, arrived_sy.text
            assert _collect_null_paths(arrived_sy.json()) == []
            assert isinstance(arrived_sy.json()["data"]["ships"], list)
            assert len(arrived_sy.json()["data"]["ships"]) > 0
            assert "transactions" in arrived_sy.json()["data"]

            # Agent B still has no ship at target_sy_sym -> fog-of-war applies to B
            b_sy = client.get(
                f"/v2/systems/{sys_sym}/waypoints/{target_sy_sym}/shipyard",
                headers=hdr_b,
            )
            assert b_sy.status_code == 200
            assert "ships" not in b_sy.json()["data"]

            # If target_sy_sym also has a marketplace, verify lazy arrival on /market too
            if any(
                t["symbol"] == WaypointTraitSymbol.MARKETPLACE.value for t in target_sy["traits"]
            ):
                arrived_mkt = client.get(
                    f"/v2/systems/{sys_sym}/waypoints/{target_sy_sym}/market",
                    headers=hdr_a,
                )
                assert arrived_mkt.status_code == 200
                assert _collect_null_paths(arrived_mkt.json()) == []
                assert isinstance(arrived_mkt.json()["data"]["tradeGoods"], list)
                assert len(arrived_mkt.json()["data"]["tradeGoods"]) > 0


# ---------------------------------------------------------------------------
# 2. Cargo, Purchase, Sell, Refuel (market & fromCargo=True), Jettison, Transfer
# ---------------------------------------------------------------------------


async def test_cargo_trade_refuel_from_cargo_jettison_and_transfer(
    m3_settings: AppSettings,
    m3_db: AsyncSurreal,
) -> None:
    clock = _MutableClock(datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC))
    app = create_app(m3_settings, db=m3_db)
    with TestClient(app) as client:
        _install_clock(app, clock)

        hdr, reg = await _register_agent(
            client, m3_db, m3_settings, account_id="acc-cargo", symbol="TRADER1"
        )
        ships = reg["ships"]
        assert len(ships) >= 2, "Starter fleet should have at least 2 ships for transfer test"
        ship_1 = next(s for s in ships if s["cargo"]["capacity"] >= 20)
        ship_2 = next(s for s in ships if s["symbol"] != ship_1["symbol"])
        ship_1_sym = ship_1["symbol"]
        ship_2_sym = ship_2["symbol"]
        sys_sym = ship_1["nav"]["systemSymbol"]
        hq_wp = ship_1["nav"]["waypointSymbol"]

        # Dock ship_1 at HQ marketplace
        assert client.post(f"/v2/my/ships/{ship_1_sym}/dock", headers=hdr).status_code == 200

        # GET /cargo
        cargo_resp = client.get(f"/v2/my/ships/{ship_1_sym}/cargo", headers=hdr)
        assert cargo_resp.status_code == 200, cargo_resp.text
        assert _collect_null_paths(cargo_resp.json()) == []
        assert cargo_resp.json()["data"]["units"] == 0

        # Inspect HQ market to find a purchasable & sellable good (EXCHANGE, e.g. FUEL)
        mkt_resp = client.get(f"/v2/systems/{sys_sym}/waypoints/{hq_wp}/market", headers=hdr)
        assert mkt_resp.status_code == 200, mkt_resp.text
        trade_goods = mkt_resp.json()["data"]["tradeGoods"]
        fuel_good = next((g for g in trade_goods if g["symbol"] == TradeSymbol.FUEL.value), None)
        assert fuel_good is not None, "Expected FUEL at HQ marketplace"

        credits_before = reg["agent"]["credits"]

        # POST /purchase -> 201 Created
        buy_resp = client.post(
            f"/v2/my/ships/{ship_1_sym}/purchase",
            headers=hdr,
            json={"symbol": TradeSymbol.FUEL.value, "units": 4},
        )
        assert buy_resp.status_code == 201, buy_resp.text
        buy_body = buy_resp.json()
        assert _collect_null_paths(buy_body) == []
        assert buy_body["data"]["cargo"]["units"] == 4
        assert buy_body["data"]["transaction"]["type"] == "PURCHASE"
        assert buy_body["data"]["transaction"]["units"] == 4
        assert buy_body["data"]["agent"]["credits"] < credits_before

        # POST /sell -> 201 Created (sell 1 unit of FUEL back)
        credits_after_buy = buy_body["data"]["agent"]["credits"]
        sell_resp = client.post(
            f"/v2/my/ships/{ship_1_sym}/sell",
            headers=hdr,
            json={"symbol": TradeSymbol.FUEL.value, "units": 1},
        )
        assert sell_resp.status_code == 201, sell_resp.text
        sell_body = sell_resp.json()
        assert _collect_null_paths(sell_body) == []
        assert sell_body["data"]["cargo"]["units"] == 3
        assert sell_body["data"]["transaction"]["type"] == "SELL"
        assert sell_body["data"]["agent"]["credits"] > credits_after_buy

        # POST /jettison -> 200 OK (jettison 1 unit -> 2 remaining)
        jet_resp = client.post(
            f"/v2/my/ships/{ship_1_sym}/jettison",
            headers=hdr,
            json={"symbol": TradeSymbol.FUEL.value, "units": 1},
        )
        assert jet_resp.status_code == 200, jet_resp.text
        assert _collect_null_paths(jet_resp.json()) == []
        assert jet_resp.json()["data"]["cargo"]["units"] == 2

        # POST /transfer -> 200 OK (give ship_2 cargo capacity if needed, dock both at hq_wp)
        if ship_2["cargo"]["capacity"] == 0:
            await m3_db.query(
                "UPDATE $id SET cargo.capacity = 20;",
                {"id": record_id("ship", ship_2_sym)},
            )
        assert client.post(f"/v2/my/ships/{ship_2_sym}/dock", headers=hdr).status_code == 200
        tx_resp = client.post(
            f"/v2/my/ships/{ship_1_sym}/transfer",
            headers=hdr,
            json={
                "tradeSymbol": TradeSymbol.FUEL.value,
                "units": 1,
                "shipSymbol": ship_2_sym,
            },
        )
        assert tx_resp.status_code == 200, tx_resp.text
        assert _collect_null_paths(tx_resp.json()) == []
        assert tx_resp.json()["data"]["cargo"]["units"] == 1
        ship2_cargo = client.get(f"/v2/my/ships/{ship_2_sym}/cargo", headers=hdr).json()["data"]
        assert ship2_cargo["units"] == 1

        # Lower ship_1 fuel to test marketplace refuel with empty body (no JSON payload)
        await m3_db.query(
            "UPDATE $id SET fuel.current = 100;",
            {"id": record_id("ship", ship_1_sym)},
        )
        refuel_empty = client.post(f"/v2/my/ships/{ship_1_sym}/refuel", headers=hdr)
        assert refuel_empty.status_code == 200, refuel_empty.text
        refuel_empty_body = refuel_empty.json()
        assert _collect_null_paths(refuel_empty_body) == []
        assert "cargo" not in refuel_empty_body["data"]
        assert refuel_empty_body["data"]["fuel"]["current"] == ship_1["fuel"]["capacity"]
        assert refuel_empty_body["data"]["transaction"]["totalPrice"] > 0

        # Navigate ship_1 to a waypoint WITHOUT MARKETPLACE and refuel with fromCargo=True
        all_wps = client.get(f"/v2/systems/{sys_sym}/waypoints", params={"limit": 20}).json()["data"]
        non_mkt_wp = next(
            (
                w
                for w in all_wps
                if w["symbol"] != hq_wp
                and not any(
                    t["symbol"] == WaypointTraitSymbol.MARKETPLACE.value for t in w["traits"]
                )
            ),
            None,
        )
        assert non_mkt_wp is not None, "Expected a non-marketplace waypoint in starter system"
        assert client.post(f"/v2/my/ships/{ship_1_sym}/orbit", headers=hdr).status_code == 200
        nav = client.post(
            f"/v2/my/ships/{ship_1_sym}/navigate",
            headers=hdr,
            json={"waypointSymbol": non_mkt_wp["symbol"]},
        )
        assert nav.status_code == 200, nav.text
        arr_dt = datetime.fromisoformat(nav.json()["data"]["nav"]["route"]["arrival"].replace("Z", "+00:00"))
        clock.advance(int((arr_dt - clock.current).total_seconds()) + 5)
        assert client.post(f"/v2/my/ships/{ship_1_sym}/dock", headers=hdr).status_code == 200

        # Marketplace refuel fails without MARKETPLACE trait
        fail_refuel = client.post(f"/v2/my/ships/{ship_1_sym}/refuel", headers=hdr, json={})
        assert fail_refuel.status_code == 400

        # Ensure fuel is below capacity so fromCargo consumes 1 FUEL unit
        await m3_db.query(
            "UPDATE $id SET fuel.current = 50;",
            {"id": record_id("ship", ship_1_sym)},
        )
        credits_pre_cargo_refuel = client.get("/v2/my/agent", headers=hdr).json()["data"]["credits"]
        cargo_refuel = client.post(
            f"/v2/my/ships/{ship_1_sym}/refuel",
            headers=hdr,
            json={"units": 100, "fromCargo": True},
        )
        assert cargo_refuel.status_code == 200, cargo_refuel.text
        cr_body = cargo_refuel.json()
        assert _collect_null_paths(cr_body) == []
        assert cr_body["data"]["fuel"]["current"] == 150
        assert cr_body["data"]["cargo"]["units"] == 0
        assert cr_body["data"]["transaction"]["pricePerUnit"] == 0
        assert cr_body["data"]["transaction"]["totalPrice"] == 0
        assert cr_body["data"]["agent"]["credits"] == credits_pre_cargo_refuel


# ---------------------------------------------------------------------------
# 3. Shipyard: purchase-ship, repair, modules, mounts, scrap
# ---------------------------------------------------------------------------


async def test_shipyard_purchase_repair_modules_mounts_and_scrap(
    m3_settings: AppSettings,
    m3_db: AsyncSurreal,
) -> None:
    clock = _MutableClock(datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC))
    app = create_app(m3_settings, db=m3_db)
    with TestClient(app) as client:
        _install_clock(app, clock)

        hdr, reg = await _register_agent(
            client, m3_db, m3_settings, account_id="acc-sy", symbol="SHIPYRD"
        )
        ship = next(s for s in reg["ships"] if s["cargo"]["capacity"] >= 20)
        ship_sym = ship["symbol"]
        sys_sym = ship["nav"]["systemSymbol"]
        start_wp = ship["nav"]["waypointSymbol"]

        # Give agent generous credits for purchase + repair + modifications
        await m3_db.query(
            "UPDATE $id SET credits = 2000000;",
            {"id": record_id("agent", "SHIPYRD")},
        )

        # Fly to shipyard waypoint
        sy_wps = _find_waypoints_by_trait(client, sys_sym, WaypointTraitSymbol.SHIPYARD)
        assert sy_wps
        sy_wp = sy_wps[0]["symbol"]
        if sy_wp != start_wp:
            assert client.post(f"/v2/my/ships/{ship_sym}/orbit", headers=hdr).status_code == 200
            nav = client.post(
                f"/v2/my/ships/{ship_sym}/navigate",
                headers=hdr,
                json={"waypointSymbol": sy_wp},
            )
            assert nav.status_code == 200, nav.text
            arr_dt = datetime.fromisoformat(nav.json()["data"]["nav"]["route"]["arrival"].replace("Z", "+00:00"))
            clock.advance(int((arr_dt - clock.current).total_seconds()) + 5)

        assert client.post(f"/v2/my/ships/{ship_sym}/dock", headers=hdr).status_code == 200

        # Inspect shipyard catalog
        sy_resp = client.get(f"/v2/systems/{sys_sym}/waypoints/{sy_wp}/shipyard", headers=hdr)
        assert sy_resp.status_code == 200, sy_resp.text
        sy_ships = sy_resp.json()["data"]["ships"]
        assert sy_ships
        chosen_type = sy_ships[0]["type"]

        # POST /v2/my/ships -> 201 Created (shipSymbol == shipType quirk!)
        buy_ship = client.post(
            "/v2/my/ships",
            headers=hdr,
            json={"shipType": chosen_type, "waypointSymbol": sy_wp},
        )
        assert buy_ship.status_code == 201, buy_ship.text
        buy_ship_body = buy_ship.json()
        assert _collect_null_paths(buy_ship_body) == []
        new_ship_sym = buy_ship_body["data"]["ship"]["symbol"]
        assert buy_ship_body["data"]["transaction"]["shipType"] == chosen_type
        assert buy_ship_body["data"]["transaction"]["shipSymbol"] == chosen_type
        assert buy_ship_body["data"]["agent"]["shipCount"] == len(reg["ships"]) + 1

        # Damage ship slightly and test GET/POST /repair
        await m3_db.query(
            "UPDATE $id SET frame.condition = 0.6, engine.condition = 0.7;",
            {"id": record_id("ship", ship_sym)},
        )
        rep_quote = client.get(f"/v2/my/ships/{ship_sym}/repair", headers=hdr)
        assert rep_quote.status_code == 200, rep_quote.text
        assert _collect_null_paths(rep_quote.json()) == []
        quote_price = rep_quote.json()["data"]["transaction"]["totalPrice"]
        assert quote_price > 0

        rep_exec = client.post(f"/v2/my/ships/{ship_sym}/repair", headers=hdr)
        assert rep_exec.status_code == 200, rep_exec.text
        rep_body = rep_exec.json()
        assert _collect_null_paths(rep_body) == []
        assert rep_body["data"]["transaction"]["totalPrice"] == quote_price
        assert rep_body["data"]["ship"]["frame"]["condition"] == pytest.approx(1.0)
        assert rep_body["data"]["ship"]["engine"]["condition"] == pytest.approx(1.0)

        # GET /modules + POST /modules/remove + POST /modules/install
        mods_resp = client.get(f"/v2/my/ships/{ship_sym}/modules", headers=hdr)
        assert mods_resp.status_code == 200, mods_resp.text
        assert _collect_null_paths(mods_resp.json()) == []
        mods = mods_resp.json()["data"]
        assert len(mods) > 0
        # Pick a non-cargo-hold and non-crew-quarters module so capacity & crew stay valid
        removable_mod = next(
            (
                m
                for m in mods
                if not m["symbol"].startswith("MODULE_CARGO_HOLD_")
                and not m["symbol"].startswith("MODULE_CREW_QUARTERS_")
            ),
            mods[0],
        )
        mod_sym = removable_mod["symbol"]

        rm_mod = client.post(
            f"/v2/my/ships/{ship_sym}/modules/remove",
            headers=hdr,
            json={"symbol": mod_sym},
        )
        assert rm_mod.status_code == 201, rm_mod.text
        assert _collect_null_paths(rm_mod.json()) == []
        assert len(rm_mod.json()["data"]["modules"]) == len(mods) - 1
        assert rm_mod.json()["data"]["transaction"]["tradeSymbol"] == mod_sym

        add_mod = client.post(
            f"/v2/my/ships/{ship_sym}/modules/install",
            headers=hdr,
            json={"symbol": mod_sym},
        )
        assert add_mod.status_code == 201, add_mod.text
        assert _collect_null_paths(add_mod.json()) == []
        assert len(add_mod.json()["data"]["modules"]) == len(mods)

        # GET /mounts + POST /mounts/remove + POST /mounts/install
        mounts_resp = client.get(f"/v2/my/ships/{ship_sym}/mounts", headers=hdr)
        assert mounts_resp.status_code == 200, mounts_resp.text
        assert _collect_null_paths(mounts_resp.json()) == []
        mounts = mounts_resp.json()["data"]
        assert len(mounts) > 0
        mount_sym = mounts[0]["symbol"]

        rm_mnt = client.post(
            f"/v2/my/ships/{ship_sym}/mounts/remove",
            headers=hdr,
            json={"symbol": mount_sym},
        )
        assert rm_mnt.status_code == 201, rm_mnt.text
        assert _collect_null_paths(rm_mnt.json()) == []
        assert len(rm_mnt.json()["data"]["mounts"]) == len(mounts) - 1
        assert rm_mnt.json()["data"]["transaction"]["tradeSymbol"] == mount_sym

        add_mnt = client.post(
            f"/v2/my/ships/{ship_sym}/mounts/install",
            headers=hdr,
            json={"symbol": mount_sym},
        )
        assert add_mnt.status_code == 201, add_mnt.text
        assert _collect_null_paths(add_mnt.json()) == []
        assert len(add_mnt.json()["data"]["mounts"]) == len(mounts)

        # GET /scrap + POST /scrap on the newly purchased ship
        assert client.post(f"/v2/my/ships/{new_ship_sym}/dock", headers=hdr).status_code == 200
        scrap_quote = client.get(f"/v2/my/ships/{new_ship_sym}/scrap", headers=hdr)
        assert scrap_quote.status_code == 200, scrap_quote.text
        assert _collect_null_paths(scrap_quote.json()) == []
        scrap_payout = scrap_quote.json()["data"]["transaction"]["totalPrice"]
        assert scrap_payout > 0

        credits_pre_scrap = client.get("/v2/my/agent", headers=hdr).json()["data"]["credits"]
        scrap_exec = client.post(f"/v2/my/ships/{new_ship_sym}/scrap", headers=hdr)
        assert scrap_exec.status_code == 200, scrap_exec.text
        scrap_body = scrap_exec.json()
        assert _collect_null_paths(scrap_body) == []
        assert scrap_body["data"]["agent"]["credits"] == credits_pre_scrap + scrap_payout
        assert scrap_body["data"]["agent"]["shipCount"] == len(reg["ships"])
        # Scrapped ship is gone
        assert client.get(f"/v2/my/ships/{new_ship_sym}", headers=hdr).status_code == 404


# ---------------------------------------------------------------------------
# 4. Concurrency tests (asyncio.gather on mem://) preventing double-spend
# ---------------------------------------------------------------------------


async def test_concurrent_ship_purchase_prevents_double_spend(
    m3_settings: AppSettings,
    m3_db: AsyncSurreal,
) -> None:
    clock = _MutableClock(datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC))
    app = create_app(m3_settings, db=m3_db)
    _install_clock(app, clock)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
        _, acc_token = await create_account(m3_db, m3_settings, account_id="acc-cc-sy", email=None)
        reg = await ac.post(
            "/v2/register",
            headers={"Authorization": f"Bearer {acc_token}"},
            json={"symbol": "CONCSY", "faction": "COSMIC"},
        )
        assert reg.status_code == 201, reg.text
        reg_data = reg.json()["data"]
        hdr = {"Authorization": f"Bearer {reg_data['token']}"}
        ship = reg_data["ships"][0]
        ship_sym = ship["symbol"]
        sys_sym = ship["nav"]["systemSymbol"]
        start_wp = ship["nav"]["waypointSymbol"]

        wps = (await ac.get(f"/v2/systems/{sys_sym}/waypoints", params={"limit": 20})).json()["data"]
        sy_wp = next(
            w["symbol"]
            for w in wps
            if any(t["symbol"] == WaypointTraitSymbol.SHIPYARD.value for t in w["traits"])
        )
        if sy_wp != start_wp:
            await ac.post(f"/v2/my/ships/{ship_sym}/orbit", headers=hdr)
            nav = await ac.post(
                f"/v2/my/ships/{ship_sym}/navigate",
                headers=hdr,
                json={"waypointSymbol": sy_wp},
            )
            arr_dt = datetime.fromisoformat(
                nav.json()["data"]["nav"]["route"]["arrival"].replace("Z", "+00:00")
            )
            clock.advance(int((arr_dt - clock.current).total_seconds()) + 5)

        sy_info = (
            await ac.get(f"/v2/systems/{sys_sym}/waypoints/{sy_wp}/shipyard", headers=hdr)
        ).json()["data"]
        chosen = sy_info["ships"][0]
        ship_type = chosen["type"]
        price = chosen["purchasePrice"]

        # Set credits to afford strictly ONE ship (price + 100 < 2 * price)
        await m3_db.query(
            "UPDATE $id SET credits = $credits;",
            {"id": record_id("agent", "CONCSY"), "credits": price + 100},
        )

        # Fire 5 concurrent purchase requests via asyncio.gather
        responses = await asyncio.gather(
            *[
                ac.post(
                    "/v2/my/ships",
                    headers=hdr,
                    json={"shipType": ship_type, "waypointSymbol": sy_wp},
                )
                for _ in range(5)
            ]
        )

        succeeded = [r for r in responses if r.status_code == 201]
        failed = [r for r in responses if r.status_code != 201]
        assert len(succeeded) == 1, f"Expected exactly 1 purchase to succeed, got {len(succeeded)}"
        assert len(failed) == 4
        for r in failed:
            assert r.status_code in (400, 409)
            assert r.json()["error"]["code"] in (
                int(ErrorCode.MARKET_INSUFFICIENT_CREDITS),
                int(ErrorCode.CONCURRENCY_CONFLICT),
            )

        agent_after = (await ac.get("/v2/my/agent", headers=hdr)).json()["data"]
        assert agent_after["credits"] >= 0
        assert agent_after["credits"] == 100
        ships_after = (await ac.get("/v2/my/ships", headers=hdr)).json()["data"]
        assert len(ships_after) == len(reg_data["ships"]) + 1
        assert agent_after["shipCount"] == len(ships_after)


async def test_concurrent_cargo_purchase_and_sell_prevents_double_spend(
    m3_settings: AppSettings,
    m3_db: AsyncSurreal,
) -> None:
    clock = _MutableClock(datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC))
    app = create_app(m3_settings, db=m3_db)
    _install_clock(app, clock)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
        _, acc_token = await create_account(m3_db, m3_settings, account_id="acc-cc-mkt", email=None)
        reg = await ac.post(
            "/v2/register",
            headers={"Authorization": f"Bearer {acc_token}"},
            json={"symbol": "CONCMKT", "faction": "COSMIC"},
        )
        assert reg.status_code == 201, reg.text
        reg_data = reg.json()["data"]
        hdr = {"Authorization": f"Bearer {reg_data['token']}"}
        ship = next(s for s in reg_data["ships"] if s["cargo"]["capacity"] >= 20)
        ship_sym = ship["symbol"]
        sys_sym = ship["nav"]["systemSymbol"]
        hq_wp = ship["nav"]["waypointSymbol"]

        assert (await ac.post(f"/v2/my/ships/{ship_sym}/dock", headers=hdr)).status_code == 200
        mkt = (
            await ac.get(f"/v2/systems/{sys_sym}/waypoints/{hq_wp}/market", headers=hdr)
        ).json()["data"]
        fuel_good = next(g for g in mkt["tradeGoods"] if g["symbol"] == TradeSymbol.FUEL.value)
        unit_price = fuel_good["purchasePrice"]

        # Credits enough for strictly 1 purchase of 2 units (not 2 purchases)
        await m3_db.query(
            "UPDATE $id SET credits = $credits;",
            {"id": record_id("agent", "CONCMKT"), "credits": unit_price * 2 + 1},
        )

        buy_resps = await asyncio.gather(
            *[
                ac.post(
                    f"/v2/my/ships/{ship_sym}/purchase",
                    headers=hdr,
                    json={"symbol": TradeSymbol.FUEL.value, "units": 2},
                )
                for _ in range(5)
            ]
        )
        buy_ok = [r for r in buy_resps if r.status_code == 201]
        assert len(buy_ok) == 1, f"Expected 1 concurrent buy to succeed, got {len(buy_ok)}"

        agent_mid = (await ac.get("/v2/my/agent", headers=hdr)).json()["data"]
        assert agent_mid["credits"] >= 0
        cargo_mid = (await ac.get(f"/v2/my/ships/{ship_sym}/cargo", headers=hdr)).json()["data"]
        assert cargo_mid["units"] == 2

        # Concurrent sell of 2 units when ship only has 2 units -> strictly 1 succeeds!
        sell_resps = await asyncio.gather(
            *[
                ac.post(
                    f"/v2/my/ships/{ship_sym}/sell",
                    headers=hdr,
                    json={"symbol": TradeSymbol.FUEL.value, "units": 2},
                )
                for _ in range(5)
            ]
        )
        sell_ok = [r for r in sell_resps if r.status_code == 201]
        assert len(sell_ok) == 1, f"Expected 1 concurrent sell to succeed, got {len(sell_ok)}"

        cargo_end = (await ac.get(f"/v2/my/ships/{ship_sym}/cargo", headers=hdr)).json()["data"]
        assert cargo_end["units"] == 0
