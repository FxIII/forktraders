"""Standalone SpaceTraders v2.3.0 HTTP and Socket.IO clients for ForkTraders TUI."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import httpx
import socketio

from forktraders_tui.events import EventBus, LogMessage, SocketDeparture


def _normalize_base_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    if cleaned.endswith("/v2"):
        cleaned = cleaned[:-3]
    return cleaned


class ApiError(Exception):
    """Error raised when a SpaceTraders API call fails or returns an error envelope."""

    def __init__(
        self,
        status_code: int,
        code: int | None,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.data = data

    def __str__(self) -> str:
        if self.code is not None:
            return f"[HTTP {self.status_code} / {self.code}] {self.message}"
        return f"[HTTP {self.status_code}] {self.message}"


class SpaceTradersClient:
    """Async HTTP client wrapping `httpx.AsyncClient` for SpaceTraders v2 endpoints."""

    def __init__(
        self,
        base_url: str,
        token: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = _normalize_base_url(base_url)
        self._token = token.strip()
        headers: dict[str, str] = {"Accept": "application/json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            transport=transport,
            timeout=timeout,
        )

    @property
    def token(self) -> str:
        """Current bearer token configured on the client."""
        return self._token

    def set_token(self, token: str) -> None:
        """Update the bearer token used for subsequent requests."""
        self._token = token.strip()
        if self._token:
            self._client.headers["Authorization"] = f"Bearer {self._token}"
        else:
            self._client.headers.pop("Authorization", None)

    async def aclose(self) -> None:
        """Close the underlying `httpx.AsyncClient`."""
        await self._client.aclose()

    async def __aenter__(self) -> SpaceTradersClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        unwrap_data: bool = True,
    ) -> Any:
        try:
            response = await self._client.request(
                method,
                path,
                params=params,
                json=json,
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise ApiError(0, None, str(exc), None) from exc

        if response.is_error:
            raise self._build_api_error(response)

        if response.status_code == 204 or not response.content:
            return None

        payload = response.json()
        if unwrap_data and isinstance(payload, dict) and "data" in payload:
            return payload["data"]
        return payload

    @staticmethod
    def _build_api_error(response: httpx.Response) -> ApiError:
        status_code = response.status_code
        code: int | None = None
        message = response.reason_phrase or f"HTTP {status_code}"
        data: dict[str, Any] | None = None
        try:
            body = response.json()
            if isinstance(body, dict) and isinstance(body.get("error"), dict):
                err = body["error"]
                raw_code = err.get("code")
                if isinstance(raw_code, int):
                    code = raw_code
                raw_msg = err.get("message")
                if isinstance(raw_msg, str) and raw_msg:
                    message = raw_msg
                raw_data = err.get("data")
                if isinstance(raw_data, dict):
                    data = raw_data
        except ValueError:
            if response.text:
                message = response.text
        return ApiError(status_code=status_code, code=code, message=message, data=data)

    async def _get_paginated(
        self,
        path: str,
        *,
        page: int | None = None,
        limit: int = 20,
        extra_params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if page is not None:
            params: dict[str, Any] = {"page": page, "limit": limit}
            if extra_params:
                params.update(extra_params)
            envelope = await self._request("GET", path, params=params, unwrap_data=False)
            return list(envelope.get("data", [])) if isinstance(envelope, dict) else []

        results: list[dict[str, Any]] = []
        current_page = 1
        while True:
            params = {"page": current_page, "limit": limit}
            if extra_params:
                params.update(extra_params)
            envelope = await self._request("GET", path, params=params, unwrap_data=False)
            if not isinstance(envelope, dict):
                break
            batch = envelope.get("data", [])
            if isinstance(batch, list):
                results.extend(batch)
            meta = envelope.get("meta")
            if not isinstance(meta, dict):
                break
            total = meta.get("total")
            if not isinstance(total, int) or len(results) >= total or not batch:
                break
            current_page += 1
        return results

    # ------------------------------------------------------------------
    # Global & Account / Agent
    # ------------------------------------------------------------------

    async def get_status(self) -> dict[str, Any]:
        """GET /v2/ — server status and metadata."""
        return await self._request("GET", "/v2/", unwrap_data=False)

    async def register_agent(
        self,
        symbol: str,
        faction: str,
        *,
        account_token: str | None = None,
    ) -> dict[str, Any]:
        """POST /v2/register — register a new agent under an account token."""
        headers = {"Authorization": f"Bearer {account_token.strip()}"} if account_token else None
        return await self._request(
            "POST",
            "/v2/register",
            json={"symbol": symbol, "faction": faction},
            headers=headers,
        )

    async def get_my_agent(self) -> dict[str, Any]:
        """GET /v2/my/agent — authenticated agent details."""
        return await self._request("GET", "/v2/my/agent")

    # ------------------------------------------------------------------
    # Fleet: Ships & Navigation
    # ------------------------------------------------------------------

    async def get_my_ships(
        self,
        *,
        page: int | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """GET /v2/my/ships — list ships owned by the agent."""
        return await self._get_paginated("/v2/my/ships", page=page, limit=limit)

    async def get_ship(self, ship_symbol: str) -> dict[str, Any]:
        """GET /v2/my/ships/{shipSymbol} — fetch a single ship."""
        return await self._request("GET", f"/v2/my/ships/{ship_symbol}")

    async def orbit(self, ship_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/orbit."""
        return await self._request("POST", f"/v2/my/ships/{ship_symbol}/orbit")

    async def dock(self, ship_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/dock."""
        return await self._request("POST", f"/v2/my/ships/{ship_symbol}/dock")

    async def navigate(self, ship_symbol: str, waypoint_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/navigate."""
        return await self._request(
            "POST",
            f"/v2/my/ships/{ship_symbol}/navigate",
            json={"waypointSymbol": waypoint_symbol},
        )

    async def warp(self, ship_symbol: str, waypoint_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/warp."""
        return await self._request(
            "POST",
            f"/v2/my/ships/{ship_symbol}/warp",
            json={"waypointSymbol": waypoint_symbol},
        )

    async def jump(self, ship_symbol: str, waypoint_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/jump."""
        return await self._request(
            "POST",
            f"/v2/my/ships/{ship_symbol}/jump",
            json={"waypointSymbol": waypoint_symbol},
        )

    async def patch_nav(self, ship_symbol: str, flight_mode: str) -> dict[str, Any]:
        """PATCH /v2/my/ships/{shipSymbol}/nav."""
        return await self._request(
            "PATCH",
            f"/v2/my/ships/{ship_symbol}/nav",
            json={"flightMode": flight_mode},
        )

    # ------------------------------------------------------------------
    # Fleet: Resources, Exploration & Scanning
    # ------------------------------------------------------------------

    async def extract(self, ship_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/extract."""
        return await self._request("POST", f"/v2/my/ships/{ship_symbol}/extract")

    async def survey(self, ship_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/survey."""
        return await self._request("POST", f"/v2/my/ships/{ship_symbol}/survey")

    async def extract_survey(
        self,
        ship_symbol: str,
        survey: dict[str, Any],
    ) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/extract/survey."""
        return await self._request(
            "POST",
            f"/v2/my/ships/{ship_symbol}/extract/survey",
            json=survey,
        )

    async def siphon(self, ship_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/siphon."""
        return await self._request("POST", f"/v2/my/ships/{ship_symbol}/siphon")

    async def refine(self, ship_symbol: str, produce: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/refine."""
        return await self._request(
            "POST",
            f"/v2/my/ships/{ship_symbol}/refine",
            json={"produce": produce},
        )

    async def chart(self, ship_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/chart."""
        return await self._request("POST", f"/v2/my/ships/{ship_symbol}/chart")

    async def scan_systems(self, ship_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/scan/systems."""
        return await self._request("POST", f"/v2/my/ships/{ship_symbol}/scan/systems")

    async def scan_waypoints(self, ship_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/scan/waypoints."""
        return await self._request("POST", f"/v2/my/ships/{ship_symbol}/scan/waypoints")

    async def scan_ships(self, ship_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/scan/ships."""
        return await self._request("POST", f"/v2/my/ships/{ship_symbol}/scan/ships")

    # ------------------------------------------------------------------
    # Fleet: Fuel & Cargo
    # ------------------------------------------------------------------

    async def refuel(
        self,
        ship_symbol: str,
        *,
        units: int | None = None,
        from_cargo: bool | None = None,
    ) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/refuel."""
        body: dict[str, Any] = {}
        if units is not None:
            body["units"] = units
        if from_cargo is not None:
            body["fromCargo"] = from_cargo
        return await self._request(
            "POST",
            f"/v2/my/ships/{ship_symbol}/refuel",
            json=body if body else None,
        )

    async def purchase(self, ship_symbol: str, symbol: str, units: int) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/purchase."""
        return await self._request(
            "POST",
            f"/v2/my/ships/{ship_symbol}/purchase",
            json={"symbol": symbol, "units": units},
        )

    async def sell(self, ship_symbol: str, symbol: str, units: int) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/sell."""
        return await self._request(
            "POST",
            f"/v2/my/ships/{ship_symbol}/sell",
            json={"symbol": symbol, "units": units},
        )

    async def jettison(self, ship_symbol: str, symbol: str, units: int) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/jettison."""
        return await self._request(
            "POST",
            f"/v2/my/ships/{ship_symbol}/jettison",
            json={"symbol": symbol, "units": units},
        )

    async def transfer(
        self,
        ship_symbol: str,
        trade_symbol: str,
        units: int,
        target_ship_symbol: str,
    ) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/transfer."""
        return await self._request(
            "POST",
            f"/v2/my/ships/{ship_symbol}/transfer",
            json={
                "tradeSymbol": trade_symbol,
                "units": units,
                "shipSymbol": target_ship_symbol,
            },
        )

    # ------------------------------------------------------------------
    # Systems, Waypoints, Markets, Shipyards & Construction
    # ------------------------------------------------------------------

    async def get_system(self, system_symbol: str) -> dict[str, Any]:
        """GET /v2/systems/{systemSymbol}."""
        return await self._request("GET", f"/v2/systems/{system_symbol}")

    async def get_waypoints(
        self,
        system_symbol: str,
        *,
        page: int | None = None,
        limit: int = 20,
        waypoint_type: str | None = None,
        traits: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """GET /v2/systems/{systemSymbol}/waypoints."""
        extra: dict[str, Any] = {}
        if waypoint_type is not None:
            extra["type"] = waypoint_type
        if traits:
            extra["traits"] = traits
        return await self._get_paginated(
            f"/v2/systems/{system_symbol}/waypoints",
            page=page,
            limit=limit,
            extra_params=extra or None,
        )

    async def get_market(self, system_symbol: str, waypoint_symbol: str) -> dict[str, Any]:
        """GET /v2/systems/{systemSymbol}/waypoints/{waypointSymbol}/market."""
        return await self._request(
            "GET",
            f"/v2/systems/{system_symbol}/waypoints/{waypoint_symbol}/market",
        )

    async def get_shipyard(self, system_symbol: str, waypoint_symbol: str) -> dict[str, Any]:
        """GET /v2/systems/{systemSymbol}/waypoints/{waypointSymbol}/shipyard."""
        return await self._request(
            "GET",
            f"/v2/systems/{system_symbol}/waypoints/{waypoint_symbol}/shipyard",
        )

    async def get_jump_gate(self, system_symbol: str, waypoint_symbol: str) -> dict[str, Any]:
        """GET /v2/systems/{systemSymbol}/waypoints/{waypointSymbol}/jump-gate."""
        return await self._request(
            "GET",
            f"/v2/systems/{system_symbol}/waypoints/{waypoint_symbol}/jump-gate",
        )

    async def get_construction(self, system_symbol: str, waypoint_symbol: str) -> dict[str, Any]:
        """GET /v2/systems/{systemSymbol}/waypoints/{waypointSymbol}/construction."""
        return await self._request(
            "GET",
            f"/v2/systems/{system_symbol}/waypoints/{waypoint_symbol}/construction",
        )

    async def supply_construction(
        self,
        system_symbol: str,
        waypoint_symbol: str,
        ship_symbol: str,
        trade_symbol: str,
        units: int,
    ) -> dict[str, Any]:
        """POST /v2/systems/{systemSymbol}/waypoints/{waypointSymbol}/construction/supply."""
        return await self._request(
            "POST",
            f"/v2/systems/{system_symbol}/waypoints/{waypoint_symbol}/construction/supply",
            json={
                "shipSymbol": ship_symbol,
                "tradeSymbol": trade_symbol,
                "units": units,
            },
        )

    # ------------------------------------------------------------------
    # Contracts
    # ------------------------------------------------------------------

    async def get_contracts(
        self,
        *,
        page: int | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """GET /v2/my/contracts."""
        return await self._get_paginated("/v2/my/contracts", page=page, limit=limit)

    async def negotiate_contract(self, ship_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/negotiate/contract."""
        return await self._request("POST", f"/v2/my/ships/{ship_symbol}/negotiate/contract")

    async def accept_contract(self, contract_id: str) -> dict[str, Any]:
        """POST /v2/my/contracts/{contractId}/accept."""
        return await self._request("POST", f"/v2/my/contracts/{contract_id}/accept")

    async def deliver_contract(
        self,
        contract_id: str,
        ship_symbol: str,
        trade_symbol: str,
        units: int,
    ) -> dict[str, Any]:
        """POST /v2/my/contracts/{contractId}/deliver."""
        return await self._request(
            "POST",
            f"/v2/my/contracts/{contract_id}/deliver",
            json={
                "shipSymbol": ship_symbol,
                "tradeSymbol": trade_symbol,
                "units": units,
            },
        )

    async def fulfill_contract(self, contract_id: str) -> dict[str, Any]:
        """POST /v2/my/contracts/{contractId}/fulfill."""
        return await self._request("POST", f"/v2/my/contracts/{contract_id}/fulfill")

    # ------------------------------------------------------------------
    # Shipyard & Ship Modifications
    # ------------------------------------------------------------------

    async def purchase_ship(self, ship_type: str, waypoint_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships."""
        return await self._request(
            "POST",
            "/v2/my/ships",
            json={"shipType": ship_type, "waypointSymbol": waypoint_symbol},
        )

    async def get_repair(self, ship_symbol: str) -> dict[str, Any]:
        """GET /v2/my/ships/{shipSymbol}/repair."""
        return await self._request("GET", f"/v2/my/ships/{ship_symbol}/repair")

    async def repair_ship(self, ship_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/repair."""
        return await self._request("POST", f"/v2/my/ships/{ship_symbol}/repair")

    async def get_scrap(self, ship_symbol: str) -> dict[str, Any]:
        """GET /v2/my/ships/{shipSymbol}/scrap."""
        return await self._request("GET", f"/v2/my/ships/{ship_symbol}/scrap")

    async def scrap_ship(self, ship_symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/scrap."""
        return await self._request("POST", f"/v2/my/ships/{ship_symbol}/scrap")

    async def install_module(self, ship_symbol: str, symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/modules/install."""
        return await self._request(
            "POST",
            f"/v2/my/ships/{ship_symbol}/modules/install",
            json={"symbol": symbol},
        )

    async def remove_module(self, ship_symbol: str, symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/modules/remove."""
        return await self._request(
            "POST",
            f"/v2/my/ships/{ship_symbol}/modules/remove",
            json={"symbol": symbol},
        )

    async def install_mount(self, ship_symbol: str, symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/mounts/install."""
        return await self._request(
            "POST",
            f"/v2/my/ships/{ship_symbol}/mounts/install",
            json={"symbol": symbol},
        )

    async def remove_mount(self, ship_symbol: str, symbol: str) -> dict[str, Any]:
        """POST /v2/my/ships/{shipSymbol}/mounts/remove."""
        return await self._request(
            "POST",
            f"/v2/my/ships/{ship_symbol}/mounts/remove",
            json={"symbol": symbol},
        )


class SocketIOClient:
    """Async Socket.IO client for `/v2/my/socket.io` system departure broadcasts."""

    SOCKETIO_PATH = "/v2/my/socket.io"

    def __init__(
        self,
        base_url: str,
        token: str,
        event_bus: EventBus,
        *,
        sio: socketio.AsyncClient | None = None,
    ) -> None:
        self.base_url = _normalize_base_url(base_url)
        self.token = token.strip()
        self.event_bus = event_bus
        self._sio = sio if sio is not None else socketio.AsyncClient(
            reconnection=True,
            logger=False,
            engineio_logger=False,
        )
        self._connected = False
        self._subscribed_systems: set[str] = set()
        self._register_handlers()

    @property
    def connected(self) -> bool:
        """Return True if the Socket.IO client is currently connected."""
        return self._connected or bool(getattr(self._sio, "connected", False))

    @property
    def subscribed_systems(self) -> frozenset[str]:
        """Return the set of normalized system symbols currently subscribed."""
        return frozenset(self._subscribed_systems)

    def _register_handlers(self) -> None:
        @self._sio.event
        async def connect() -> None:
            self._connected = True
            await self.event_bus.publish(
                LogMessage("Socket.IO connected", level="INFO", source="SIO")
            )
            for sys_symbol in sorted(self._subscribed_systems):
                await self._emit_subscribe(sys_symbol)

        @self._sio.event
        async def disconnect() -> None:
            self._connected = False
            await self.event_bus.publish(
                LogMessage("Socket.IO disconnected", level="WARN", source="SIO")
            )

        @self._sio.on("*")
        async def catch_all(event: str, *args: Any) -> None:
            if event.startswith("systems.") and event.endswith(".departure"):
                system_symbol = event[len("systems.") : -len(".departure")].upper()
                raw_payload = args[0] if args else {}
                payload = raw_payload if isinstance(raw_payload, dict) else {"data": raw_payload}
                await self.event_bus.publish(
                    SocketDeparture(system_symbol=system_symbol, payload=payload)
                )

    async def connect(self) -> None:
        """Connect to `/v2/my/socket.io` with bearer authentication."""
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        auth = {"token": self.token} if self.token else {}
        await self._sio.connect(
            self.base_url,
            socketio_path=self.SOCKETIO_PATH,
            auth=auth,
            headers=headers,
        )
        self._connected = True

    async def disconnect(self) -> None:
        """Disconnect from the Socket.IO server."""
        if self.connected:
            await self._sio.disconnect()
        self._connected = False

    async def subscribe_system(self, system_symbol: str) -> None:
        """Subscribe to `system:{systemSymbol}` room updates."""
        normalized = system_symbol.strip().upper()
        if not normalized:
            return
        self._subscribed_systems.add(normalized)
        if self.connected:
            await self._emit_subscribe(normalized)

    async def unsubscribe_system(self, system_symbol: str) -> None:
        """Unsubscribe from `system:{systemSymbol}` room updates."""
        normalized = system_symbol.strip().upper()
        if not normalized:
            return
        self._subscribed_systems.discard(normalized)
        if self.connected:
            await self._emit_unsubscribe(normalized)

    async def sync_systems(self, system_symbols: Iterable[str]) -> None:
        """Synchronize subscribed systems to match `system_symbols`."""
        desired = {s.strip().upper() for s in system_symbols if s and s.strip()}
        to_add = desired - self._subscribed_systems
        to_remove = self._subscribed_systems - desired
        for sym in sorted(to_add):
            await self.subscribe_system(sym)
        for sym in sorted(to_remove):
            await self.unsubscribe_system(sym)

    async def _emit_subscribe(self, system_symbol: str) -> None:
        await self._sio.emit(
            "subscribe",
            {"action": "subscribe", "systemSymbol": system_symbol},
        )

    async def _emit_unsubscribe(self, system_symbol: str) -> None:
        await self._sio.emit(
            "unsubscribe",
            {"action": "unsubscribe", "systemSymbol": system_symbol},
        )
