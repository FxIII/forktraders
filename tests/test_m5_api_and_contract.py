"""M5 API integration tests, 64-op OpenAPI v2.3.0 compliance suite, and SimulationBundle swap tests."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from typing import Any

from fastapi.routing import APIRoute
import httpx
import pytest
from surrealdb import AsyncSurreal

from forktraders.config import AppSettings
from forktraders.db.bootstrap import bootstrap_universe
from forktraders.db.client import record_id
from forktraders.db.repositories import (
    AccountRepository,
    AgentRepository,
    ContractRepository,
    ShipRepository,
    UniverseRepository,
)
from forktraders.db.repositories.market_repo import MarketRepository, add_cargo_item
from forktraders.domain.simulation import (
    ContractDraft,
    ContractSimulator,
    MarketSimulator,
    MarketTradeKind,
    TradeQuote,
)
from forktraders.main import create_app
from forktraders.schemas.agent import (
    Agent,
    Contract,
    ContractDeliverGood,
    ContractPayment,
    ContractTerms,
)
from forktraders.schemas.common import TradeGood
from forktraders.schemas.enums import (
    ActivityLevel,
    ContractType,
    FactionSymbol,
    ShipCrewRotation,
    ShipNavFlightMode,
    ShipNavStatus,
    ShipRole,
    ShipType,
    SupplyLevel,
    TradeSymbol,
    WaypointTraitSymbol,
    WaypointType,
)
from forktraders.schemas.fleet import (
    Cooldown,
    Ship,
    ShipCargo,
    ShipCrew,
    ShipFuel,
    ShipFuelConsumed,
    ShipNav,
    ShipNavRoute,
    ShipNavRouteWaypoint,
    ShipRegistration,
)
from forktraders.schemas.transactions import MarketTransaction
from forktraders.schemas.world import (
    Construction,
    ConstructionMaterial,
    Faction,
    Market,
    MarketTradeGood,
    System,
    Waypoint,
)
from forktraders.services.auth_service import AuthService
from forktraders.sim.default.catalog import SHIP_TEMPLATES
from forktraders.sim.default.config import DefaultSimSettings
from forktraders.sim.default.contracts import DefaultContractSimulator
from forktraders.sim.default.market import DefaultMarketSimulator
from forktraders.sim.default.profile import register_default_profile
from forktraders.sim.default.universe import DefaultUniverseGenerator
from forktraders.sim.registry import SimulationBundle, SimulationContext, SimulationRegistry

OPENAPI_SPEC_PATH = Path("/tmp/spacetraders_openapi.json")


# ---------------------------------------------------------------------------
# Helpers & Custom Simulators for Swap / Registry Override Tests
# ---------------------------------------------------------------------------


def _make_trade_good(symbol: TradeSymbol) -> TradeGood:
    return TradeGood(
        symbol=symbol,
        name=symbol.value.replace("_", " ").title(),
        description=f"Test good {symbol.value}.",
    )


def _make_ship(
    *,
    ship_symbol: str,
    faction_symbol: str,
    waypoint: Waypoint,
    now: datetime,
    status: ShipNavStatus = ShipNavStatus.DOCKED,
    cargo_capacity: int = 200,
) -> Ship:
    tmpl = SHIP_TEMPLATES[ShipType.SHIP_LIGHT_HAULER]
    wp_ref = ShipNavRouteWaypoint(
        symbol=waypoint.symbol,
        type=waypoint.type,
        systemSymbol=waypoint.systemSymbol,
        x=waypoint.x,
        y=waypoint.y,
    )
    return Ship(
        symbol=ship_symbol,
        registration=ShipRegistration(
            name=ship_symbol,
            factionSymbol=faction_symbol,
            role=ShipRole.HAULER,
        ),
        nav=ShipNav(
            systemSymbol=waypoint.systemSymbol,
            waypointSymbol=waypoint.symbol,
            route=ShipNavRoute(
                origin=wp_ref,
                destination=wp_ref,
                departureTime=now,
                arrival=now,
            ),
            status=status,
            flightMode=ShipNavFlightMode.CRUISE,
        ),
        crew=ShipCrew(
            current=tmpl.crew.required,
            required=tmpl.crew.required,
            capacity=tmpl.crew.capacity,
            rotation=ShipCrewRotation.STRICT,
            morale=100,
            wages=0,
        ),
        frame=tmpl.frame.model_copy(deep=True),
        reactor=tmpl.reactor.model_copy(deep=True),
        engine=tmpl.engine.model_copy(deep=True),
        modules=[m.model_copy(deep=True) for m in tmpl.modules],
        mounts=[m.model_copy(deep=True) for m in tmpl.mounts],
        cargo=ShipCargo(capacity=cargo_capacity, units=0, inventory=[]),
        fuel=ShipFuel(
            current=tmpl.frame.fuelCapacity,
            capacity=tmpl.frame.fuelCapacity,
            consumed=ShipFuelConsumed(amount=0, timestamp=now),
        ),
        cooldown=Cooldown(
            shipSymbol=ship_symbol,
            totalSeconds=0,
            remainingSeconds=0,
            expiration=None,
        ),
    )


def _assert_no_null_values(payload: Any, path: str = "$") -> None:
    """Recursively verify that no dict field in a serialized JSON payload has value None."""
    if isinstance(payload, dict):
        for k, v in payload.items():
            assert v is not None, f"Unexpected null value at {path}.{k}"
            _assert_no_null_values(v, f"{path}.{k}")
    elif isinstance(payload, list):
        for idx, item in enumerate(payload):
            _assert_no_null_values(item, f"{path}[{idx}]")


async def _bootstrap_http_env(
    db: AsyncSurreal,
    *,
    settings: AppSettings,
    agent_symbol: str = "M5HTTP",
    starting_credits: int = 200_000,
    ship_status: ShipNavStatus = ShipNavStatus.DOCKED,
    sim_bundle: SimulationBundle | None = None,
) -> dict[str, Any]:
    """Bootstrap a 3-system universe, create an agent with 1 ship & AgentToken, and return ASGI client info."""
    now = datetime.now(UTC)
    universe = await DefaultUniverseGenerator(DefaultSimSettings(system_count=3)).generate(
        "reset-m5-http",
        now,
    )
    await bootstrap_universe(
        db,
        universe,
        reset_id="reset-m5-http",
        reset_date="2026-06-01",
        next_reset="2026-06-15T00:00:00Z",
        reset_frequency="biweekly",
        now=now,
    )

    universe_repo = UniverseRepository(db)
    faction = await universe_repo.get_faction(FactionSymbol.COSMIC.value)
    assert faction is not None and faction.headquarters is not None
    hq = await universe_repo.get_waypoint_raw(faction.headquarters)
    assert hq is not None

    system_waypoints = await universe_repo.list_system_waypoints_raw(hq.systemSymbol)
    jump_gate_wp = next(wp for wp in system_waypoints if wp.type == WaypointType.JUMP_GATE)

    account_repo = AccountRepository(db)
    account = await account_repo.create_account(
        account_id=f"acc-{agent_symbol.lower()}",
        email=f"{agent_symbol.lower()}@example.com",
        token_jti=f"jti-{agent_symbol.lower()}",
        now=now,
    )

    ship_symbol = f"{agent_symbol}-1"
    ship = _make_ship(
        ship_symbol=ship_symbol,
        faction_symbol=faction.symbol.value,
        waypoint=hq,
        now=now,
        status=ship_status,
    )
    agent = Agent(
        accountId=str(account["id"]),
        symbol=agent_symbol,
        headquarters=hq.symbol,
        credits=starting_credits,
        startingFaction=faction.symbol.value,
        shipCount=1,
    )

    agent_repo = AgentRepository(db)
    await agent_repo.create_registered_agent(
        account_id=str(account["id"]),
        agent=agent,
        reset_id="reset-m5-http",
        ships=[ship],
        contract=None,
        initial_faction_reputation=0,
        visited_systems=[hq.systemSymbol],
        now=now,
    )

    auth_service = AuthService(settings, db)
    agent_token = auth_service.issue_agent_token(
        agent_symbol=agent_symbol,
        account_id=str(account["id"]),
        reset_id="reset-m5-http",
        reset_date="2026-06-01",
        token_version=1,
    )

    asgi_app = create_app(
        settings=settings,
        sim_bundle=sim_bundle,
        db=db,
        auto_bootstrap=False,
    )
    return {
        "app": asgi_app,
        "token": agent_token,
        "headers": {"Authorization": f"Bearer {agent_token}"},
        "hq": hq,
        "jump_gate_wp": jump_gate_wp,
        "ship_symbol": ship_symbol,
        "faction": faction,
        "now": now,
    }


class CustomContractSimulator:
    """Custom ContractSimulator with fixed payments and reputation delta for swap tests."""

    FIXED_ON_ACCEPTED = 7_777
    FIXED_ON_FULFILLED = 12_345
    FIXED_REP_DELTA = 42

    async def negotiate_contract(
        self,
        agent: Agent,
        faction: Faction,
        faction_reputation: int,
        ship: Ship,
        system_waypoints: Sequence[Waypoint],
        now: datetime,
    ) -> ContractDraft:
        return ContractDraft(
            type=ContractType.PROCUREMENT,
            terms=ContractTerms(
                deadline=now + timedelta(days=3),
                payment=ContractPayment(
                    onAccepted=self.FIXED_ON_ACCEPTED,
                    onFulfilled=self.FIXED_ON_FULFILLED,
                ),
                deliver=[
                    ContractDeliverGood(
                        tradeSymbol=TradeSymbol.IRON_ORE.value,
                        destinationSymbol=ship.nav.waypointSymbol,
                        unitsRequired=5,
                        unitsFulfilled=0,
                    )
                ],
            ),
            deadline_to_accept=now + timedelta(days=1),
        )

    async def evaluate_fulfillment_reputation(
        self,
        agent: Agent,
        contract: Contract,
        current_reputation: int,
        now: datetime,
    ) -> int:
        return current_reputation + self.FIXED_REP_DELTA


class CustomMarketSimulator:
    """Custom MarketSimulator charging a fixed unit price for granular override tests."""

    FIXED_UNIT_PRICE = 111

    async def quote_trade(
        self,
        waypoint: Waypoint,
        good: MarketTradeGood,
        trade_type: MarketTradeKind,
        units: int,
        now: datetime,
    ) -> TradeQuote:
        total = self.FIXED_UNIT_PRICE * units
        updated_good = good.model_copy(
            update={
                "purchasePrice": self.FIXED_UNIT_PRICE,
                "sellPrice": self.FIXED_UNIT_PRICE,
            }
        )
        return TradeQuote(
            price_per_unit=self.FIXED_UNIT_PRICE,
            total_price=total,
            updated_good=updated_good,
        )

    async def evolve_market(
        self,
        waypoint: Waypoint,
        current_goods: Sequence[MarketTradeGood],
        recent_transactions: Sequence[MarketTransaction],
        construction: Construction | None,
        last_updated_at: datetime,
        now: datetime,
    ) -> list[MarketTradeGood]:
        return list(current_goods)


def make_custom_contract_sim(_ctx: SimulationContext) -> ContractSimulator:
    return CustomContractSimulator()


def make_custom_market_sim(_ctx: SimulationContext) -> MarketSimulator:
    return CustomMarketSimulator()


def _iter_api_routes(routes: Sequence[Any]) -> list[APIRoute]:
    result: list[APIRoute] = []
    for route in routes:
        if isinstance(route, APIRoute):
            result.append(route)
        elif hasattr(route, "original_router"):
            result.extend(_iter_api_routes(route.original_router.routes))
    return result


# ---------------------------------------------------------------------------
# 1. M5 HTTP Endpoints: Contracts Lifecycle + Construction Supply -> Jump
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_m5_contracts_http_lifecycle(surreal_db: AsyncSurreal) -> None:
    """Exercise negotiate -> list -> get -> accept -> deliver -> fulfill via HTTP."""
    settings = AppSettings(
        surreal_url="mem://",
        rate_limit_burst=200,
        rate_limit_per_second=100.0,
    )
    env = await _bootstrap_http_env(surreal_db, settings=settings, agent_symbol="HTTPCTR")
    app = env["app"]
    headers = env["headers"]
    ship_symbol = env["ship_symbol"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Negotiate contract -> 201 {data: {contract}}
        neg_resp = await client.post(
            f"/v2/my/ships/{ship_symbol}/negotiate/contract",
            headers=headers,
        )
        assert neg_resp.status_code == 201, neg_resp.text
        neg_body = neg_resp.json()
        _assert_no_null_values(neg_body)
        contract_data = neg_body["data"]["contract"]
        contract_id = contract_data["id"]
        assert contract_data["accepted"] is False
        assert contract_data["fulfilled"] is False

        # Negotiating a second contract while one is offered fails with 400/409
        dup_resp = await client.post(
            f"/v2/my/ships/{ship_symbol}/negotiate/contract",
            headers=headers,
        )
        assert dup_resp.status_code in (400, 409)

        # 2. List contracts -> 200 {data: [...], meta: {...}}
        list_resp = await client.get("/v2/my/contracts?page=1&limit=10", headers=headers)
        assert list_resp.status_code == 200
        list_body = list_resp.json()
        _assert_no_null_values(list_body)
        assert list_body["meta"]["total"] == 1
        assert list_body["data"][0]["id"] == contract_id

        # 3. Get contract -> 200 {data: Contract}
        get_resp = await client.get(f"/v2/my/contracts/{contract_id}", headers=headers)
        assert get_resp.status_code == 200
        get_body = get_resp.json()
        _assert_no_null_values(get_body)
        assert get_body["data"]["id"] == contract_id

        # Unknown contract -> 404
        missing_resp = await client.get("/v2/my/contracts/nonexistent-id", headers=headers)
        assert missing_resp.status_code == 404

        # 4. Accept contract -> 200 {data: {contract, agent}}
        accept_resp = await client.post(
            f"/v2/my/contracts/{contract_id}/accept",
            headers=headers,
        )
        assert accept_resp.status_code == 200, accept_resp.text
        accept_body = accept_resp.json()
        _assert_no_null_values(accept_body)
        assert accept_body["data"]["contract"]["accepted"] is True
        on_accepted = contract_data["terms"]["payment"]["onAccepted"]
        assert accept_body["data"]["agent"]["credits"] == 200_000 + on_accepted

        # 5. Move ship to delivery destination & load required cargo in DB, then deliver via HTTP
        deliver_term = contract_data["terms"]["deliver"][0]
        trade_sym = TradeSymbol(deliver_term["tradeSymbol"])
        dest_symbol = deliver_term["destinationSymbol"]
        units_required = deliver_term["unitsRequired"]

        universe_repo = UniverseRepository(surreal_db)
        dest_wp = await universe_repo.get_waypoint_raw(dest_symbol)
        assert dest_wp is not None
        dest_ref = ShipNavRouteWaypoint(
            symbol=dest_wp.symbol,
            type=dest_wp.type,
            systemSymbol=dest_wp.systemSymbol,
            x=dest_wp.x,
            y=dest_wp.y,
        )
        loaded_cargo = add_cargo_item(
            ShipCargo(capacity=max(200, units_required + 10), units=0, inventory=[]),
            _make_trade_good(trade_sym),
            units_required + 3,
        )
        now = datetime.now(UTC)
        docked_nav = ShipNav(
            systemSymbol=dest_wp.systemSymbol,
            waypointSymbol=dest_wp.symbol,
            route=ShipNavRoute(
                origin=dest_ref,
                destination=dest_ref,
                departureTime=now,
                arrival=now,
            ),
            status=ShipNavStatus.DOCKED,
            flightMode=ShipNavFlightMode.CRUISE,
        )
        await surreal_db.query(
            "UPDATE $id SET nav = $nav, cargo = $cargo;",
            {
                "id": record_id("ship", ship_symbol),
                "nav": docked_nav.model_dump(mode="json"),
                "cargo": loaded_cargo.model_dump(mode="json"),
            },
        )

        deliver_resp = await client.post(
            f"/v2/my/contracts/{contract_id}/deliver",
            headers=headers,
            json={
                "shipSymbol": ship_symbol,
                "tradeSymbol": trade_sym.value,
                "units": units_required,
            },
        )
        assert deliver_resp.status_code == 200, deliver_resp.text
        deliver_body = deliver_resp.json()
        _assert_no_null_values(deliver_body)
        assert deliver_body["data"]["contract"]["terms"]["deliver"][0]["unitsFulfilled"] == units_required
        assert deliver_body["data"]["cargo"]["units"] == 3

        # 6. Fulfill contract -> 200 {data: {contract, agent}}
        fulfill_resp = await client.post(
            f"/v2/my/contracts/{contract_id}/fulfill",
            headers=headers,
        )
        assert fulfill_resp.status_code == 200, fulfill_resp.text
        fulfill_body = fulfill_resp.json()
        _assert_no_null_values(fulfill_body)
        assert fulfill_body["data"]["contract"]["fulfilled"] is True
        on_fulfilled = contract_data["terms"]["payment"]["onFulfilled"]
        assert fulfill_body["data"]["agent"]["credits"] == 200_000 + on_accepted + on_fulfilled

        # Faction reputation reflects fulfillment
        factions_resp = await client.get("/v2/my/factions", headers=headers)
        assert factions_resp.status_code == 200
        cosmic_rep = next(
            f["reputation"]
            for f in factions_resp.json()["data"]
            if f["symbol"] == FactionSymbol.COSMIC.value
        )
        assert cosmic_rep > 0


@pytest.mark.asyncio
async def test_m5_construction_supply_unlocks_jump_gate_and_jump(surreal_db: AsyncSurreal) -> None:
    """POST /construction/supply returns 201, completes JUMP_GATE, and unlocks POST /jump."""
    settings = AppSettings(
        surreal_url="mem://",
        rate_limit_burst=200,
        rate_limit_per_second=100.0,
    )
    env = await _bootstrap_http_env(
        surreal_db,
        settings=settings,
        agent_symbol="GATEBLD",
        ship_status=ShipNavStatus.IN_ORBIT,
    )
    app = env["app"]
    headers = env["headers"]
    ship_symbol = env["ship_symbol"]
    jump_gate_wp: Waypoint = env["jump_gate_wp"]
    now: datetime = env["now"]

    universe_repo = UniverseRepository(surreal_db)
    gate_info = await universe_repo.get_jump_gate(jump_gate_wp.symbol)
    assert gate_info is not None and len(gate_info.connections) >= 1
    dest_gate_symbol = gate_info.connections[0]

    # Mark local jump gate as under construction with small material requirements,
    # and ensure destination gate is NOT under construction.
    traits_with_uc = [t.model_dump(mode="json") for t in jump_gate_wp.traits]
    if not any(t["symbol"] == WaypointTraitSymbol.UNDER_CONSTRUCTION.value for t in traits_with_uc):
        traits_with_uc.append(
            {
                "symbol": WaypointTraitSymbol.UNDER_CONSTRUCTION.value,
                "name": "Under Construction",
                "description": "This waypoint is currently under construction.",
            }
        )
    materials = [
        ConstructionMaterial(tradeSymbol=TradeSymbol.FAB_MATS, required=6, fulfilled=0),
        ConstructionMaterial(tradeSymbol=TradeSymbol.QUANTUM_STABILIZERS, required=4, fulfilled=0),
    ]
    await surreal_db.query(
        """
        UPDATE $wp_id SET is_under_construction = true, traits = $traits, version = 1;
        UPDATE $dest_wp_id SET is_under_construction = false;
        UPSERT $cons_id CONTENT {
            waypoint: $wp_id,
            symbol: $symbol,
            materials: $materials,
            is_complete: false,
            version: 1
        };
        """,
        {
            "wp_id": record_id("waypoint", jump_gate_wp.symbol),
            "dest_wp_id": record_id("waypoint", dest_gate_symbol),
            "cons_id": record_id("construction", jump_gate_wp.symbol),
            "symbol": jump_gate_wp.symbol,
            "traits": traits_with_uc,
            "materials": [m.model_dump(mode="json") for m in materials],
        },
    )

    # Ensure jump gate market sells ANTIMATTER so jump succeeds once unlocked
    antimatter_good = MarketTradeGood(
        symbol=TradeSymbol.ANTIMATTER,
        type="EXCHANGE",
        tradeVolume=10,
        supply=SupplyLevel.HIGH,
        activity=ActivityLevel.STRONG,
        purchasePrice=5_000,
        sellPrice=4_000,
    )
    antimatter_meta = _make_trade_good(TradeSymbol.ANTIMATTER)
    await surreal_db.query(
        """
        UPSERT $mkt_id CONTENT {
            waypoint: $wp_id,
            symbol: $symbol,
            system_symbol: $sys_sym,
            exports: [],
            imports: [],
            exchange: [$am_meta],
            trade_goods: [$am_good],
            last_updated_at: $now,
            version: 1
        };
        """,
        {
            "mkt_id": record_id("market", jump_gate_wp.symbol),
            "wp_id": record_id("waypoint", jump_gate_wp.symbol),
            "symbol": jump_gate_wp.symbol,
            "sys_sym": jump_gate_wp.systemSymbol,
            "am_meta": antimatter_meta.model_dump(mode="json"),
            "am_good": antimatter_good.model_dump(mode="json"),
            "now": now.isoformat(),
        },
    )

    # Station ship IN_ORBIT at the jump gate with required construction materials
    gate_ref = ShipNavRouteWaypoint(
        symbol=jump_gate_wp.symbol,
        type=jump_gate_wp.type,
        systemSymbol=jump_gate_wp.systemSymbol,
        x=jump_gate_wp.x,
        y=jump_gate_wp.y,
    )
    cargo = ShipCargo(capacity=100, units=0, inventory=[])
    cargo = add_cargo_item(cargo, _make_trade_good(TradeSymbol.FAB_MATS), 6)
    cargo = add_cargo_item(cargo, _make_trade_good(TradeSymbol.QUANTUM_STABILIZERS), 4)
    orbit_nav = ShipNav(
        systemSymbol=jump_gate_wp.systemSymbol,
        waypointSymbol=jump_gate_wp.symbol,
        route=ShipNavRoute(
            origin=gate_ref,
            destination=gate_ref,
            departureTime=now,
            arrival=now,
        ),
        status=ShipNavStatus.IN_ORBIT,
        flightMode=ShipNavFlightMode.CRUISE,
    )
    await surreal_db.query(
        "UPDATE $id SET nav = $nav, cargo = $cargo;",
        {
            "id": record_id("ship", ship_symbol),
            "nav": orbit_nav.model_dump(mode="json"),
            "cargo": cargo.model_dump(mode="json"),
        },
    )

    supply_url = (
        f"/v2/systems/{jump_gate_wp.systemSymbol}/waypoints/{jump_gate_wp.symbol}/construction/supply"
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # While under construction, jumping must fail
        blocked_jump = await client.post(
            f"/v2/my/ships/{ship_symbol}/jump",
            headers=headers,
            json={"waypointSymbol": dest_gate_symbol},
        )
        assert blocked_jump.status_code in (400, 409)

        # Supply first material -> 201 {data: {construction, cargo}}
        s1 = await client.post(
            supply_url,
            headers=headers,
            json={
                "shipSymbol": ship_symbol,
                "tradeSymbol": TradeSymbol.FAB_MATS.value,
                "units": 6,
            },
        )
        assert s1.status_code == 201, s1.text
        s1_body = s1.json()
        _assert_no_null_values(s1_body)
        assert s1_body["data"]["construction"]["isComplete"] is False
        assert s1_body["data"]["cargo"]["units"] == 4

        # Supply second material -> 201, completes construction
        s2 = await client.post(
            supply_url,
            headers=headers,
            json={
                "shipSymbol": ship_symbol,
                "tradeSymbol": TradeSymbol.QUANTUM_STABILIZERS.value,
                "units": 4,
            },
        )
        assert s2.status_code == 201, s2.text
        s2_body = s2.json()
        _assert_no_null_values(s2_body)
        assert s2_body["data"]["construction"]["isComplete"] is True
        assert s2_body["data"]["cargo"]["units"] == 0

        # Waypoint now reports isUnderConstruction=False and lacks UNDER_CONSTRUCTION trait
        wp_resp = await client.get(
            f"/v2/systems/{jump_gate_wp.systemSymbol}/waypoints/{jump_gate_wp.symbol}",
            headers=headers,
        )
        assert wp_resp.status_code == 200
        wp_data = wp_resp.json()["data"]
        assert wp_data["isUnderConstruction"] is False
        assert WaypointTraitSymbol.UNDER_CONSTRUCTION.value not in {
            t["symbol"] for t in wp_data["traits"]
        }

        # Jump from the newly unlocked JUMP_GATE now succeeds!
        jump_resp = await client.post(
            f"/v2/my/ships/{ship_symbol}/jump",
            headers=headers,
            json={"waypointSymbol": dest_gate_symbol},
        )
        assert jump_resp.status_code == 200, jump_resp.text
        jump_body = jump_resp.json()
        _assert_no_null_values(jump_body)
        assert jump_body["data"]["nav"]["waypointSymbol"] == dest_gate_symbol


# ---------------------------------------------------------------------------
# 2. Automated OpenAPI v2.3.0 Contract Compliance Suite (60 paths / 64 ops)
# ---------------------------------------------------------------------------


def test_openapi_v230_60_paths_64_operations_and_exclude_none() -> None:
    """Confirm 100% of OpenAPI v2.3.0's 60 paths / 64 ops exist, match operationId & 2xx, and use exclude_none."""
    assert OPENAPI_SPEC_PATH.exists(), f"Missing spec file at {OPENAPI_SPEC_PATH}"
    spec = json.loads(OPENAPI_SPEC_PATH.read_text())

    spec_paths = spec["paths"]
    assert len(spec_paths) == 60

    spec_ops: dict[tuple[str, str], dict[str, Any]] = {}
    for path, methods in spec_paths.items():
        for method, operation in methods.items():
            if method.lower() in ("get", "post", "patch", "put", "delete"):
                spec_ops[(method.lower(), path)] = operation
    assert len(spec_ops) == 64

    asgi_app = create_app(auto_bootstrap=False)
    generated_openapi = asgi_app.fastapi_app.openapi()

    app_ops: dict[tuple[str, str], dict[str, Any]] = {}
    for path, methods in generated_openapi["paths"].items():
        rel_path = path[3:] if path.startswith("/v2") else path
        rel_path = rel_path or "/"
        for method, operation in methods.items():
            if method.lower() in ("get", "post", "patch", "put", "delete"):
                app_ops[(method.lower(), rel_path)] = operation

    # 63 HTTP ops in FastAPI + 1 Socket.IO op (/v2/my/socket.io) mounted on socketio.ASGIApp
    assert len(app_ops) == 63
    missing_from_fastapi = set(spec_ops) - set(app_ops)
    assert missing_from_fastapi == {("get", "/my/socket.io")}
    assert set(app_ops) - set(spec_ops) == set()
    assert asgi_app.socketio_app.engineio_path.rstrip("/") == "/v2/my/socket.io"

    # Verify operationId and 2xx status codes match spec for all 63 FastAPI operations
    for key, spec_op in spec_ops.items():
        if key == ("get", "/my/socket.io"):
            continue
        app_op = app_ops[key]
        assert app_op.get("operationId") == spec_op.get("operationId"), (
            f"operationId mismatch on {key}: expected {spec_op.get('operationId')}, "
            f"got {app_op.get('operationId')}"
        )
        spec_2xx = {code for code in spec_op.get("responses", {}) if code.startswith("2")}
        app_2xx = {code for code in app_op.get("responses", {}) if code.startswith("2")}
        assert app_2xx & spec_2xx, (
            f"2xx status mismatch on {key}: spec={sorted(spec_2xx)}, app={sorted(app_2xx)}"
        )

    # Verify response_model_exclude_none=True on every schema-modeled route
    # (except GET /my/account which explicitly preserves `email: null` per OpenAPI nullable: true)
    api_routes = [r for r in _iter_api_routes(asgi_app.fastapi_app.routes) if r.include_in_schema]
    assert len(api_routes) == 63
    for route in api_routes:
        if route.operation_id in ("get-status", "get-error-codes"):
            # Top-level raw dict routes without Pydantic envelope
            continue
        if route.operation_id == "get-my-account":
            assert route.response_model_exclude_none is False
            continue
        assert route.response_model_exclude_none is True, (
            f"Route {sorted(route.methods)} {route.path} ({route.operation_id}) "
            "must set response_model_exclude_none=True"
        )


@pytest.mark.asyncio
async def test_openapi_auth_enforcement_and_socketio_mount(surreal_db: AsyncSurreal) -> None:
    """Verify 401 enforcement on protected endpoints, fail-fast on invalid tokens, and /v2/my/socket.io mount."""
    settings = AppSettings(
        surreal_url="mem://",
        rate_limit_burst=200,
        rate_limit_per_second=100.0,
    )
    env = await _bootstrap_http_env(surreal_db, settings=settings, agent_symbol="AUTHCHK")
    app = env["app"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Protected AgentToken endpoints must return 401 when unauthenticated
        protected_calls = [
            ("GET", "/v2/my/contracts", None),
            ("GET", "/v2/my/contracts/ctr-1", None),
            ("POST", "/v2/my/contracts/ctr-1/accept", None),
            (
                "POST",
                "/v2/my/contracts/ctr-1/deliver",
                {"shipSymbol": "S-1", "tradeSymbol": "IRON_ORE", "units": 1},
            ),
            ("POST", "/v2/my/contracts/ctr-1/fulfill", None),
            ("POST", "/v2/my/ships/S-1/negotiate/contract", None),
            (
                "POST",
                "/v2/systems/X1-A/waypoints/X1-A-1/construction/supply",
                {"shipSymbol": "S-1", "tradeSymbol": "FAB_MATS", "units": 1},
            ),
            ("GET", "/v2/my/factions", None),
            ("GET", "/v2/market/supply-chain", None),
            ("GET", "/v2/my/account", None),
            ("POST", "/v2/register", {"symbol": "NEWAGENT", "faction": "COSMIC"}),
        ]
        for method, url, payload in protected_calls:
            resp = await client.request(method, url, json=payload)
            assert resp.status_code == 401, f"Expected 401 for {method} {url}, got {resp.status_code}"

        # Optional-auth public endpoint succeeds anonymously, fails-fast 401 on corrupt token
        pub_ok = await client.get("/v2/systems")
        assert pub_ok.status_code == 200

        pub_bad = await client.get(
            "/v2/systems",
            headers={"Authorization": "Bearer not-a-valid-jwt"},
        )
        assert pub_bad.status_code == 401

        # Socket.IO endpoint at /v2/my/socket.io is mounted and handled by Engine.IO/Socket.IO (not 404)
        sio_resp = await client.get("/v2/my/socket.io/?EIO=4&transport=polling")
        assert sio_resp.status_code == 200
        assert '"sid"' in sio_resp.text


# ---------------------------------------------------------------------------
# 3. SimulationBundle Full Swap & Granular SimulationRegistry Override Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_simulation_bundle_full_swap_zero_core_changes(surreal_db: AsyncSurreal) -> None:
    """Swapping SimulationBundle via create_app(..., sim_bundle=...) alters contract behavior with zero core edits."""
    settings = AppSettings(
        surreal_url="mem://",
        rate_limit_burst=200,
        rate_limit_per_second=100.0,
    )
    registry = SimulationRegistry()
    register_default_profile(registry)
    default_bundle = registry.build(settings, SimulationContext(db=surreal_db))
    swapped_bundle = replace(default_bundle, contracts=CustomContractSimulator())

    env = await _bootstrap_http_env(
        surreal_db,
        settings=settings,
        agent_symbol="SWAPALL",
        starting_credits=10_000,
        sim_bundle=swapped_bundle,
    )
    app = env["app"]
    headers = env["headers"]
    ship_symbol = env["ship_symbol"]

    assert isinstance(app.state.sim_bundle.contracts, CustomContractSimulator)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Negotiate -> custom payments (7777 / 12345) and IRON_ORE x5 at HQ
        neg = await client.post(f"/v2/my/ships/{ship_symbol}/negotiate/contract", headers=headers)
        assert neg.status_code == 201, neg.text
        contract = neg.json()["data"]["contract"]
        assert contract["terms"]["payment"]["onAccepted"] == CustomContractSimulator.FIXED_ON_ACCEPTED
        assert contract["terms"]["payment"]["onFulfilled"] == CustomContractSimulator.FIXED_ON_FULFILLED

        # Accept -> credits = 10_000 + 7_777
        acc = await client.post(f"/v2/my/contracts/{contract['id']}/accept", headers=headers)
        assert acc.status_code == 200
        assert acc.json()["data"]["agent"]["credits"] == 10_000 + CustomContractSimulator.FIXED_ON_ACCEPTED

        # Load IRON_ORE x5 onto ship at HQ and deliver
        loaded_cargo = add_cargo_item(
            ShipCargo(capacity=100, units=0, inventory=[]),
            _make_trade_good(TradeSymbol.IRON_ORE),
            5,
        )
        await surreal_db.query(
            "UPDATE $id SET cargo = $cargo;",
            {
                "id": record_id("ship", ship_symbol),
                "cargo": loaded_cargo.model_dump(mode="json"),
            },
        )
        dlv = await client.post(
            f"/v2/my/contracts/{contract['id']}/deliver",
            headers=headers,
            json={"shipSymbol": ship_symbol, "tradeSymbol": "IRON_ORE", "units": 5},
        )
        assert dlv.status_code == 200

        # Fulfill -> credits += 12_345, faction reputation += 42
        ful = await client.post(f"/v2/my/contracts/{contract['id']}/fulfill", headers=headers)
        assert ful.status_code == 200
        expected_credits = (
            10_000
            + CustomContractSimulator.FIXED_ON_ACCEPTED
            + CustomContractSimulator.FIXED_ON_FULFILLED
        )
        assert ful.json()["data"]["agent"]["credits"] == expected_credits

        factions_resp = await client.get("/v2/my/factions", headers=headers)
        assert factions_resp.status_code == 200
        cosmic_rep = next(
            f["reputation"]
            for f in factions_resp.json()["data"]
            if f["symbol"] == FactionSymbol.COSMIC.value
        )
        assert cosmic_rep == CustomContractSimulator.FIXED_REP_DELTA


@pytest.mark.asyncio
async def test_simulation_registry_granular_overrides_contracts_and_market(
    surreal_db: AsyncSurreal,
) -> None:
    """Granular AppSettings overrides (`sim_contracts`, `sim_market`) swap only those subsystems via SimulationRegistry."""
    settings = AppSettings(
        surreal_url="mem://",
        rate_limit_burst=200,
        rate_limit_per_second=100.0,
        sim_contracts=f"{__name__}:make_custom_contract_sim",
        sim_market=f"{__name__}:make_custom_market_sim",
    )
    env = await _bootstrap_http_env(
        surreal_db,
        settings=settings,
        agent_symbol="GRANOVR",
        starting_credits=50_000,
        sim_bundle=None,  # Force SimulationRegistry resolution from AppSettings
    )
    app = env["app"]
    headers = env["headers"]
    ship_symbol = env["ship_symbol"]
    hq: Waypoint = env["hq"]
    now: datetime = env["now"]

    # Confirm granular swap: contracts & market are custom, universe/nav/etc. remain defaults
    assert isinstance(app.state.sim_bundle.contracts, CustomContractSimulator)
    assert isinstance(app.state.sim_bundle.market, CustomMarketSimulator)
    assert isinstance(app.state.sim_bundle.universe, DefaultUniverseGenerator)
    assert not isinstance(app.state.sim_bundle.contracts, DefaultContractSimulator)
    assert not isinstance(app.state.sim_bundle.market, DefaultMarketSimulator)

    # Ensure HQ has a marketplace trading IRON_ORE so we can verify custom market quote price = 111
    iron_good = MarketTradeGood(
        symbol=TradeSymbol.IRON_ORE,
        type="EXCHANGE",
        tradeVolume=20,
        supply=SupplyLevel.MODERATE,
        activity=ActivityLevel.GROWING,
        purchasePrice=999,
        sellPrice=888,
    )
    iron_meta = _make_trade_good(TradeSymbol.IRON_ORE)
    hq_traits = [t.model_dump(mode="json") for t in hq.traits]
    if not any(t["symbol"] == WaypointTraitSymbol.MARKETPLACE.value for t in hq_traits):
        hq_traits.append(
            {
                "symbol": WaypointTraitSymbol.MARKETPLACE.value,
                "name": "Marketplace",
                "description": "A thriving marketplace.",
            }
        )
    await surreal_db.query(
        """
        UPDATE $wp_id SET traits = $traits;
        UPSERT $mkt_id CONTENT {
            waypoint: $wp_id,
            symbol: $symbol,
            system_symbol: $sys_sym,
            exports: [],
            imports: [],
            exchange: [$iron_meta],
            trade_goods: [$iron_good],
            last_updated_at: $now,
            version: 1
        };
        """,
        {
            "wp_id": record_id("waypoint", hq.symbol),
            "mkt_id": record_id("market", hq.symbol),
            "traits": hq_traits,
            "symbol": hq.symbol,
            "sys_sym": hq.systemSymbol,
            "iron_meta": iron_meta.model_dump(mode="json"),
            "iron_good": iron_good.model_dump(mode="json"),
            "now": now.isoformat(),
        },
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Contract negotiation uses CustomContractSimulator
        neg = await client.post(f"/v2/my/ships/{ship_symbol}/negotiate/contract", headers=headers)
        assert neg.status_code == 201
        assert neg.json()["data"]["contract"]["terms"]["payment"]["onAccepted"] == 7_777

        # 2. Cargo purchase uses CustomMarketSimulator (unit price = 111, total = 333)
        buy = await client.post(
            f"/v2/my/ships/{ship_symbol}/purchase",
            headers=headers,
            json={"symbol": TradeSymbol.IRON_ORE.value, "units": 3},
        )
        assert buy.status_code == 201, buy.text
        buy_data = buy.json()["data"]
        assert buy_data["transaction"]["pricePerUnit"] == CustomMarketSimulator.FIXED_UNIT_PRICE
        assert buy_data["transaction"]["totalPrice"] == CustomMarketSimulator.FIXED_UNIT_PRICE * 3
        assert buy_data["agent"]["credits"] == 50_000 - CustomMarketSimulator.FIXED_UNIT_PRICE * 3
