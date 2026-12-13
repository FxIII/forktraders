"""M4 end-to-end & concurrency API tests: chart, survey, extract, siphon, refine, and scan/*."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import copy
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest
from surrealdb import AsyncSurreal

from forktraders.cli.main import create_account
from forktraders.config import AppSettings
from forktraders.db.client import apply_schema, open_surreal, record_id
from forktraders.db.repositories.ship_repo import ShipRepository
from forktraders.db.repositories.survey_repo import SurveyRepository
from forktraders.domain.errors import ErrorCode
from forktraders.main import create_app
from forktraders.schemas.enums import (
    ShipModuleSymbol,
    ShipMountSymbol,
    ShipNavFlightMode,
    ShipNavStatus,
    SurveySize,
    TradeSymbol,
    WaypointTraitSymbol,
    WaypointType,
)
from forktraders.schemas.fleet import (
    Cooldown,
    ShipCargo,
    ShipCargoItem,
    ShipNav,
    ShipNavRoute,
    ShipNavRouteWaypoint,
)
from forktraders.services.fleet_nav import FleetNavService
from forktraders.services.fleet_resources import FleetResourcesService
from forktraders.services.fleet_scan import FleetScanService
from forktraders.services.status_service import perform_universe_reset
from forktraders.services.survey_signer import SurveySigner
from forktraders.sim.default.catalog import MODULES, MOUNTS
from forktraders.sim.default.profile import create_default_registry
from forktraders.sim.registry import SimulationContext


class _MutableClock:
    """Deterministic controllable UTC clock for testing cooldowns, expiry, and lazy arrival."""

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
def m4_settings() -> AppSettings:
    return AppSettings(
        surreal_url="mem://",
        surreal_ns="test_m4_api",
        surreal_db="universe",
        jwt_secret="m4-test-jwt-secret-key-32-bytes-minimum!!",
        survey_hmac_secret="m4-test-survey-hmac-secret-key-32-bytes!!",
        rate_limit_burst=500,
        rate_limit_per_second=250.0,
    )


@pytest.fixture
async def m4_db(m4_settings: AppSettings) -> AsyncIterator[AsyncSurreal]:
    async with open_surreal(m4_settings) as db:
        await apply_schema(db)
        registry = create_default_registry()
        bundle = registry.build(m4_settings, SimulationContext(db=db))
        await perform_universe_reset(
            db,
            bundle.universe,
            reset_id="reset-m4-api",
            now=datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC),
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
    return {"Authorization": f"Bearer {payload['token']}"}, payload


def _install_clock(app: Any, clock: _MutableClock) -> None:
    db = app.state.db
    bundle = app.state.sim_bundle
    signer = app.state.survey_signer
    app.state.fleet_nav_service = FleetNavService(
        db,
        bundle.navigation,
        bundle.market,
        app.state.departure_publisher,
        exploration=bundle.exploration,
        clock=clock,
    )
    app.state.fleet_resources_service = FleetResourcesService(
        db,
        bundle.extraction,
        signer,
        clock=clock,
    )
    app.state.fleet_scan_service = FleetScanService(
        db,
        bundle.exploration,
        clock=clock,
    )


async def _ensure_waypoint_of_type(
    db: AsyncSurreal,
    system_symbol: str,
    wp_type: WaypointType,
    *,
    symbol_suffix: str,
    x: int,
    y: int,
    traits: list[dict[str, str]],
    charted: bool = True,
) -> str:
    """Return an existing waypoint of `wp_type` in `system_symbol` or create one."""
    res = await db.query(
        "SELECT * FROM waypoint WHERE system_symbol = $sys AND type = $t LIMIT 1;",
        {"sys": system_symbol, "t": wp_type.value},
    )
    rows = res[0] if isinstance(res, list) and res else []
    if isinstance(rows, dict) and "result" in rows:
        rows = rows["result"]
    if rows and charted and rows[0].get("chart") is not None:
        return str(rows[0]["symbol"])

    wp_symbol = f"{system_symbol}-{symbol_suffix}"
    chart_doc = (
        {
            "waypointSymbol": wp_symbol,
            "submittedBy": "COSMIC",
            "submittedOn": "2026-12-11T00:00:00Z",
        }
        if charted
        else None
    )
    await db.query(
        """
        UPSERT $wp_id CONTENT {
            symbol: $sym,
            system: $sys_id,
            system_symbol: $sys,
            type: $wtype,
            x: $x,
            y: $y,
            orbitals: [],
            traits: $traits,
            modifiers: [],
            chart: $chart,
            is_under_construction: false,
            version: 0
        };
        """,
        {
            "wp_id": record_id("waypoint", wp_symbol),
            "sym": wp_symbol,
            "sys_id": record_id("system", system_symbol),
            "sys": system_symbol,
            "wtype": wp_type.value,
            "x": x,
            "y": y,
            "traits": traits,
            "chart": chart_doc,
        },
    )
    return wp_symbol


async def _configure_ship(
    db: AsyncSurreal,
    ship_symbol: str,
    *,
    waypoint_symbol: str,
    system_symbol: str,
    wp_type: WaypointType,
    x: int = 10,
    y: int = 10,
    status: ShipNavStatus = ShipNavStatus.IN_ORBIT,
    flight_mode: ShipNavFlightMode = ShipNavFlightMode.CRUISE,
    mount_symbols: list[ShipMountSymbol] | None = None,
    module_symbols: list[ShipModuleSymbol] | None = None,
    cargo_items: list[ShipCargoItem] | None = None,
    cargo_capacity: int = 60,
    clear_cooldown: bool = True,
) -> None:
    """Place a ship at a specific waypoint with desired mounts, modules, cargo, and status."""
    wp_route = ShipNavRouteWaypoint(
        symbol=waypoint_symbol,
        type=wp_type,
        systemSymbol=system_symbol,
        x=x,
        y=y,
    )
    ts = datetime(2026, 12, 11, 11, 0, 0, tzinfo=UTC)
    nav = ShipNav(
        systemSymbol=system_symbol,
        waypointSymbol=waypoint_symbol,
        route=ShipNavRoute(
            origin=wp_route,
            destination=wp_route,
            departureTime=ts,
            arrival=ts,
        ),
        status=status,
        flightMode=flight_mode,
    )
    updates: dict[str, Any] = {
        "nav": nav.model_dump(mode="json"),
    }
    if mount_symbols is not None:
        updates["mounts"] = [MOUNTS[m].model_dump(mode="json") for m in mount_symbols]
    if module_symbols is not None:
        updates["modules"] = [MODULES[m].model_dump(mode="json") for m in module_symbols]
    if cargo_items is not None:
        total_units = sum(item.units for item in cargo_items)
        cargo = ShipCargo(
            capacity=cargo_capacity,
            units=total_units,
            inventory=cargo_items,
        )
        updates["cargo"] = cargo.model_dump(mode="json")
    if clear_cooldown:
        updates["cooldown"] = {
            "shipSymbol": ship_symbol,
            "totalSeconds": 0,
            "expiration": None,
        }

    await db.query(
        "UPDATE $ship_id MERGE $updates;",
        {"ship_id": record_id("ship", ship_symbol), "updates": updates},
    )


async def _clone_ship_for_agent(
    db: AsyncSurreal,
    *,
    source_ship_symbol: str,
    new_ship_symbol: str,
    agent_symbol: str,
) -> None:
    """Duplicate an existing ship record under a new symbol for concurrency tests."""
    repo = ShipRepository(db)
    src = await repo.get_ship_row(source_ship_symbol)
    assert src is not None
    doc = copy.deepcopy(src)
    doc.pop("id", None)
    doc["symbol"] = new_ship_symbol
    doc["agent"] = record_id("agent", agent_symbol)
    doc["registration"]["name"] = new_ship_symbol
    doc["cooldown"] = {
        "shipSymbol": new_ship_symbol,
        "totalSeconds": 0,
        "expiration": None,
    }
    doc["version"] = 0
    await db.query(
        "CREATE $ship_id CONTENT $doc;",
        {"ship_id": record_id("ship", new_ship_symbol), "doc": doc},
    )


# ---------------------------------------------------------------------------
# 1. Main wiring & authentication guard across all 9 M4 endpoints
# ---------------------------------------------------------------------------


async def test_m4_main_wiring_and_auth_required(
    m4_settings: AppSettings,
    m4_db: AsyncSurreal,
) -> None:
    app = create_app(m4_settings, db=m4_db)
    with TestClient(app) as client:
        assert isinstance(app.state.survey_signer, SurveySigner)
        assert isinstance(app.state.fleet_resources_service, FleetResourcesService)
        assert isinstance(app.state.fleet_scan_service, FleetScanService)
        assert isinstance(app.state.fleet_nav_service, FleetNavService)
        assert app.state.fleet_nav_service._exploration is app.state.sim_bundle.exploration

        endpoints: list[tuple[str, dict[str, Any] | None]] = [
            ("/v2/my/ships/TEST-1/chart", None),
            ("/v2/my/ships/TEST-1/survey", None),
            ("/v2/my/ships/TEST-1/extract", None),
            (
                "/v2/my/ships/TEST-1/extract/survey",
                {
                    "signature": "fake",
                    "symbol": "X1-TEST-A1",
                    "deposits": [{"symbol": "IRON_ORE"}],
                    "expiration": "2026-12-11T13:00:00Z",
                    "size": "MODERATE",
                },
            ),
            ("/v2/my/ships/TEST-1/siphon", None),
            ("/v2/my/ships/TEST-1/refine", {"produce": "IRON"}),
            ("/v2/my/ships/TEST-1/scan/systems", None),
            ("/v2/my/ships/TEST-1/scan/waypoints", None),
            ("/v2/my/ships/TEST-1/scan/ships", None),
        ]
        for path, body in endpoints:
            resp = client.post(path, json=body) if body is not None else client.post(path)
            assert resp.status_code == 401, f"Expected 401 on {path}, got {resp.status_code}"


# ---------------------------------------------------------------------------
# 2. Survey, Extract, Extract/Survey, Siphon, Refine + "yield" serialization
# ---------------------------------------------------------------------------


async def test_m4_resources_endpoints_and_yield_serialization(
    m4_settings: AppSettings,
    m4_db: AsyncSurreal,
) -> None:
    clock = _MutableClock(datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC))
    app = create_app(m4_settings, db=m4_db)

    with TestClient(app) as client:
        _install_clock(app, clock)
        hdr, reg = await _register_agent(
            client, m4_db, m4_settings, account_id="acc-res", symbol="MINERX"
        )
        ship_sym = reg["ships"][0]["symbol"]
        sys_sym = reg["ships"][0]["nav"]["systemSymbol"]

        asteroid_sym = await _ensure_waypoint_of_type(
            m4_db,
            sys_sym,
            WaypointType.ASTEROID,
            symbol_suffix="M4AST",
            x=25,
            y=15,
            traits=[
                {
                    "symbol": WaypointTraitSymbol.COMMON_METAL_DEPOSITS.value,
                    "name": "Common Metal Deposits",
                    "description": "Rich in iron and copper ore.",
                }
            ],
        )
        gas_giant_sym = await _ensure_waypoint_of_type(
            m4_db,
            sys_sym,
            WaypointType.GAS_GIANT,
            symbol_suffix="M4GAS",
            x=40,
            y=20,
            traits=[
                {
                    "symbol": WaypointTraitSymbol.VIBRANT_AURORAS.value,
                    "name": "Vibrant Auroras",
                    "description": "Ionized gas atmosphere.",
                }
            ],
        )

        # Equip surveyor + mining laser at asteroid in orbit
        await _configure_ship(
            m4_db,
            ship_sym,
            waypoint_symbol=asteroid_sym,
            system_symbol=sys_sym,
            wp_type=WaypointType.ASTEROID,
            x=25,
            y=15,
            status=ShipNavStatus.IN_ORBIT,
            mount_symbols=[
                ShipMountSymbol.MOUNT_SURVEYOR_I,
                ShipMountSymbol.MOUNT_MINING_LASER_I,
            ],
            cargo_items=[],
            cargo_capacity=80,
        )

        # 1) POST /survey
        survey_resp = client.post(f"/v2/my/ships/{ship_sym}/survey", headers=hdr)
        assert survey_resp.status_code == 201, survey_resp.text
        survey_body = survey_resp.json()
        assert _collect_null_paths(survey_body) == []
        surveys = survey_body["data"]["surveys"]
        assert len(surveys) >= 1
        assert survey_body["data"]["cooldown"]["totalSeconds"] > 0
        signed_survey = surveys[0]
        assert signed_survey["symbol"] == asteroid_sym
        assert signed_survey["signature"]

        # Advance past cooldown
        clock.advance(survey_body["data"]["cooldown"]["totalSeconds"] + 5)

        # 2) POST /extract
        extract_resp = client.post(f"/v2/my/ships/{ship_sym}/extract", headers=hdr)
        assert extract_resp.status_code == 201, extract_resp.text
        extract_body = extract_resp.json()
        assert _collect_null_paths(extract_body) == []
        ext_data = extract_body["data"]
        assert "yield" in ext_data["extraction"]
        assert "yield_" not in ext_data["extraction"]
        assert ext_data["extraction"]["shipSymbol"] == ship_sym
        assert ext_data["extraction"]["yield"]["units"] >= 1
        assert ext_data["cargo"]["units"] == ext_data["extraction"]["yield"]["units"]
        assert isinstance(ext_data["events"], list)

        # Advance past cooldown
        clock.advance(ext_data["cooldown"]["totalSeconds"] + 5)

        # 3) POST /extract/survey
        ext_survey_resp = client.post(
            f"/v2/my/ships/{ship_sym}/extract/survey",
            headers=hdr,
            json=signed_survey,
        )
        assert ext_survey_resp.status_code == 201, ext_survey_resp.text
        ext_survey_body = ext_survey_resp.json()
        assert _collect_null_paths(ext_survey_body) == []
        ext_s_data = ext_survey_body["data"]
        assert "yield" in ext_s_data["extraction"]
        assert "yield_" not in ext_s_data["extraction"]
        deposit_symbols = {d["symbol"] for d in signed_survey["deposits"]}
        assert ext_s_data["extraction"]["yield"]["symbol"] in deposit_symbols
        assert ext_s_data["extraction"]["yield"]["units"] >= 1

        # 4) POST /siphon at GAS_GIANT
        clock.advance(ext_s_data["cooldown"]["totalSeconds"] + 5)
        await _configure_ship(
            m4_db,
            ship_sym,
            waypoint_symbol=gas_giant_sym,
            system_symbol=sys_sym,
            wp_type=WaypointType.GAS_GIANT,
            x=40,
            y=20,
            status=ShipNavStatus.IN_ORBIT,
            mount_symbols=[ShipMountSymbol.MOUNT_GAS_SIPHON_I],
            module_symbols=[ShipModuleSymbol.MODULE_GAS_PROCESSOR_I],
            cargo_items=[],
            cargo_capacity=80,
        )
        siphon_resp = client.post(f"/v2/my/ships/{ship_sym}/siphon", headers=hdr)
        assert siphon_resp.status_code == 201, siphon_resp.text
        siphon_body = siphon_resp.json()
        assert _collect_null_paths(siphon_body) == []
        siphon_data = siphon_body["data"]
        assert "yield" in siphon_data["siphon"]
        assert "yield_" not in siphon_data["siphon"]
        assert siphon_data["siphon"]["shipSymbol"] == ship_sym
        assert siphon_data["siphon"]["yield"]["units"] >= 1
        assert siphon_data["cargo"]["units"] == siphon_data["siphon"]["yield"]["units"]
        assert isinstance(siphon_data["events"], list)

        # 5) POST /refine (IRON_ORE -> IRON)
        clock.advance(siphon_data["cooldown"]["totalSeconds"] + 5)
        await _configure_ship(
            m4_db,
            ship_sym,
            waypoint_symbol=gas_giant_sym,
            system_symbol=sys_sym,
            wp_type=WaypointType.GAS_GIANT,
            x=40,
            y=20,
            status=ShipNavStatus.IN_ORBIT,
            module_symbols=[ShipModuleSymbol.MODULE_ORE_REFINERY_I],
            cargo_items=[
                ShipCargoItem(
                    symbol=TradeSymbol.IRON_ORE,
                    name="Iron Ore",
                    description="Raw iron ore.",
                    units=30,
                )
            ],
            cargo_capacity=80,
        )
        refine_resp = client.post(
            f"/v2/my/ships/{ship_sym}/refine",
            headers=hdr,
            json={"produce": "IRON"},
        )
        assert refine_resp.status_code == 201, refine_resp.text
        refine_body = refine_resp.json()
        assert _collect_null_paths(refine_body) == []
        ref_data = refine_body["data"]
        assert ref_data["produced"] == [{"tradeSymbol": "IRON", "units": 10}]
        assert ref_data["consumed"] == [{"tradeSymbol": "IRON_ORE", "units": 30}]
        assert ref_data["cooldown"]["totalSeconds"] > 0
        inv = {item["symbol"]: item["units"] for item in ref_data["cargo"]["inventory"]}
        assert inv.get("IRON") == 10
        assert "IRON_ORE" not in inv


# ---------------------------------------------------------------------------
# 3. HMAC Survey anti-tampering & expiry via HTTP
# ---------------------------------------------------------------------------


async def test_m4_survey_hmac_anti_tampering_and_expiry(
    m4_settings: AppSettings,
    m4_db: AsyncSurreal,
) -> None:
    clock = _MutableClock(datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC))
    app = create_app(m4_settings, db=m4_db)

    with TestClient(app) as client:
        _install_clock(app, clock)
        hdr, reg = await _register_agent(
            client, m4_db, m4_settings, account_id="acc-hmac", symbol="HMACCHK"
        )
        ship_sym = reg["ships"][0]["symbol"]
        sys_sym = reg["ships"][0]["nav"]["systemSymbol"]

        asteroid_sym = await _ensure_waypoint_of_type(
            m4_db,
            sys_sym,
            WaypointType.ASTEROID,
            symbol_suffix="M4HMAC",
            x=15,
            y=15,
            traits=[
                {
                    "symbol": WaypointTraitSymbol.COMMON_METAL_DEPOSITS.value,
                    "name": "Common Metal Deposits",
                    "description": "Metal deposits.",
                }
            ],
        )
        await _configure_ship(
            m4_db,
            ship_sym,
            waypoint_symbol=asteroid_sym,
            system_symbol=sys_sym,
            wp_type=WaypointType.ASTEROID,
            x=15,
            y=15,
            status=ShipNavStatus.IN_ORBIT,
            mount_symbols=[
                ShipMountSymbol.MOUNT_SURVEYOR_I,
                ShipMountSymbol.MOUNT_MINING_LASER_I,
            ],
            cargo_items=[],
        )

        s_resp = client.post(f"/v2/my/ships/{ship_sym}/survey", headers=hdr)
        assert s_resp.status_code == 201, s_resp.text
        valid_survey = s_resp.json()["data"]["surveys"][0]
        clock.advance(s_resp.json()["data"]["cooldown"]["totalSeconds"] + 5)

        # Tamper every single field and ensure HTTP 400 VALIDATION_ERROR
        tampered_variants: list[tuple[str, dict[str, Any]]] = []

        t_sig = copy.deepcopy(valid_survey)
        t_sig["signature"] = valid_survey["signature"][:-4] + "0000"
        tampered_variants.append(("signature", t_sig))

        t_sym = copy.deepcopy(valid_survey)
        t_sym["symbol"] = f"{sys_sym}-OTHER"
        tampered_variants.append(("symbol", t_sym))

        t_dep = copy.deepcopy(valid_survey)
        t_dep["deposits"] = [{"symbol": TradeSymbol.DIAMONDS.value}]
        tampered_variants.append(("deposits", t_dep))

        t_exp = copy.deepcopy(valid_survey)
        exp_dt = datetime.fromisoformat(valid_survey["expiration"].replace("Z", "+00:00"))
        t_exp["expiration"] = (exp_dt + timedelta(hours=1)).isoformat()
        tampered_variants.append(("expiration", t_exp))

        t_size = copy.deepcopy(valid_survey)
        t_size["size"] = (
            SurveySize.LARGE.value
            if valid_survey["size"] != SurveySize.LARGE.value
            else SurveySize.SMALL.value
        )
        tampered_variants.append(("size", t_size))

        for field_name, payload in tampered_variants:
            resp = client.post(
                f"/v2/my/ships/{ship_sym}/extract/survey",
                headers=hdr,
                json=payload,
            )
            assert resp.status_code == 400, f"Tampered {field_name} should fail: {resp.text}"
            assert resp.json()["error"]["code"] == int(ErrorCode.VALIDATION_ERROR)

        # Expire the legitimate survey and verify SURVEY_EXPIRED
        exp_dt = datetime.fromisoformat(valid_survey["expiration"].replace("Z", "+00:00"))
        delta_sec = int((exp_dt - clock()).total_seconds()) + 10
        clock.advance(delta_sec)

        expired_resp = client.post(
            f"/v2/my/ships/{ship_sym}/extract/survey",
            headers=hdr,
            json=valid_survey,
        )
        assert expired_resp.status_code == 400, expired_resp.text
        assert expired_resp.json()["error"]["code"] == int(ErrorCode.VALIDATION_ERROR)


# ---------------------------------------------------------------------------
# 4. Concurrent multi-ship extract/survey exhaustion via asyncio.gather
# ---------------------------------------------------------------------------


async def test_m4_concurrent_extract_survey_exhaustion(
    m4_settings: AppSettings,
    m4_db: AsyncSurreal,
) -> None:
    clock = _MutableClock(datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC))
    app = create_app(m4_settings, db=m4_db)

    with TestClient(app) as client:
        _install_clock(app, clock)
        hdr, reg = await _register_agent(
            client, m4_db, m4_settings, account_id="acc-conc-surv", symbol="SWARMEX"
        )
        base_ship = reg["ships"][0]["symbol"]
        sys_sym = reg["ships"][0]["nav"]["systemSymbol"]

        asteroid_sym = await _ensure_waypoint_of_type(
            m4_db,
            sys_sym,
            WaypointType.ASTEROID,
            symbol_suffix="M4CONC",
            x=20,
            y=20,
            traits=[
                {
                    "symbol": WaypointTraitSymbol.COMMON_METAL_DEPOSITS.value,
                    "name": "Common Metal Deposits",
                    "description": "Metal deposits.",
                }
            ],
        )

        ship_symbols = [base_ship] + [f"SWARMEX-MINER-{i}" for i in range(1, 6)]
        for sym in ship_symbols[1:]:
            await _clone_ship_for_agent(
                m4_db,
                source_ship_symbol=base_ship,
                new_ship_symbol=sym,
                agent_symbol="SWARMEX",
            )
        for sym in ship_symbols:
            await _configure_ship(
                m4_db,
                sym,
                waypoint_symbol=asteroid_sym,
                system_symbol=sys_sym,
                wp_type=WaypointType.ASTEROID,
                x=20,
                y=20,
                status=ShipNavStatus.IN_ORBIT,
                mount_symbols=[
                    ShipMountSymbol.MOUNT_SURVEYOR_I,
                    ShipMountSymbol.MOUNT_MINING_LASER_I,
                ],
                cargo_items=[],
                cargo_capacity=60,
            )

        # Create a signed survey with base_ship, then pin uses_remaining = 3
        s_resp = client.post(f"/v2/my/ships/{base_ship}/survey", headers=hdr)
        assert s_resp.status_code == 201, s_resp.text
        survey = s_resp.json()["data"]["surveys"][0]
        clock.advance(s_resp.json()["data"]["cooldown"]["totalSeconds"] + 5)

        await m4_db.query(
            "UPDATE $sid SET uses_remaining = 3, max_extractions = 3;",
            {"sid": record_id("survey", survey["signature"])},
        )

    # Fire 6 concurrent HTTP requests over ASGITransport against the same 3-use survey
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as async_client:
        responses = await asyncio.gather(
            *(
                async_client.post(
                    f"/v2/my/ships/{sym}/extract/survey",
                    headers=hdr,
                    json=survey,
                )
                for sym in ship_symbols
            )
        )

    succeeded = [r for r in responses if r.status_code == 201]
    failed = [r for r in responses if r.status_code != 201]

    assert len(succeeded) == 3, [(r.status_code, r.text) for r in responses]
    assert len(failed) == 3, [(r.status_code, r.text) for r in responses]

    for r in succeeded:
        body = r.json()
        assert _collect_null_paths(body) == []
        assert "yield" in body["data"]["extraction"]
        assert "yield_" not in body["data"]["extraction"]

    for r in failed:
        assert r.status_code == 409
        err = r.json()["error"]
        assert err["code"] == int(ErrorCode.CONCURRENCY_CONFLICT)
        assert err["data"]["reason"] == "SURVEY_EXHAUSTED"

    stored_survey = await SurveyRepository(m4_db).get_survey(survey["signature"])
    assert stored_survey is not None
    assert stored_survey.uses_remaining == 0

    # A subsequent non-contended extraction on the exhausted survey must fail with 409 SURVEY_EXHAUSTED
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as async_client:
        exhausted_resp = await async_client.post(
            f"/v2/my/ships/{failed[0].request.url.path.split('/')[-3]}/extract/survey",
            headers=hdr,
            json=survey,
        )
    assert exhausted_resp.status_code == 409, exhausted_resp.text
    assert exhausted_resp.json()["error"]["code"] == int(ErrorCode.CONCURRENCY_CONFLICT)
    assert exhausted_resp.json()["error"]["data"]["reason"] == "SURVEY_EXHAUSTED"


# ---------------------------------------------------------------------------
# 5. Scan endpoints in DOCKED & IN_ORBIT: UNCHARTED traits, stealth, lazy arrival
# ---------------------------------------------------------------------------


async def test_m4_scan_docked_orbit_uncharted_stealth_and_lazy_arrival(
    m4_settings: AppSettings,
    m4_db: AsyncSurreal,
) -> None:
    clock = _MutableClock(datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC))
    app = create_app(m4_settings, db=m4_db)

    with TestClient(app) as client:
        _install_clock(app, clock)
        hdr_scanner, reg_scanner = await _register_agent(
            client, m4_db, m4_settings, account_id="acc-scan-a", symbol="SCANNER"
        )
        _, reg_other = await _register_agent(
            client, m4_db, m4_settings, account_id="acc-scan-b", symbol="TARGETS"
        )

        scanner_ship = reg_scanner["ships"][0]["symbol"]
        sys_sym = reg_scanner["ships"][0]["nav"]["systemSymbol"]

        # Create origin waypoint, an UNCHARTED waypoint with real traits, and a distant waypoint
        origin_wp = await _ensure_waypoint_of_type(
            m4_db,
            sys_sym,
            WaypointType.PLANET,
            symbol_suffix="M4ORIG",
            x=0,
            y=0,
            traits=[
                {
                    "symbol": WaypointTraitSymbol.MARKETPLACE.value,
                    "name": "Marketplace",
                    "description": "Local trade hub.",
                }
            ],
            charted=True,
        )
        uncharted_wp = await _ensure_waypoint_of_type(
            m4_db,
            sys_sym,
            WaypointType.MOON,
            symbol_suffix="M4UNCH",
            x=10,
            y=0,
            traits=[
                {
                    "symbol": WaypointTraitSymbol.RARE_METAL_DEPOSITS.value,
                    "name": "Rare Metal Deposits",
                    "description": "Hidden rare metals.",
                }
            ],
            charted=False,
        )
        far_wp = await _ensure_waypoint_of_type(
            m4_db,
            sys_sym,
            WaypointType.ASTEROID,
            symbol_suffix="M4FAR",
            x=75,
            y=0,
            traits=[],
            charted=True,
        )

        # Place scanner DOCKED at origin with Sensor Array II
        await _configure_ship(
            m4_db,
            scanner_ship,
            waypoint_symbol=origin_wp,
            system_symbol=sys_sym,
            wp_type=WaypointType.PLANET,
            x=0,
            y=0,
            status=ShipNavStatus.DOCKED,
            mount_symbols=[ShipMountSymbol.MOUNT_SENSOR_ARRAY_II],
        )

        # A) scan/systems while DOCKED
        sys_scan_resp = client.post(f"/v2/my/ships/{scanner_ship}/scan/systems", headers=hdr_scanner)
        assert sys_scan_resp.status_code == 201, sys_scan_resp.text
        sys_scan_body = sys_scan_resp.json()
        assert _collect_null_paths(sys_scan_body) == []
        scanned_systems = sys_scan_body["data"]["systems"]
        assert any(s["symbol"] == sys_sym and s["distance"] == 0 for s in scanned_systems)

        # Active cooldown rejects another scan with 409 COOLDOWN_CONFLICT
        cd_resp = client.post(f"/v2/my/ships/{scanner_ship}/scan/waypoints", headers=hdr_scanner)
        assert cd_resp.status_code == 409, cd_resp.text
        assert cd_resp.json()["error"]["code"] == int(ErrorCode.COOLDOWN_CONFLICT)

        # Advance past cooldown
        clock.advance(sys_scan_body["data"]["cooldown"]["totalSeconds"] + 5)

        # B) scan/waypoints while DOCKED exposes real traits on UNCHARTED waypoint without mutating DB
        wp_scan_resp = client.post(
            f"/v2/my/ships/{scanner_ship}/scan/waypoints",
            headers=hdr_scanner,
        )
        assert wp_scan_resp.status_code == 201, wp_scan_resp.text
        wp_scan_body = wp_scan_resp.json()
        assert _collect_null_paths(wp_scan_body) == []
        scanned_unch = next(
            w for w in wp_scan_body["data"]["waypoints"] if w["symbol"] == uncharted_wp
        )
        assert [t["symbol"] for t in scanned_unch["traits"]] == [
            WaypointTraitSymbol.RARE_METAL_DEPOSITS.value
        ]
        assert "chart" not in scanned_unch

        # Standard GET waypoint still masks uncharted waypoint with UNCHARTED trait
        get_wp_resp = client.get(
            f"/v2/systems/{sys_sym}/waypoints/{uncharted_wp}",
            headers=hdr_scanner,
        )
        assert get_wp_resp.status_code == 200, get_wp_resp.text
        assert [t["symbol"] for t in get_wp_resp.json()["data"]["traits"]] == [
            WaypointTraitSymbol.UNCHARTED.value
        ]

        # C) Prepare 3 target ships for scan/ships:
        #    1. visible_ship: IN_ORBIT at uncharted_wp (distance 10, CRUISE) -> detected
        #    2. stealth_ship: IN_ORBIT at far_wp (distance 75, STEALTH) -> NOT detected
        #    3. lazy_ship: IN_TRANSIT with arrival <= now arriving at uncharted_wp -> detected as IN_ORBIT
        visible_ship = reg_other["ships"][0]["symbol"]
        stealth_ship = "TARGETS-STEALTH"
        lazy_ship = "TARGETS-LAZY"
        await _clone_ship_for_agent(
            m4_db,
            source_ship_symbol=visible_ship,
            new_ship_symbol=stealth_ship,
            agent_symbol="TARGETS",
        )
        await _clone_ship_for_agent(
            m4_db,
            source_ship_symbol=visible_ship,
            new_ship_symbol=lazy_ship,
            agent_symbol="TARGETS",
        )

        await _configure_ship(
            m4_db,
            visible_ship,
            waypoint_symbol=uncharted_wp,
            system_symbol=sys_sym,
            wp_type=WaypointType.MOON,
            x=10,
            y=0,
            status=ShipNavStatus.IN_ORBIT,
            flight_mode=ShipNavFlightMode.CRUISE,
        )
        await _configure_ship(
            m4_db,
            stealth_ship,
            waypoint_symbol=far_wp,
            system_symbol=sys_sym,
            wp_type=WaypointType.ASTEROID,
            x=75,
            y=0,
            status=ShipNavStatus.IN_ORBIT,
            flight_mode=ShipNavFlightMode.STEALTH,
        )

        # Put lazy_ship IN_TRANSIT from far_wp to uncharted_wp with arrival 5 seconds BEFORE current clock
        clock.advance(wp_scan_body["data"]["cooldown"]["totalSeconds"] + 5)
        now = clock()
        lazy_nav = ShipNav(
            systemSymbol=sys_sym,
            waypointSymbol=uncharted_wp,
            route=ShipNavRoute(
                origin=ShipNavRouteWaypoint(
                    symbol=far_wp,
                    type=WaypointType.ASTEROID,
                    systemSymbol=sys_sym,
                    x=75,
                    y=0,
                ),
                destination=ShipNavRouteWaypoint(
                    symbol=uncharted_wp,
                    type=WaypointType.MOON,
                    systemSymbol=sys_sym,
                    x=10,
                    y=0,
                ),
                departureTime=now - timedelta(seconds=60),
                arrival=now - timedelta(seconds=5),
            ),
            status=ShipNavStatus.IN_TRANSIT,
            flightMode=ShipNavFlightMode.CRUISE,
        )
        await m4_db.query(
            "UPDATE $sid SET nav = $nav;",
            {"sid": record_id("ship", lazy_ship), "nav": lazy_nav.model_dump(mode="json")},
        )

        # Move scanner to IN_ORBIT and scan/ships
        orbit_resp = client.post(f"/v2/my/ships/{scanner_ship}/orbit", headers=hdr_scanner)
        assert orbit_resp.status_code == 200, orbit_resp.text

        ship_scan_resp = client.post(
            f"/v2/my/ships/{scanner_ship}/scan/ships",
            headers=hdr_scanner,
        )
        assert ship_scan_resp.status_code == 201, ship_scan_resp.text
        ship_scan_body = ship_scan_resp.json()
        assert _collect_null_paths(ship_scan_body) == []

        by_symbol = {s["symbol"]: s for s in ship_scan_body["data"]["ships"]}
        assert visible_ship in by_symbol
        assert stealth_ship not in by_symbol
        assert lazy_ship in by_symbol
        assert by_symbol[lazy_ship]["nav"]["status"] == ShipNavStatus.IN_ORBIT.value
        assert by_symbol[lazy_ship]["nav"]["waypointSymbol"] == uncharted_wp

        # Verify lazy_ship DB record was NOT mutated by scanning
        raw_lazy = await m4_db.query(
            "SELECT nav.status AS status FROM $sid;",
            {"sid": record_id("ship", lazy_ship)},
        )
        raw_rows = raw_lazy[0] if isinstance(raw_lazy, list) and raw_lazy else []
        if isinstance(raw_rows, dict) and "result" in raw_rows:
            raw_rows = raw_rows["result"]
        assert raw_rows[0]["status"] == ShipNavStatus.IN_TRANSIT.value

        # D) IN_TRANSIT scanner ship is rejected with 400 SHIP_IN_TRANSIT
        clock.advance(ship_scan_body["data"]["cooldown"]["totalSeconds"] + 5)
        now = clock()
        scanner_transit_nav = ShipNav(
            systemSymbol=sys_sym,
            waypointSymbol=uncharted_wp,
            route=ShipNavRoute(
                origin=ShipNavRouteWaypoint(
                    symbol=origin_wp,
                    type=WaypointType.PLANET,
                    systemSymbol=sys_sym,
                    x=0,
                    y=0,
                ),
                destination=ShipNavRouteWaypoint(
                    symbol=uncharted_wp,
                    type=WaypointType.MOON,
                    systemSymbol=sys_sym,
                    x=10,
                    y=0,
                ),
                departureTime=now,
                arrival=now + timedelta(seconds=120),
            ),
            status=ShipNavStatus.IN_TRANSIT,
            flightMode=ShipNavFlightMode.CRUISE,
        )
        await m4_db.query(
            "UPDATE $sid SET nav = $nav;",
            {
                "sid": record_id("ship", scanner_ship),
                "nav": scanner_transit_nav.model_dump(mode="json"),
            },
        )
        transit_resp = client.post(
            f"/v2/my/ships/{scanner_ship}/scan/systems",
            headers=hdr_scanner,
        )
        assert transit_resp.status_code == 400, transit_resp.text
        assert transit_resp.json()["error"]["code"] == int(ErrorCode.SHIP_IN_TRANSIT)


# ---------------------------------------------------------------------------
# 6. Atomic chart + concurrent double-chart rejection + leaderboard chart_count
# ---------------------------------------------------------------------------


async def test_m4_atomic_chart_and_leaderboard_chart_count(
    m4_settings: AppSettings,
    m4_db: AsyncSurreal,
) -> None:
    clock = _MutableClock(datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC))
    app = create_app(m4_settings, db=m4_db)

    with TestClient(app) as client:
        _install_clock(app, clock)
        hdr, reg = await _register_agent(
            client, m4_db, m4_settings, account_id="acc-chart", symbol="CHARTPRO"
        )
        starting_credits = reg["agent"]["credits"]
        base_ship = reg["ships"][0]["symbol"]
        sys_sym = reg["ships"][0]["nav"]["systemSymbol"]

        uncharted_wp = await _ensure_waypoint_of_type(
            m4_db,
            sys_sym,
            WaypointType.MOON,
            symbol_suffix="M4CHRT",
            x=30,
            y=30,
            traits=[
                {
                    "symbol": WaypointTraitSymbol.UNCHARTED.value,
                    "name": "Uncharted",
                    "description": "Not yet charted.",
                },
                {
                    "symbol": WaypointTraitSymbol.MINERAL_DEPOSITS.value,
                    "name": "Mineral Deposits",
                    "description": "Rich minerals.",
                },
            ],
            charted=False,
        )

        ship_symbols = [base_ship] + [f"CHARTPRO-SCOUT-{i}" for i in range(1, 4)]
        for sym in ship_symbols[1:]:
            await _clone_ship_for_agent(
                m4_db,
                source_ship_symbol=base_ship,
                new_ship_symbol=sym,
                agent_symbol="CHARTPRO",
            )
        for sym in ship_symbols:
            await _configure_ship(
                m4_db,
                sym,
                waypoint_symbol=uncharted_wp,
                system_symbol=sys_sym,
                wp_type=WaypointType.MOON,
                x=30,
                y=30,
                status=ShipNavStatus.IN_ORBIT,
            )

    # Race 4 ships on the same uncharted waypoint
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as async_client:
        responses = await asyncio.gather(
            *(
                async_client.post(f"/v2/my/ships/{sym}/chart", headers=hdr)
                for sym in ship_symbols
            )
        )

    succeeded = [r for r in responses if r.status_code == 201]
    failed = [r for r in responses if r.status_code != 201]

    assert len(succeeded) == 1, [(r.status_code, r.text) for r in responses]
    assert len(failed) == 3, [(r.status_code, r.text) for r in responses]

    win_body = succeeded[0].json()
    assert _collect_null_paths(win_body) == []
    win_data = win_body["data"]
    assert win_data["chart"]["waypointSymbol"] == uncharted_wp
    assert win_data["chart"]["submittedBy"] == "CHARTPRO"
    assert win_data["waypoint"]["symbol"] == uncharted_wp
    assert win_data["waypoint"]["chart"]["submittedBy"] == "CHARTPRO"
    trait_symbols = [t["symbol"] for t in win_data["waypoint"]["traits"]]
    assert WaypointTraitSymbol.UNCHARTED.value not in trait_symbols
    assert WaypointTraitSymbol.MINERAL_DEPOSITS.value in trait_symbols
    reward = win_data["transaction"]["totalPrice"]
    assert reward > 0

    for r in failed:
        assert r.status_code == 400
        assert r.json()["error"]["code"] == int(ErrorCode.WAYPOINT_CHARTED)

    # Verify agent credits and GET /v2/ leaderboard mostSubmittedCharts
    with TestClient(app) as client:
        agent_resp = client.get("/v2/my/agent", headers=hdr)
        assert agent_resp.status_code == 200, agent_resp.text
        assert agent_resp.json()["data"]["credits"] == starting_credits + reward

        status_resp = client.get("/v2/")
        assert status_resp.status_code == 200, status_resp.text
        status_body = status_resp.json()
        charts_lb = status_body["leaderboards"]["mostSubmittedCharts"]
        entry = next((e for e in charts_lb if e["agentSymbol"] == "CHARTPRO"), None)
        assert entry is not None, f"CHARTPRO not found in mostSubmittedCharts: {charts_lb}"
        assert entry["chartCount"] == 1
