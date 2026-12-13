"""Integration tests for M5 Block C1: ContractService and SystemService.supply_construction."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from surrealdb import AsyncSurreal

from forktraders.db.bootstrap import bootstrap_universe
from forktraders.db.client import record_id
from forktraders.db.repositories import (
    AccountRepository,
    AgentRepository,
    ContractRecord,
    ContractRepository,
    ShipRepository,
    UniverseRepository,
)
from forktraders.db.repositories.market_repo import add_cargo_item
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.schemas.agent import (
    Agent,
    Contract,
    ContractDeliverGood,
    ContractPayment,
    ContractTerms,
)
from forktraders.schemas.common import TradeGood
from forktraders.schemas.enums import (
    ContractType,
    FactionSymbol,
    ShipCrewRotation,
    ShipNavFlightMode,
    ShipNavStatus,
    ShipRole,
    ShipType,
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
from forktraders.schemas.world import Construction, ConstructionMaterial, Waypoint
from forktraders.services.contract_service import ContractService
from forktraders.services.system_service import SystemService
from forktraders.sim.default.catalog import SHIP_TEMPLATES
from forktraders.sim.default.config import DefaultSimSettings
from forktraders.sim.default.contracts import DefaultContractSimulator
from forktraders.sim.default.universe import DefaultUniverseGenerator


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
    destination: Waypoint | None = None,
    arrival: datetime | None = None,
) -> Ship:
    tmpl = SHIP_TEMPLATES[ShipType.SHIP_LIGHT_HAULER]
    origin_wp = ShipNavRouteWaypoint(
        symbol=waypoint.symbol,
        type=waypoint.type,
        systemSymbol=waypoint.systemSymbol,
        x=waypoint.x,
        y=waypoint.y,
    )
    dest = destination or waypoint
    dest_wp = ShipNavRouteWaypoint(
        symbol=dest.symbol,
        type=dest.type,
        systemSymbol=dest.systemSymbol,
        x=dest.x,
        y=dest.y,
    )
    arr_time = arrival or now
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
                origin=origin_wp,
                destination=dest_wp,
                departureTime=now,
                arrival=arr_time,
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


async def _setup_env(
    db: AsyncSurreal,
    *,
    now: datetime,
    agent_symbol: str = "M5SVC",
    starting_credits: int = 100_000,
    ship_status: ShipNavStatus = ShipNavStatus.DOCKED,
    initial_contract: Contract | None = None,
) -> dict[str, object]:
    universe = await DefaultUniverseGenerator(DefaultSimSettings(system_count=3)).generate(
        "reset-m5-services",
        now,
    )
    await bootstrap_universe(
        db,
        universe,
        reset_id="reset-m5-services",
        reset_date="2026-06-01",
        next_reset="2026-06-15T00:00:00Z",
        reset_frequency="biweekly",
        now=now,
    )

    universe_repo = UniverseRepository(db)
    faction = await universe_repo.get_faction(FactionSymbol.COSMIC.value)
    assert faction is not None
    assert faction.headquarters is not None
    hq = await universe_repo.get_waypoint_raw(faction.headquarters)
    assert hq is not None

    system_waypoints = await universe_repo.list_system_waypoints_raw(hq.systemSymbol)
    unaffiliated_wp = next((wp for wp in system_waypoints if wp.faction is None), None)
    if unaffiliated_wp is None:
        # Pick another waypoint in the system and clear its faction in DB for testing
        other_wp = next(wp for wp in system_waypoints if wp.symbol != hq.symbol)
        await db.query(
            "UPDATE $id SET faction = NONE;",
            {"id": record_id("waypoint", other_wp.symbol)},
        )
        unaffiliated_wp = await universe_repo.get_waypoint_raw(other_wp.symbol)
        assert unaffiliated_wp is not None
        assert unaffiliated_wp.faction is None

    jump_gate_wp = next(
        (wp for wp in system_waypoints if wp.type == WaypointType.JUMP_GATE),
        None,
    )
    assert jump_gate_wp is not None

    account_repo = AccountRepository(db)
    account = await account_repo.create_account(
        account_id="acc-m5-svc",
        email="m5svc@example.com",
        token_jti="jti-m5-svc",
        now=now,
    )

    ship = _make_ship(
        ship_symbol=f"{agent_symbol}-1",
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
        reset_id="reset-m5-services",
        ships=[ship],
        contract=initial_contract,
        initial_faction_reputation=0,
        visited_systems=[hq.systemSymbol],
        now=now,
    )

    return {
        "hq": hq,
        "faction": faction,
        "unaffiliated_wp": unaffiliated_wp,
        "jump_gate_wp": jump_gate_wp,
        "ship": ship,
        "agent": agent,
        "system_waypoints": system_waypoints,
    }


async def _set_ship_cargo(db: AsyncSurreal, ship_symbol: str, cargo: ShipCargo) -> None:
    await db.query(
        "UPDATE $id SET cargo = $cargo;",
        {
            "id": record_id("ship", ship_symbol),
            "cargo": cargo.model_dump(mode="json"),
        },
    )


async def _set_ship_in_transit(
    db: AsyncSurreal,
    ship_symbol: str,
    origin: Waypoint,
    destination: Waypoint,
    departure_time: datetime,
    arrival_time: datetime,
) -> None:
    nav = ShipNav(
        systemSymbol=origin.systemSymbol,
        waypointSymbol=origin.symbol,
        route=ShipNavRoute(
            origin=ShipNavRouteWaypoint(
                symbol=origin.symbol,
                type=origin.type,
                systemSymbol=origin.systemSymbol,
                x=origin.x,
                y=origin.y,
            ),
            destination=ShipNavRouteWaypoint(
                symbol=destination.symbol,
                type=destination.type,
                systemSymbol=destination.systemSymbol,
                x=destination.x,
                y=destination.y,
            ),
            departureTime=departure_time,
            arrival=arrival_time,
        ),
        status=ShipNavStatus.IN_TRANSIT,
        flightMode=ShipNavFlightMode.CRUISE,
    )
    await db.query(
        "UPDATE $id SET nav = $nav;",
        {
            "id": record_id("ship", ship_symbol),
            "nav": nav.model_dump(mode="json"),
        },
    )


@pytest.mark.asyncio
async def test_contract_service_full_lifecycle_and_lazy_arrival(surreal_db: AsyncSurreal) -> None:
    """Negotiate -> list/get -> accept -> lazy-arrival deliver -> fulfill with reputation update."""
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    env = await _setup_env(surreal_db, now=now, agent_symbol="LIFECYCLE", starting_credits=50_000)
    hq = env["hq"]
    assert isinstance(hq, Waypoint)
    ship_symbol = "LIFECYCLE-1"

    contract_service = ContractService(surreal_db, DefaultContractSimulator())
    contract_repo = ContractRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)
    universe_repo = UniverseRepository(surreal_db)

    # Confirm exports from forktraders.db.repositories
    assert ContractRepository is not None
    assert ContractRecord is not None

    # 1. Negotiate contract at HQ
    contract = await contract_service.negotiate_contract("LIFECYCLE", ship_symbol, now=now)
    assert contract.accepted is False
    assert contract.fulfilled is False
    assert contract.factionSymbol == FactionSymbol.COSMIC.value
    assert contract.terms.deliver is not None
    assert len(contract.terms.deliver) == 1

    # 2. List & Get
    listed, total = await contract_service.list_contracts("LIFECYCLE", page=1, limit=10, now=now)
    assert total == 1
    assert listed[0].id == contract.id

    fetched = await contract_service.get_contract("LIFECYCLE", contract.id, now=now)
    assert fetched.id == contract.id

    # 3. Accept -> credits += onAccepted
    accepted_contract, accepted_agent = await contract_service.accept_contract(
        "LIFECYCLE",
        contract.id,
        now=now + timedelta(minutes=1),
    )
    assert accepted_contract.accepted is True
    assert accepted_agent.credits == 50_000 + contract.terms.payment.onAccepted

    # 4. Prepare ship cargo & simulate ship IN_TRANSIT arriving at destinationSymbol
    deliver_term = accepted_contract.terms.deliver[0]
    trade_sym = TradeSymbol(deliver_term.tradeSymbol)
    dest_wp = await universe_repo.get_waypoint_raw(deliver_term.destinationSymbol)
    assert dest_wp is not None

    required_units = deliver_term.unitsRequired
    ship_rec = await ship_repo.get_agent_ship_record("LIFECYCLE", ship_symbol, now=now)
    assert ship_rec is not None
    loaded_cargo = add_cargo_item(
        ShipCargo(capacity=max(200, required_units + 10), units=0, inventory=[]),
        _make_trade_good(trade_sym),
        required_units + 5,
    )
    await _set_ship_cargo(surreal_db, ship_symbol, loaded_cargo)

    depart_at = now + timedelta(minutes=2)
    arrive_at = now + timedelta(minutes=10)
    await _set_ship_in_transit(surreal_db, ship_symbol, hq, dest_wp, depart_at, arrive_at)

    # Delivering while still in transit fails
    with pytest.raises(AppError) as transit_exc:
        await contract_service.deliver_contract(
            "LIFECYCLE",
            contract.id,
            ship_symbol,
            trade_sym,
            1,
            now=arrive_at - timedelta(seconds=1),
        )
    assert transit_exc.value.code == ErrorCode.SHIP_IN_TRANSIT

    # Delivering at arrival lazily reconciles IN_TRANSIT -> IN_ORBIT and caps to remaining units
    delivered_contract, updated_cargo = await contract_service.deliver_contract(
        "LIFECYCLE",
        contract.id,
        ship_symbol,
        trade_sym,
        required_units + 5,
        now=arrive_at,
    )
    assert delivered_contract.terms.deliver is not None
    assert delivered_contract.terms.deliver[0].unitsFulfilled == required_units
    assert updated_cargo.units == 5

    # Ship should now be IN_ORBIT at destinationSymbol
    reconciled_ship = await ship_repo.get_agent_ship("LIFECYCLE", ship_symbol, now=arrive_at)
    assert reconciled_ship is not None
    assert reconciled_ship.nav.status == ShipNavStatus.IN_ORBIT
    assert reconciled_ship.nav.waypointSymbol == dest_wp.symbol

    # 5. Fulfill -> credits += onFulfilled, faction reputation increases
    fulfilled_contract, fulfilled_agent = await contract_service.fulfill_contract(
        "LIFECYCLE",
        contract.id,
        now=arrive_at + timedelta(minutes=1),
    )
    assert fulfilled_contract.fulfilled is True
    assert fulfilled_agent.credits == (
        50_000 + contract.terms.payment.onAccepted + contract.terms.payment.onFulfilled
    )

    rep = await contract_repo.get_faction_reputation("LIFECYCLE", FactionSymbol.COSMIC)
    assert rep > 0


@pytest.mark.asyncio
async def test_expired_contract_clawback_on_list_and_renegotiate(surreal_db: AsyncSurreal) -> None:
    """Expired accepted unfulfilled contract claws back onAccepted (even negative credits) on list_contracts."""
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    env = await _setup_env(surreal_db, now=now, agent_symbol="CLAWBACK", starting_credits=500)
    hq = env["hq"]
    assert isinstance(hq, Waypoint)

    contract_service = ContractService(surreal_db, DefaultContractSimulator())
    contract_repo = ContractRepository(surreal_db)
    agent_repo = AgentRepository(surreal_db)

    offered = await contract_service.negotiate_contract("CLAWBACK", "CLAWBACK-1", now=now)
    accepted, agent_after_accept = await contract_service.accept_contract(
        "CLAWBACK",
        offered.id,
        now=now + timedelta(minutes=1),
    )
    on_accepted = accepted.terms.payment.onAccepted
    assert agent_after_accept.credits == 500 + on_accepted

    # Spend all credits so clawback pushes agent into negative credits
    await surreal_db.query(
        "UPDATE $id SET credits = 100;",
        {"id": record_id("agent", "CLAWBACK")},
    )

    after_deadline = accepted.terms.deadline + timedelta(seconds=1)

    # list_contracts lazily reclaims expired contract
    contracts, total = await contract_service.list_contracts(
        "CLAWBACK",
        page=1,
        limit=10,
        now=after_deadline,
    )
    assert total == 1
    assert contracts[0].id == accepted.id

    agent_after_clawback = await agent_repo.get_agent("CLAWBACK")
    assert agent_after_clawback is not None
    assert agent_after_clawback.credits == 100 - on_accepted
    assert agent_after_clawback.credits < 0

    rep = await contract_repo.get_faction_reputation("CLAWBACK", FactionSymbol.COSMIC)
    assert rep < 0

    # Second list_contracts / get_contract is idempotent (no double clawback)
    await contract_service.list_contracts("CLAWBACK", page=1, limit=10, now=after_deadline)
    await contract_service.get_contract("CLAWBACK", accepted.id, now=after_deadline)
    agent_still = await agent_repo.get_agent("CLAWBACK")
    assert agent_still is not None
    assert agent_still.credits == 100 - on_accepted

    # Delivering or fulfilling a revoked expired contract fails with CONTRACT_EXPIRED
    with pytest.raises(AppError) as fulfill_exc:
        await contract_service.fulfill_contract("CLAWBACK", accepted.id, now=after_deadline)
    assert fulfill_exc.value.code == ErrorCode.CONTRACT_EXPIRED

    # Because previous contract expired & was revoked, agent can now negotiate a new contract
    new_contract = await contract_service.negotiate_contract(
        "CLAWBACK",
        "CLAWBACK-1",
        now=after_deadline + timedelta(minutes=1),
    )
    assert new_contract.id != accepted.id


@pytest.mark.asyncio
async def test_negotiate_preconditions(surreal_db: AsyncSurreal) -> None:
    """Verify negotiate_contract checks transit, lazy arrival, faction presence, and 1-contract limit."""
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    env = await _setup_env(surreal_db, now=now, agent_symbol="PRECOND")
    hq = env["hq"]
    unaffiliated_wp = env["unaffiliated_wp"]
    assert isinstance(hq, Waypoint)
    assert isinstance(unaffiliated_wp, Waypoint)

    contract_service = ContractService(surreal_db, DefaultContractSimulator())

    # 1. Unknown ship -> 404 NOT_FOUND
    with pytest.raises(AppError) as missing_ship:
        await contract_service.negotiate_contract("PRECOND", "PRECOND-999", now=now)
    assert missing_ship.value.code == ErrorCode.NOT_FOUND
    assert missing_ship.value.status_code == 404

    # 2. Ship at waypoint without faction -> VALIDATION_ERROR
    await _set_ship_in_transit(
        surreal_db,
        "PRECOND-1",
        hq,
        unaffiliated_wp,
        now,
        now + timedelta(minutes=5),
    )
    # While still IN_TRANSIT -> SHIP_IN_TRANSIT
    with pytest.raises(AppError) as in_transit_exc:
        await contract_service.negotiate_contract(
            "PRECOND",
            "PRECOND-1",
            now=now + timedelta(minutes=2),
        )
    assert in_transit_exc.value.code == ErrorCode.SHIP_IN_TRANSIT

    # After arrival at unaffiliated waypoint -> lazy arrival reconciles, then fails faction check
    with pytest.raises(AppError) as no_faction_exc:
        await contract_service.negotiate_contract(
            "PRECOND",
            "PRECOND-1",
            now=now + timedelta(minutes=5),
        )
    assert no_faction_exc.value.code == ErrorCode.VALIDATION_ERROR

    # 3. Fly back to HQ with lazy arrival -> negotiate succeeds
    arrive_hq = now + timedelta(minutes=15)
    await _set_ship_in_transit(
        surreal_db,
        "PRECOND-1",
        unaffiliated_wp,
        hq,
        now + timedelta(minutes=6),
        arrive_hq,
    )
    first_contract = await contract_service.negotiate_contract(
        "PRECOND",
        "PRECOND-1",
        now=arrive_hq,
    )
    assert first_contract.accepted is False

    # 4. 1-contract limit prevents negotiating a second active/offered contract
    with pytest.raises(AppError) as limit_exc:
        await contract_service.negotiate_contract(
            "PRECOND",
            "PRECOND-1",
            now=arrive_hq + timedelta(minutes=1),
        )
    assert limit_exc.value.code == ErrorCode.CONTRACT_LIMIT_REACHED


@pytest.mark.asyncio
async def test_system_service_supply_construction_unlocks_jump_gate(surreal_db: AsyncSurreal) -> None:
    """SystemService.supply_construction reconciles lazy arrival and unlocks JUMP_GATE on completion."""
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    env = await _setup_env(surreal_db, now=now, agent_symbol="BUILDER")
    hq = env["hq"]
    jump_gate_wp = env["jump_gate_wp"]
    assert isinstance(hq, Waypoint)
    assert isinstance(jump_gate_wp, Waypoint)

    system_service = SystemService(surreal_db)
    universe_repo = UniverseRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)

    # Ensure the jump gate is under construction with known small material requirements
    construction = Construction(
        symbol=jump_gate_wp.symbol,
        materials=[
            ConstructionMaterial(tradeSymbol=TradeSymbol.FAB_MATS, required=10, fulfilled=0),
            ConstructionMaterial(
                tradeSymbol=TradeSymbol.QUANTUM_STABILIZERS,
                required=5,
                fulfilled=0,
            ),
        ],
        isComplete=False,
    )
    traits_with_uc = [t.model_dump(mode="json") for t in jump_gate_wp.traits]
    if not any(t["symbol"] == WaypointTraitSymbol.UNDER_CONSTRUCTION.value for t in traits_with_uc):
        traits_with_uc.append(
            {
                "symbol": WaypointTraitSymbol.UNDER_CONSTRUCTION.value,
                "name": "Under Construction",
                "description": "This waypoint is currently under construction.",
            }
        )
    await surreal_db.query(
        """
        UPDATE $wp_id SET is_under_construction = true, traits = $traits, version = 1;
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
            "cons_id": record_id("construction", jump_gate_wp.symbol),
            "symbol": jump_gate_wp.symbol,
            "traits": traits_with_uc,
            "materials": [m.model_dump(mode="json") for m in construction.materials],
        },
    )

    # Load ship with both materials
    cargo = ShipCargo(capacity=100, units=0, inventory=[])
    cargo = add_cargo_item(cargo, _make_trade_good(TradeSymbol.FAB_MATS), 12)
    cargo = add_cargo_item(cargo, _make_trade_good(TradeSymbol.QUANTUM_STABILIZERS), 5)
    await _set_ship_cargo(surreal_db, "BUILDER-1", cargo)

    # Put ship IN_TRANSIT towards the jump gate
    arrive_at = now + timedelta(minutes=10)
    await _set_ship_in_transit(surreal_db, "BUILDER-1", hq, jump_gate_wp, now, arrive_at)

    # Mismatched system_symbol -> 404 NOT_FOUND
    with pytest.raises(AppError) as bad_sys_exc:
        await system_service.supply_construction(
            "BUILDER",
            "X1-WRONG",
            jump_gate_wp.symbol,
            "BUILDER-1",
            TradeSymbol.FAB_MATS,
            10,
            now=arrive_at,
        )
    assert bad_sys_exc.value.code == ErrorCode.NOT_FOUND

    # Still IN_TRANSIT before arrival -> SHIP_IN_TRANSIT
    with pytest.raises(AppError) as transit_exc:
        await system_service.supply_construction(
            "BUILDER",
            jump_gate_wp.systemSymbol,
            jump_gate_wp.symbol,
            "BUILDER-1",
            TradeSymbol.FAB_MATS,
            10,
            now=arrive_at - timedelta(seconds=5),
        )
    assert transit_exc.value.code == ErrorCode.SHIP_IN_TRANSIT

    # Supply FAB_MATS at arrival -> lazily reconciles IN_TRANSIT -> IN_ORBIT, caps 12 -> 10
    cons_after_1, cargo_after_1 = await system_service.supply_construction(
        "BUILDER",
        jump_gate_wp.systemSymbol,
        jump_gate_wp.symbol,
        "BUILDER-1",
        TradeSymbol.FAB_MATS,
        12,
        now=arrive_at,
    )
    assert cons_after_1.isComplete is False
    fab_mat = next(m for m in cons_after_1.materials if m.tradeSymbol == TradeSymbol.FAB_MATS)
    assert fab_mat.fulfilled == 10
    assert cargo_after_1.units == 7  # 2 leftover FAB_MATS + 5 QUANTUM_STABILIZERS

    reconciled_ship = await ship_repo.get_agent_ship("BUILDER", "BUILDER-1", now=arrive_at)
    assert reconciled_ship is not None
    assert reconciled_ship.nav.status == ShipNavStatus.IN_ORBIT
    assert reconciled_ship.nav.waypointSymbol == jump_gate_wp.symbol

    # Supply QUANTUM_STABILIZERS -> completes construction & unlocks JUMP_GATE
    cons_final, cargo_final = await system_service.supply_construction(
        "BUILDER",
        jump_gate_wp.systemSymbol,
        jump_gate_wp.symbol,
        "BUILDER-1",
        TradeSymbol.QUANTUM_STABILIZERS,
        5,
        now=arrive_at + timedelta(seconds=10),
    )
    assert cons_final.isComplete is True
    assert cargo_final.units == 2

    wp_final = await universe_repo.get_waypoint_raw(jump_gate_wp.symbol)
    assert wp_final is not None
    assert wp_final.isUnderConstruction is False
    assert WaypointTraitSymbol.UNDER_CONSTRUCTION not in {t.symbol for t in wp_final.traits}

    # Reading construction after completion still returns the completed Construction record
    fetched_cons = await system_service.get_construction(
        jump_gate_wp.systemSymbol,
        jump_gate_wp.symbol,
    )
    assert fetched_cons.isComplete is True
