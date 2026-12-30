"""Unit tests for forktraders_tui core: ProfileStore, EventBus, SpaceTradersClient, SocketIOClient."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import httpx
import pytest

from forktraders_tui.client import ApiError, SocketIOClient, SpaceTradersClient
from forktraders_tui.config import DEFAULT_BASE_URL, ProfileStore, TuiProfile
from forktraders_tui.events import (
    AgentUpdated,
    ApiErrorEvent,
    ContractUpdated,
    CooldownReady,
    EventBus,
    LogMessage,
    MarketUpdated,
    ProcedureStateChanged,
    ShipArrived,
    ShipUpdated,
    ShipyardUpdated,
    SocketDeparture,
)

# ---------------------------------------------------------------------------
# ProfileStore & TuiProfile
# ---------------------------------------------------------------------------


def test_profile_store_defaults_and_save_reload(tmp_path: Path) -> None:
    profile_path = tmp_path / "nested" / "profile.json"
    store = ProfileStore(profile_path, env={})

    initial = store.load()
    assert initial.base_url == DEFAULT_BASE_URL
    assert initial.token == ""
    assert initial.is_configured is False

    saved = TuiProfile(
        base_url="http://127.0.0.1:8080/",
        token="agent-jwt-123",
        agent_symbol="COSMIC-1",
    )
    store.save(saved)
    assert profile_path.is_file()

    reloaded = store.load()
    assert reloaded.base_url == "http://127.0.0.1:8080"
    assert reloaded.token == "agent-jwt-123"
    assert reloaded.agent_symbol == "COSMIC-1"
    assert reloaded.is_configured is True

    store.clear()
    assert not profile_path.exists()


def test_profile_store_env_overrides_disk(tmp_path: Path) -> None:
    profile_path = tmp_path / "profile.json"
    ProfileStore(profile_path, env={}).save(
        TuiProfile(base_url="http://disk:8080", token="disk-token", agent_symbol="DISK")
    )

    store = ProfileStore(
        profile_path,
        env={"FT_URL": "https://api.example.com/", "FT_TOKEN": "env-token"},
    )
    loaded = store.load()
    assert loaded.base_url == "https://api.example.com"
    assert loaded.token == "env-token"
    assert loaded.agent_symbol == "DISK"


def test_profile_store_handles_corrupt_json(tmp_path: Path) -> None:
    profile_path = tmp_path / "profile.json"
    profile_path.write_text("{not valid json", encoding="utf-8")

    loaded = ProfileStore(profile_path, env={}).load()
    assert loaded.base_url == DEFAULT_BASE_URL
    assert loaded.token == ""


# ---------------------------------------------------------------------------
# EventBus & Events
# ---------------------------------------------------------------------------


def test_all_event_dataclasses_are_frozen() -> None:
    events = [
        ShipArrived(ship_symbol="S-1", waypoint_symbol="X1-A1"),
        CooldownReady(ship_symbol="S-1"),
        ShipUpdated(ship_symbol="S-1", ship={"symbol": "S-1"}),
        AgentUpdated(agent={"symbol": "AGENT"}),
        MarketUpdated(system_symbol="X1", waypoint_symbol="X1-A1", market={}),
        ShipyardUpdated(system_symbol="X1", waypoint_symbol="X1-A1", shipyard={}),
        ContractUpdated(contract_id="c1", contract={"id": "c1"}),
        SocketDeparture(system_symbol="X1", payload={"shipSymbol": "S-1"}),
        ApiErrorEvent(message="boom", status_code=400, code=4000),
        ProcedureStateChanged(
            ship_symbol="S-1",
            procedure_name="miner",
            state_label="MINING",
            active=True,
        ),
        LogMessage(message="hello", level="INFO", source="TEST"),
    ]
    for ev in events:
        with pytest.raises(FrozenInstanceError):
            ev.timestamp = ev.timestamp  # type: ignore[misc]


async def test_event_bus_typed_wildcard_unsubscribe_and_isolation() -> None:
    bus = EventBus()
    received_arrivals: list[ShipArrived] = []
    received_all: list[Any] = []
    sync_calls: list[str] = []

    async def on_arrived(ev: ShipArrived) -> None:
        received_arrivals.append(ev)

    def on_arrived_sync(ev: ShipArrived) -> None:
        sync_calls.append(ev.ship_symbol)

    async def failing_handler(_ev: ShipArrived) -> None:
        raise RuntimeError("handler boom")

    async def on_any(ev: Any) -> None:
        received_all.append(ev)

    unsub_arrived = bus.subscribe(ShipArrived, on_arrived)
    bus.subscribe(ShipArrived, failing_handler)
    bus.subscribe(ShipArrived, on_arrived_sync)
    bus.subscribe_all(on_any)

    ev1 = ShipArrived(ship_symbol="SHIP-1", waypoint_symbol="X1-A1")
    ev2 = CooldownReady(ship_symbol="SHIP-1")
    await bus.publish(ev1)
    await bus.publish(ev2)

    assert received_arrivals == [ev1]
    assert sync_calls == ["SHIP-1"]
    assert received_all == [ev1, ev2]

    unsub_arrived()
    await bus.publish(ShipArrived(ship_symbol="SHIP-2", waypoint_symbol="X1-A2"))
    assert len(received_arrivals) == 1
    assert sync_calls == ["SHIP-1", "SHIP-2"]
    assert len(received_all) == 3


# ---------------------------------------------------------------------------
# SpaceTradersClient with httpx.MockTransport
# ---------------------------------------------------------------------------


def _make_mock_client(
    routes: dict[tuple[str, str], tuple[int, Any]],
    *,
    token: str = "test-token",
    base_url: str = "http://mock.local",
) -> tuple[SpaceTradersClient, list[httpx.Request]]:
    recorded: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded.append(request)
        key = (request.method, request.url.path)
        if key not in routes:
            return httpx.Response(
                404,
                json={"error": {"message": f"No mock route for {key}", "code": 404}},
            )
        status, body = routes[key]
        if isinstance(body, (dict, list)):
            return httpx.Response(status, json=body)
        return httpx.Response(status, text=str(body))

    client = SpaceTradersClient(
        base_url=base_url,
        token=token,
        transport=httpx.MockTransport(handler),
    )
    return client, recorded


async def test_client_auth_header_and_v2_base_url_normalization() -> None:
    client, recorded = _make_mock_client(
        {
            ("GET", "/v2/"): (200, {"status": "online", "version": "v2.3.0"}),
            ("GET", "/v2/my/agent"): (200, {"data": {"symbol": "TESTER", "credits": 150000}}),
        },
        base_url="http://mock.local/v2/",
        token="tok-1",
    )
    async with client:
        status = await client.get_status()
        assert status["status"] == "online"

        agent = await client.get_my_agent()
        assert agent["symbol"] == "TESTER"
        assert recorded[1].headers["Authorization"] == "Bearer tok-1"

        client.set_token("tok-2")
        await client.get_my_agent()
        assert recorded[2].headers["Authorization"] == "Bearer tok-2"


async def test_client_api_error_parsing() -> None:
    client, _ = _make_mock_client(
        {
            ("POST", "/v2/my/ships/S-1/orbit"): (
                400,
                {
                    "error": {
                        "message": "Ship is in transit",
                        "code": 4214,
                        "data": {"shipSymbol": "S-1"},
                    }
                },
            ),
            ("GET", "/v2/my/agent"): (502, "Bad Gateway"),
        }
    )
    async with client:
        with pytest.raises(ApiError) as exc_info:
            await client.orbit("S-1")
        err = exc_info.value
        assert err.status_code == 400
        assert err.code == 4214
        assert err.message == "Ship is in transit"
        assert err.data == {"shipSymbol": "S-1"}
        assert "4214" in str(err)

        with pytest.raises(ApiError) as exc_info2:
            await client.get_my_agent()
        assert exc_info2.value.status_code == 502
        assert exc_info2.value.code is None
        assert "Bad Gateway" in exc_info2.value.message


async def test_client_pagination_auto_and_explicit() -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        calls.append((request.url.path, params))
        page = int(params.get("page", "1"))
        if page == 1:
            return httpx.Response(
                200,
                json={
                    "data": [{"symbol": "S-1"}, {"symbol": "S-2"}],
                    "meta": {"total": 3, "page": 1, "limit": 2},
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [{"symbol": "S-3"}],
                "meta": {"total": 3, "page": 2, "limit": 2},
            },
        )

    async with SpaceTradersClient(
        "http://mock.local",
        "tok",
        transport=httpx.MockTransport(handler),
    ) as client:
        all_ships = await client.get_my_ships(limit=2)
        assert [s["symbol"] for s in all_ships] == ["S-1", "S-2", "S-3"]
        assert len(calls) == 2

        calls.clear()
        page_one = await client.get_my_ships(page=1, limit=2)
        assert [s["symbol"] for s in page_one] == ["S-1", "S-2"]
        assert len(calls) == 1


async def test_client_all_spacetraders_endpoints() -> None:
    recorded: list[tuple[str, str, dict[str, Any] | None, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        recorded.append(
            (
                request.method,
                request.url.path,
                body,
                request.headers.get("Authorization"),
            )
        )
        if request.url.path == "/v2/":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path in ("/v2/my/ships", "/v2/my/contracts", "/v2/systems/X1/waypoints"):
            if request.method == "GET":
                return httpx.Response(200, json={"data": [{"ok": True}], "meta": {"total": 1}})
        return httpx.Response(200, json={"data": {"ok": True}})

    async with SpaceTradersClient(
        "http://mock.local",
        "agent-tok",
        transport=httpx.MockTransport(handler),
    ) as client:
        assert (await client.get_status()) == {"status": "ok"}
        await client.register_agent("NEO", "COSMIC", account_token="acct-tok")
        await client.get_my_agent()
        assert await client.get_my_ships() == [{"ok": True}]
        await client.get_ship("S-1")
        await client.orbit("S-1")
        await client.dock("S-1")
        await client.navigate("S-1", "X1-A1")
        await client.warp("S-1", "X2-B1")
        await client.jump("S-1", "X2-G1")
        await client.patch_nav("S-1", "BURN")
        await client.extract("S-1")
        await client.survey("S-1")
        await client.extract_survey("S-1", {"signature": "sig-1", "symbol": "X1-A1"})
        await client.siphon("S-1")
        await client.refine("S-1", "IRON")
        await client.chart("S-1")
        await client.scan_systems("S-1")
        await client.scan_waypoints("S-1")
        await client.scan_ships("S-1")
        await client.refuel("S-1")
        await client.refuel("S-1", units=50, from_cargo=True)
        await client.purchase("S-1", "FUEL", 10)
        await client.sell("S-1", "IRON_ORE", 5)
        await client.jettison("S-1", "ICE_WATER", 2)
        await client.transfer("S-1", "IRON_ORE", 4, "S-2")
        await client.get_system("X1")
        assert await client.get_waypoints("X1", waypoint_type="PLANET", traits=["MARKETPLACE"]) == [
            {"ok": True}
        ]
        await client.get_market("X1", "X1-A1")
        await client.get_shipyard("X1", "X1-A1")
        await client.get_jump_gate("X1", "X1-G1")
        await client.get_construction("X1", "X1-G1")
        await client.supply_construction("X1", "X1-G1", "S-1", "FAB_MATS", 20)
        assert await client.get_contracts() == [{"ok": True}]
        await client.negotiate_contract("S-1")
        await client.accept_contract("c-1")
        await client.deliver_contract("c-1", "S-1", "IRON_ORE", 10)
        await client.fulfill_contract("c-1")
        await client.purchase_ship("SHIP_MINING_DRONE", "X1-A1")
        await client.get_repair("S-1")
        await client.repair_ship("S-1")
        await client.get_scrap("S-1")
        await client.scrap_ship("S-1")
        await client.install_module("S-1", "MODULE_CARGO_HOLD_I")
        await client.remove_module("S-1", "MODULE_CARGO_HOLD_I")
        await client.install_mount("S-1", "MOUNT_MINING_LASER_I")
        await client.remove_mount("S-1", "MOUNT_MINING_LASER_I")

    expected = [
        ("GET", "/v2/", None, "Bearer agent-tok"),
        ("POST", "/v2/register", {"symbol": "NEO", "faction": "COSMIC"}, "Bearer acct-tok"),
        ("GET", "/v2/my/agent", None, "Bearer agent-tok"),
        ("GET", "/v2/my/ships", None, "Bearer agent-tok"),
        ("GET", "/v2/my/ships/S-1", None, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/orbit", None, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/dock", None, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/navigate", {"waypointSymbol": "X1-A1"}, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/warp", {"waypointSymbol": "X2-B1"}, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/jump", {"waypointSymbol": "X2-G1"}, "Bearer agent-tok"),
        ("PATCH", "/v2/my/ships/S-1/nav", {"flightMode": "BURN"}, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/extract", None, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/survey", None, "Bearer agent-tok"),
        (
            "POST",
            "/v2/my/ships/S-1/extract/survey",
            {"signature": "sig-1", "symbol": "X1-A1"},
            "Bearer agent-tok",
        ),
        ("POST", "/v2/my/ships/S-1/siphon", None, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/refine", {"produce": "IRON"}, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/chart", None, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/scan/systems", None, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/scan/waypoints", None, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/scan/ships", None, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/refuel", None, "Bearer agent-tok"),
        (
            "POST",
            "/v2/my/ships/S-1/refuel",
            {"units": 50, "fromCargo": True},
            "Bearer agent-tok",
        ),
        (
            "POST",
            "/v2/my/ships/S-1/purchase",
            {"symbol": "FUEL", "units": 10},
            "Bearer agent-tok",
        ),
        (
            "POST",
            "/v2/my/ships/S-1/sell",
            {"symbol": "IRON_ORE", "units": 5},
            "Bearer agent-tok",
        ),
        (
            "POST",
            "/v2/my/ships/S-1/jettison",
            {"symbol": "ICE_WATER", "units": 2},
            "Bearer agent-tok",
        ),
        (
            "POST",
            "/v2/my/ships/S-1/transfer",
            {"tradeSymbol": "IRON_ORE", "units": 4, "shipSymbol": "S-2"},
            "Bearer agent-tok",
        ),
        ("GET", "/v2/systems/X1", None, "Bearer agent-tok"),
        ("GET", "/v2/systems/X1/waypoints", None, "Bearer agent-tok"),
        ("GET", "/v2/systems/X1/waypoints/X1-A1/market", None, "Bearer agent-tok"),
        ("GET", "/v2/systems/X1/waypoints/X1-A1/shipyard", None, "Bearer agent-tok"),
        ("GET", "/v2/systems/X1/waypoints/X1-G1/jump-gate", None, "Bearer agent-tok"),
        ("GET", "/v2/systems/X1/waypoints/X1-G1/construction", None, "Bearer agent-tok"),
        (
            "POST",
            "/v2/systems/X1/waypoints/X1-G1/construction/supply",
            {"shipSymbol": "S-1", "tradeSymbol": "FAB_MATS", "units": 20},
            "Bearer agent-tok",
        ),
        ("GET", "/v2/my/contracts", None, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/negotiate/contract", None, "Bearer agent-tok"),
        ("POST", "/v2/my/contracts/c-1/accept", None, "Bearer agent-tok"),
        (
            "POST",
            "/v2/my/contracts/c-1/deliver",
            {"shipSymbol": "S-1", "tradeSymbol": "IRON_ORE", "units": 10},
            "Bearer agent-tok",
        ),
        ("POST", "/v2/my/contracts/c-1/fulfill", None, "Bearer agent-tok"),
        (
            "POST",
            "/v2/my/ships",
            {"shipType": "SHIP_MINING_DRONE", "waypointSymbol": "X1-A1"},
            "Bearer agent-tok",
        ),
        ("GET", "/v2/my/ships/S-1/repair", None, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/repair", None, "Bearer agent-tok"),
        ("GET", "/v2/my/ships/S-1/scrap", None, "Bearer agent-tok"),
        ("POST", "/v2/my/ships/S-1/scrap", None, "Bearer agent-tok"),
        (
            "POST",
            "/v2/my/ships/S-1/modules/install",
            {"symbol": "MODULE_CARGO_HOLD_I"},
            "Bearer agent-tok",
        ),
        (
            "POST",
            "/v2/my/ships/S-1/modules/remove",
            {"symbol": "MODULE_CARGO_HOLD_I"},
            "Bearer agent-tok",
        ),
        (
            "POST",
            "/v2/my/ships/S-1/mounts/install",
            {"symbol": "MOUNT_MINING_LASER_I"},
            "Bearer agent-tok",
        ),
        (
            "POST",
            "/v2/my/ships/S-1/mounts/remove",
            {"symbol": "MOUNT_MINING_LASER_I"},
            "Bearer agent-tok",
        ),
    ]
    assert recorded == expected


# ---------------------------------------------------------------------------
# SocketIOClient
# ---------------------------------------------------------------------------


class _FakeAsyncSIO:
    def __init__(self) -> None:
        self.connected = False
        self.handlers: dict[str, Any] = {}
        self.connect_calls: list[dict[str, Any]] = []
        self.emitted: list[tuple[str, Any]] = []
        self.disconnect_count = 0

    def event(self, fn: Any) -> Any:
        self.handlers[fn.__name__] = fn
        return fn

    def on(self, event_name: str) -> Any:
        def decorator(fn: Any) -> Any:
            self.handlers[event_name] = fn
            return fn

        return decorator

    async def connect(self, url: str, **kwargs: Any) -> None:
        self.connect_calls.append({"url": url, **kwargs})
        self.connected = True
        if "connect" in self.handlers:
            await self.handlers["connect"]()

    async def disconnect(self) -> None:
        self.disconnect_count += 1
        self.connected = False
        if "disconnect" in self.handlers:
            await self.handlers["disconnect"]()

    async def emit(self, event: str, data: Any) -> None:
        self.emitted.append((event, data))


async def test_socketio_client_connect_subscribe_and_departure_events() -> None:
    bus = EventBus()
    departures: list[SocketDeparture] = []
    logs: list[LogMessage] = []
    bus.subscribe(SocketDeparture, departures.append)
    bus.subscribe(LogMessage, logs.append)

    fake_sio = _FakeAsyncSIO()
    sio_client = SocketIOClient(
        "http://localhost:8080/v2",
        "agent-jwt",
        bus,
        sio=fake_sio,  # type: ignore[arg-type]
    )

    # Pre-subscribe before connect -> should auto-subscribe on connect
    await sio_client.subscribe_system("x1-df55")
    assert sio_client.subscribed_systems == frozenset({"X1-DF55"})
    assert fake_sio.emitted == []

    await sio_client.connect()
    assert sio_client.connected is True
    assert fake_sio.connect_calls == [
        {
            "url": "http://localhost:8080",
            "socketio_path": "/v2/my/socket.io",
            "auth": {"token": "agent-jwt"},
            "headers": {"Authorization": "Bearer agent-jwt"},
        }
    ]
    assert fake_sio.emitted == [
        ("subscribe", {"action": "subscribe", "systemSymbol": "X1-DF55"}),
    ]

    # Sync systems: keep X1-DF55, add X1-AB12
    await sio_client.sync_systems(["X1-DF55", "x1-ab12"])
    assert sio_client.subscribed_systems == frozenset({"X1-DF55", "X1-AB12"})
    assert ("subscribe", {"action": "subscribe", "systemSymbol": "X1-AB12"}) in fake_sio.emitted

    # Unsubscribe one system
    await sio_client.unsubscribe_system("X1-DF55")
    assert sio_client.subscribed_systems == frozenset({"X1-AB12"})
    assert ("unsubscribe", {"action": "unsubscribe", "systemSymbol": "X1-DF55"}) in fake_sio.emitted

    # Receive departure event and an unrelated event
    await fake_sio.handlers["*"]("systems.X1-AB12.departure", {"shipSymbol": "S-1"})
    await fake_sio.handlers["*"]("other.event", {"ignored": True})

    assert len(departures) == 1
    assert departures[0].system_symbol == "X1-AB12"
    assert departures[0].payload == {"shipSymbol": "S-1"}

    await sio_client.disconnect()
    assert sio_client.connected is False
    assert fake_sio.disconnect_count == 1
    assert any("connected" in m.message for m in logs)
    assert any("disconnected" in m.message for m in logs)


def test_sector_radar_fuel_reach_dimming() -> None:
    from forktraders_tui.ui.widgets.sector_radar import (
        _apply_reach_style,
        _is_cruise_reachable,
        render_radar_map,
    )

    # Probe (fuel_capacity == 0) always reachable in cruise
    assert _is_cruise_reachable(500, 0, 0) is True
    # Fuel = 50: dist 40 -> CRUISE ok, dist 80 -> DRIFT only
    assert _is_cruise_reachable(20, 50, 100) is True
    assert _is_cruise_reachable(40, 50, 100) is True
    assert _is_cruise_reachable(80, 50, 100) is False

    assert _apply_reach_style("bold #ffb000", True) == "bold #ffb000"
    assert _apply_reach_style("bold #ffb000", False) == "dim #ffb000"

    waypoints = [
        {"symbol": "X1-A1", "type": "PLANET", "x": 0, "y": 0},
        {"symbol": "X1-C1", "type": "ORBITAL_STATION", "x": 40, "y": 0},
        {"symbol": "X1-D1", "type": "JUMP_GATE", "x": 80, "y": 0},
    ]
    ships = {
        "SHIP-1": {
            "symbol": "SHIP-1",
            "nav": {"waypointSymbol": "X1-A1"},
            "fuel": {"current": 50, "capacity": 100},
        }
    }
    text = render_radar_map(waypoints, ships, selected_ship="SHIP-1", width=42, height=11)
    styles = [str(span.style) for span in text.spans]
    assert any("dim " in s for s in styles)
    assert "#426b5a" not in styles


@pytest.mark.asyncio
async def test_store_apply_surveys_drops_expired_and_deduplicates() -> None:
    from datetime import datetime, timezone
    from unittest.mock import MagicMock

    from forktraders_tui.events import EventBus
    from forktraders_tui.store import StateStore

    now = datetime(2026, 12, 30, 14, 0, 0, tzinfo=timezone.utc)
    store = StateStore(MagicMock(), EventBus(), clock=lambda: now)
    store.surveys["X1-A1"] = [
        {"signature": "expired-1", "symbol": "X1-A1", "expiration": "2026-12-30T13:59:00Z"},
        {"signature": "active-1", "symbol": "X1-A1", "expiration": "2026-12-30T14:10:00Z"},
    ]

    await store._apply_action_result(
        "SHIP-1",
        {
            "surveys": [
                {"signature": "active-1", "symbol": "X1-A1", "expiration": "2026-12-30T14:10:00Z"},
                {"signature": "active-2", "symbol": "X1-A1", "expiration": "2026-12-30T14:15:00Z"},
            ]
        },
    )

    assert [s["signature"] for s in store.surveys["X1-A1"]] == ["active-1", "active-2"]

