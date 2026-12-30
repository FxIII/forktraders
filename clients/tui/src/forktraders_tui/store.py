"""Reactive in-memory StateStore and 1s global tick loop for ForkTraders TUI."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from box import Box

from forktraders_tui.client import ApiError, SocketIOClient, SpaceTradersClient
from forktraders_tui.query import QueryList, wrap_box
from forktraders_tui.events import (
    AgentUpdated,
    ApiErrorEvent,
    ContractUpdated,
    CooldownReady,
    EventBus,
    LogMessage,
    MarketUpdated,
    ShipArrived,
    ShipUpdated,
    ShipyardUpdated,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _normalize_dt(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_iso_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return _normalize_dt(dt)


def _system_from_waypoint(waypoint_symbol: str) -> str:
    parts = waypoint_symbol.split("-")
    if len(parts) >= 2:
        return f"{parts[0]}-{parts[1]}"
    return ""


def _replace_box(target: Box, data: dict[str, Any]) -> Box:
    wrapped = wrap_box(data)
    target.clear()
    target.update(wrapped)
    return target


def _upsert_box_entry(container: Box, key: str, data: dict[str, Any]) -> Box:
    wrapped = wrap_box(data)
    existing = container.get(key)
    if isinstance(existing, Box):
        existing.clear()
        existing.update(wrapped)
        return existing
    container[key] = wrapped
    return container[key]


def _replace_list(target: QueryList, items: list[Any]) -> QueryList:
    wrapped = wrap_box(items)
    target[:] = wrapped
    return target


def _upsert_list_entry(container: Box, key: str, items: list[Any]) -> QueryList:
    wrapped = wrap_box(items)
    existing = container.get(key)
    if isinstance(existing, QueryList):
        existing[:] = wrapped
        return existing
    container[key] = wrapped
    return container[key]


class StateStore:
    """Single source of truth for fleet, system, market, and contract state."""

    def __init__(
        self,
        client: SpaceTradersClient,
        event_bus: EventBus,
        socket_client: SocketIOClient | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
        cache_path: Path | None = None,
    ) -> None:
        self.client = client
        self.event_bus = event_bus
        self.socket_client = socket_client
        self._clock: Callable[[], datetime] = clock if clock is not None else _utc_now
        self.cache_path: Path | None = cache_path

        self.agent: Box = Box()
        self.ships: Box = Box()
        self.systems: Box = Box()
        self.waypoints: Box = Box()
        self.markets: Box = Box()
        self.shipyards: Box = Box()
        self.constructions: Box = Box()
        self.surveys: Box = Box()
        self.contracts: QueryList = QueryList()
        self.selected_ship_symbol: str | None = None
        self.selected_waypoint_symbol: str | None = None
        self.logs: list[str] = []

        self._arrived_notified: dict[str, str] = {}
        self._cooldown_notified: dict[str, str] = {}
        self._cache_loaded: bool = False

    def load_cache(self) -> bool:
        """Load persisted waypoints/markets/shipyards/constructions from `cache_path`."""
        if self.cache_path is None or not self.cache_path.is_file():
            return False
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(payload, dict):
            return False

        cached_hq = payload.get("headquarters")
        current_hq = self.agent.get("headquarters")
        if (
            isinstance(cached_hq, str)
            and cached_hq
            and isinstance(current_hq, str)
            and current_hq
            and cached_hq != current_hq
        ):
            return False

        for attr in ("waypoints", "markets", "shipyards", "constructions"):
            section = payload.get(attr)
            if isinstance(section, dict):
                target = getattr(self, attr)
                for key, val in section.items():
                    if key not in target:
                        if attr == "waypoints" and isinstance(val, list):
                            _upsert_list_entry(target, key, val)
                        elif isinstance(val, dict):
                            _upsert_box_entry(target, key, val)
                        else:
                            target[key] = wrap_box(val)
        self._cache_loaded = True
        return True

    def save_cache(self) -> None:
        """Persist discovered waypoints/markets/shipyards/constructions to `cache_path`."""
        if self.cache_path is None:
            return
        payload = {
            "headquarters": self.agent.get("headquarters") or "",
            "waypoints": self.waypoints,
            "markets": self.markets,
            "shipyards": self.shipyards,
            "constructions": self.constructions,
        }
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.cache_path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(tmp_path, self.cache_path)
        except OSError:
            pass

    def now(self) -> datetime:
        """Return the current UTC datetime from the configured clock."""
        return _normalize_dt(self._clock())

    def append_log(self, message: str, *, max_lines: int = 500) -> None:
        """Append a line to the in-memory log buffer."""
        self.logs.append(message)
        if len(self.logs) > max_lines:
            del self.logs[: len(self.logs) - max_lines]

    # ------------------------------------------------------------------
    # Refresh operations
    # ------------------------------------------------------------------

    async def refresh_all(self) -> None:
        """Fetch agent, ships, contracts, and active systems from the API."""
        agent = await self._call_api(None, self.client.get_my_agent())
        if isinstance(agent, dict):
            if isinstance(self.agent, Box):
                _replace_box(self.agent, agent)
            else:
                self.agent = wrap_box(agent)
            await self.event_bus.publish(AgentUpdated(agent=self.agent))

        if not self._cache_loaded:
            self.load_cache()

        ships = await self._call_api(None, self.client.get_my_ships())
        if isinstance(ships, list):
            if not isinstance(self.ships, Box):
                self.ships = wrap_box(self.ships) if isinstance(self.ships, dict) else Box()
            seen_syms: set[str] = set()
            for ship in ships:
                if isinstance(ship, dict) and isinstance(ship.get("symbol"), str):
                    sym = ship["symbol"]
                    seen_syms.add(sym)
                    _upsert_box_entry(self.ships, sym, ship)
            for stale in [k for k in self.ships if k not in seen_syms]:
                self.ships.pop(stale, None)
            if self.selected_ship_symbol not in self.ships:
                self.selected_ship_symbol = next(iter(self.ships), None)
            for sym, ship in self.ships.items():
                await self.event_bus.publish(ShipUpdated(ship_symbol=sym, ship=ship))

        await self.refresh_contracts()

        system_symbols: set[str] = set()
        for ship in self.ships.values():
            sys_sym = ship.get("nav", {}).get("systemSymbol")
            if isinstance(sys_sym, str) and sys_sym:
                system_symbols.add(sys_sym)
        hq = self.agent.get("headquarters")
        if isinstance(hq, str) and hq:
            hq_sys = _system_from_waypoint(hq)
            if hq_sys:
                system_symbols.add(hq_sys)

        for sys_sym in sorted(system_symbols):
            await self.refresh_system(sys_sym)

        if self.socket_client is not None:
            await self.socket_client.sync_systems(system_symbols)

    async def refresh_ship(self, ship_symbol: str) -> dict[str, Any] | None:
        """Refresh a single ship's state and publish `ShipUpdated`."""
        ship = await self._call_api(ship_symbol, self.client.get_ship(ship_symbol))
        if isinstance(ship, dict):
            if not isinstance(self.ships, Box):
                self.ships = wrap_box(self.ships) if isinstance(self.ships, dict) else Box()
            live_ship = _upsert_box_entry(self.ships, ship_symbol, ship)
            await self.event_bus.publish(ShipUpdated(ship_symbol=ship_symbol, ship=live_ship))
            return live_ship
        return None

    async def refresh_system(self, system_symbol: str) -> None:
        """Refresh system metadata and all waypoints for `system_symbol`."""
        system = await self._call_api(None, self.client.get_system(system_symbol))
        if isinstance(system, dict):
            if not isinstance(self.systems, Box):
                self.systems = wrap_box(self.systems) if isinstance(self.systems, dict) else Box()
            _upsert_box_entry(self.systems, system_symbol, system)

        waypoints = await self._call_api(None, self.client.get_waypoints(system_symbol))
        if isinstance(waypoints, list):
            if not isinstance(self.waypoints, Box):
                self.waypoints = wrap_box(self.waypoints) if isinstance(self.waypoints, dict) else Box()
            _upsert_list_entry(self.waypoints, system_symbol, waypoints)
            self.save_cache()

    async def refresh_waypoint_details(self, system_symbol: str, waypoint_symbol: str) -> None:
        """Fetch market, shipyard, and/or construction details for a waypoint."""
        waypoint = self._find_waypoint(system_symbol, waypoint_symbol)
        traits = {
            t.get("symbol")
            for t in (waypoint.get("traits", []) if waypoint else [])
            if isinstance(t, dict)
        }
        wp_type = waypoint.get("type") if waypoint else None

        if not traits or "MARKETPLACE" in traits:
            try:
                market = await self.client.get_market(system_symbol, waypoint_symbol)
                if isinstance(market, dict):
                    prev_market = self.markets.get(waypoint_symbol)
                    if (
                        not market.get("tradeGoods")
                        and isinstance(prev_market, dict)
                        and prev_market.get("tradeGoods")
                    ):
                        market = {**market, "tradeGoods": prev_market["tradeGoods"]}
                    if not isinstance(self.markets, Box):
                        self.markets = wrap_box(self.markets) if isinstance(self.markets, dict) else Box()
                    live_market = _upsert_box_entry(self.markets, waypoint_symbol, market)
                    self.save_cache()
                    await self.event_bus.publish(
                        MarketUpdated(
                            system_symbol=system_symbol,
                            waypoint_symbol=waypoint_symbol,
                            market=live_market,
                        )
                    )
            except ApiError:
                pass

        if not traits or "SHIPYARD" in traits:
            try:
                shipyard = await self.client.get_shipyard(system_symbol, waypoint_symbol)
                if isinstance(shipyard, dict):
                    prev_shipyard = self.shipyards.get(waypoint_symbol)
                    if (
                        not shipyard.get("ships")
                        and isinstance(prev_shipyard, dict)
                        and prev_shipyard.get("ships")
                    ):
                        shipyard = {**shipyard, "ships": prev_shipyard["ships"]}
                    if not isinstance(self.shipyards, Box):
                        self.shipyards = wrap_box(self.shipyards) if isinstance(self.shipyards, dict) else Box()
                    live_shipyard = _upsert_box_entry(self.shipyards, waypoint_symbol, shipyard)
                    self.save_cache()
                    await self.event_bus.publish(
                        ShipyardUpdated(
                            system_symbol=system_symbol,
                            waypoint_symbol=waypoint_symbol,
                            shipyard=live_shipyard,
                        )
                    )
            except ApiError:
                pass

        if wp_type == "JUMP_GATE" or (waypoint and waypoint.get("isUnderConstruction")):
            try:
                construction = await self.client.get_construction(system_symbol, waypoint_symbol)
                if isinstance(construction, dict):
                    if not isinstance(self.constructions, Box):
                        self.constructions = (
                            wrap_box(self.constructions)
                            if isinstance(self.constructions, dict)
                            else Box()
                        )
                    _upsert_box_entry(self.constructions, waypoint_symbol, construction)
                    self.save_cache()
            except ApiError:
                pass

    async def refresh_contracts(self) -> list[dict[str, Any]]:
        """Refresh all agent contracts and publish `ContractUpdated`."""
        contracts = await self._call_api(None, self.client.get_contracts())
        if isinstance(contracts, list):
            if isinstance(self.contracts, QueryList):
                _replace_list(self.contracts, contracts)
            else:
                self.contracts = wrap_box(contracts)
            for contract in self.contracts:
                if isinstance(contract, dict) and isinstance(contract.get("id"), str):
                    await self.event_bus.publish(
                        ContractUpdated(contract_id=contract["id"], contract=contract)
                    )
        return self.contracts

    # ------------------------------------------------------------------
    # Countdown & 1s global tick loop
    # ------------------------------------------------------------------

    def remaining_transit_seconds(self, ship_symbol: str) -> int:
        """Return remaining transit seconds for `ship_symbol` using `clock`."""
        ship = self.ships.get(ship_symbol)
        if not ship:
            return 0
        nav = ship.get("nav", {})
        if nav.get("status") != "IN_TRANSIT":
            return 0
        arrival = _parse_iso_datetime(nav.get("route", {}).get("arrival"))
        if arrival is None:
            return 0
        delta = (arrival - self.now()).total_seconds()
        return max(0, math.ceil(delta))

    def remaining_cooldown_seconds(self, ship_symbol: str) -> int:
        """Return remaining reactor cooldown seconds for `ship_symbol` using `clock`."""
        ship = self.ships.get(ship_symbol)
        if not ship:
            return 0
        cooldown = ship.get("cooldown", {})
        if not isinstance(cooldown, dict):
            return 0
        expiration = _parse_iso_datetime(cooldown.get("expiration"))
        if expiration is not None:
            delta = (expiration - self.now()).total_seconds()
            return max(0, math.ceil(delta))
        remaining = cooldown.get("remainingSeconds")
        if isinstance(remaining, int | float):
            return max(0, int(remaining))
        return 0

    async def tick(self) -> None:
        """Check all ships for arrival and cooldown expiry, refresh, and emit events."""
        now = self.now()
        ship_symbols = list(self.ships.keys())

        for ship_symbol in ship_symbols:
            ship = self.ships.get(ship_symbol)
            if not ship:
                continue

            nav = ship.get("nav", {})
            arrival_raw = nav.get("route", {}).get("arrival")
            arrival_dt = _parse_iso_datetime(arrival_raw)
            arrived_due = (
                nav.get("status") == "IN_TRANSIT"
                and arrival_dt is not None
                and arrival_dt <= now
                and isinstance(arrival_raw, str)
                and self._arrived_notified.get(ship_symbol) != arrival_raw
            )

            cooldown = ship.get("cooldown", {})
            exp_raw = cooldown.get("expiration") if isinstance(cooldown, dict) else None
            exp_dt = _parse_iso_datetime(exp_raw)
            cooldown_due = (
                exp_dt is not None
                and exp_dt <= now
                and isinstance(exp_raw, str)
                and self._cooldown_notified.get(ship_symbol) != exp_raw
            )

            if not arrived_due and not cooldown_due:
                continue

            refreshed = await self.refresh_ship(ship_symbol)
            latest = refreshed if refreshed is not None else ship

            if arrived_due and isinstance(arrival_raw, str):
                self._arrived_notified[ship_symbol] = arrival_raw
                wp_sym = (
                    latest.get("nav", {}).get("waypointSymbol")
                    or nav.get("route", {}).get("destination", {}).get("symbol")
                    or ""
                )
                await self.event_bus.publish(
                    ShipArrived(
                        ship_symbol=ship_symbol,
                        waypoint_symbol=wp_sym,
                        ship=latest,
                    )
                )

            if cooldown_due and isinstance(exp_raw, str):
                self._cooldown_notified[ship_symbol] = exp_raw
                await self.event_bus.publish(
                    CooldownReady(
                        ship_symbol=ship_symbol,
                        ship=latest,
                    )
                )

    # ------------------------------------------------------------------
    # Command helpers
    # ------------------------------------------------------------------

    async def orbit(self, ship_symbol: str) -> Any:
        return await self._run_command(ship_symbol, self.client.orbit(ship_symbol))

    async def dock(self, ship_symbol: str) -> Any:
        return await self._run_command(ship_symbol, self.client.dock(ship_symbol))

    async def navigate(self, ship_symbol: str, waypoint_symbol: str) -> Any:
        return await self._run_command(
            ship_symbol, self.client.navigate(ship_symbol, waypoint_symbol)
        )

    async def warp(self, ship_symbol: str, waypoint_symbol: str) -> Any:
        return await self._run_command(
            ship_symbol, self.client.warp(ship_symbol, waypoint_symbol)
        )

    async def jump(self, ship_symbol: str, waypoint_symbol: str) -> Any:
        return await self._run_command(
            ship_symbol, self.client.jump(ship_symbol, waypoint_symbol)
        )

    async def patch_nav(self, ship_symbol: str, flight_mode: str) -> Any:
        return await self._run_command(
            ship_symbol, self.client.patch_nav(ship_symbol, flight_mode)
        )

    async def extract(self, ship_symbol: str) -> Any:
        return await self._run_command(ship_symbol, self.client.extract(ship_symbol))

    async def survey(self, ship_symbol: str) -> Any:
        return await self._run_command(ship_symbol, self.client.survey(ship_symbol))

    async def extract_survey(self, ship_symbol: str, survey: dict[str, Any]) -> Any:
        return await self._run_command(
            ship_symbol, self.client.extract_survey(ship_symbol, survey)
        )

    async def siphon(self, ship_symbol: str) -> Any:
        return await self._run_command(ship_symbol, self.client.siphon(ship_symbol))

    async def refine(self, ship_symbol: str, produce: str) -> Any:
        return await self._run_command(
            ship_symbol, self.client.refine(ship_symbol, produce)
        )

    async def chart(self, ship_symbol: str) -> Any:
        return await self._run_command(ship_symbol, self.client.chart(ship_symbol))

    async def scan_systems(self, ship_symbol: str) -> Any:
        return await self._run_command(
            ship_symbol, self.client.scan_systems(ship_symbol)
        )

    async def scan_waypoints(self, ship_symbol: str) -> Any:
        return await self._run_command(
            ship_symbol, self.client.scan_waypoints(ship_symbol)
        )

    async def scan_ships(self, ship_symbol: str) -> Any:
        return await self._run_command(
            ship_symbol, self.client.scan_ships(ship_symbol)
        )

    async def refuel(
        self,
        ship_symbol: str,
        *,
        units: int | None = None,
        from_cargo: bool | None = None,
    ) -> Any:
        return await self._run_command(
            ship_symbol,
            self.client.refuel(ship_symbol, units=units, from_cargo=from_cargo),
        )

    async def purchase(self, ship_symbol: str, symbol: str, units: int) -> Any:
        return await self._run_command(
            ship_symbol, self.client.purchase(ship_symbol, symbol, units)
        )

    async def sell(self, ship_symbol: str, symbol: str, units: int) -> Any:
        return await self._run_command(
            ship_symbol, self.client.sell(ship_symbol, symbol, units)
        )

    async def jettison(self, ship_symbol: str, symbol: str, units: int) -> Any:
        return await self._run_command(
            ship_symbol, self.client.jettison(ship_symbol, symbol, units)
        )

    async def transfer(
        self,
        ship_symbol: str,
        trade_symbol: str,
        units: int,
        target_ship_symbol: str,
    ) -> Any:
        data = await self._run_command(
            ship_symbol,
            self.client.transfer(ship_symbol, trade_symbol, units, target_ship_symbol),
        )
        if data is not None and target_ship_symbol in self.ships:
            await self.refresh_ship(target_ship_symbol)
        return data

    async def negotiate_contract(self, ship_symbol: str) -> Any:
        return await self._run_command(
            ship_symbol, self.client.negotiate_contract(ship_symbol)
        )

    async def accept_contract(self, contract_id: str) -> Any:
        return await self._run_command(None, self.client.accept_contract(contract_id))

    async def deliver_contract(
        self,
        contract_id: str,
        ship_symbol: str,
        trade_symbol: str,
        units: int,
    ) -> Any:
        return await self._run_command(
            ship_symbol,
            self.client.deliver_contract(contract_id, ship_symbol, trade_symbol, units),
        )

    async def fulfill_contract(self, contract_id: str) -> Any:
        return await self._run_command(None, self.client.fulfill_contract(contract_id))

    async def supply_construction(
        self,
        system_symbol: str,
        waypoint_symbol: str,
        ship_symbol: str,
        trade_symbol: str,
        units: int,
    ) -> Any:
        data = await self._run_command(
            ship_symbol,
            self.client.supply_construction(
                system_symbol, waypoint_symbol, ship_symbol, trade_symbol, units
            ),
        )
        if isinstance(data, dict) and isinstance(data.get("construction"), dict):
            if not isinstance(self.constructions, Box):
                self.constructions = (
                    wrap_box(self.constructions)
                    if isinstance(self.constructions, dict)
                    else Box()
                )
            _upsert_box_entry(self.constructions, waypoint_symbol, data["construction"])
        return data

    async def purchase_ship(self, ship_type: str, waypoint_symbol: str) -> Any:
        return await self._run_command(
            None, self.client.purchase_ship(ship_type, waypoint_symbol)
        )

    async def repair_ship(self, ship_symbol: str) -> Any:
        return await self._run_command(
            ship_symbol, self.client.repair_ship(ship_symbol)
        )

    async def scrap_ship(self, ship_symbol: str) -> Any:
        data = await self._run_command(
            ship_symbol, self.client.scrap_ship(ship_symbol)
        )
        if data is not None:
            self.ships.pop(ship_symbol, None)
            if self.selected_ship_symbol == ship_symbol:
                self.selected_ship_symbol = next(iter(self.ships), None)
        return data

    async def install_module(self, ship_symbol: str, symbol: str) -> Any:
        return await self._run_command(
            ship_symbol, self.client.install_module(ship_symbol, symbol)
        )

    async def remove_module(self, ship_symbol: str, symbol: str) -> Any:
        return await self._run_command(
            ship_symbol, self.client.remove_module(ship_symbol, symbol)
        )

    async def install_mount(self, ship_symbol: str, symbol: str) -> Any:
        return await self._run_command(
            ship_symbol, self.client.install_mount(ship_symbol, symbol)
        )

    async def remove_mount(self, ship_symbol: str, symbol: str) -> Any:
        return await self._run_command(
            ship_symbol, self.client.remove_mount(ship_symbol, symbol)
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _find_waypoint(self, system_symbol: str, waypoint_symbol: str) -> dict[str, Any] | None:
        for wp in self.waypoints.get(system_symbol, []):
            if wp.get("symbol") == waypoint_symbol:
                return wp
        return None

    async def _call_api(self, ship_symbol: str | None, coro: Awaitable[Any]) -> Any:
        try:
            return await coro
        except ApiError as exc:
            self.append_log(f"[API ERROR] {exc}")
            await self.event_bus.publish(
                ApiErrorEvent(
                    message=exc.message,
                    status_code=exc.status_code,
                    code=exc.code,
                    ship_symbol=ship_symbol,
                    data=exc.data,
                )
            )
            await self.event_bus.publish(
                LogMessage(message=str(exc), level="ERROR", source=ship_symbol or "API")
            )
            return None

    async def _run_command(self, ship_symbol: str | None, coro: Awaitable[Any]) -> Any:
        data = await self._call_api(ship_symbol, coro)
        if data is None:
            return None
        await self._apply_action_result(ship_symbol, data)
        return data

    async def _apply_action_result(self, ship_symbol: str | None, data: Any) -> None:
        if not isinstance(data, dict):
            return

        if isinstance(data.get("ship"), dict):
            ship = data["ship"]
            sym = ship.get("symbol") or ship_symbol
            if isinstance(sym, str) and sym:
                if not isinstance(self.ships, Box):
                    self.ships = wrap_box(self.ships) if isinstance(self.ships, dict) else Box()
                live_ship = _upsert_box_entry(self.ships, sym, ship)
                await self.event_bus.publish(ShipUpdated(ship_symbol=sym, ship=live_ship))
        elif ship_symbol is not None:
            if not isinstance(self.ships, Box):
                self.ships = wrap_box(self.ships) if isinstance(self.ships, dict) else Box()
            existing_ship = self.ships.get(ship_symbol)
            if isinstance(existing_ship, Box):
                ship = existing_ship
            elif isinstance(existing_ship, dict):
                ship = _upsert_box_entry(self.ships, ship_symbol, existing_ship)
            else:
                ship = _upsert_box_entry(self.ships, ship_symbol, {"symbol": ship_symbol})
            ship_changed = False

            for field_name in ("nav", "fuel", "cargo", "cooldown", "modules", "mounts"):
                if field_name in data:
                    ship[field_name] = wrap_box(data[field_name])
                    ship_changed = True

            # PATCH /v2/my/ships/{shipSymbol}/nav returns the nav object directly
            if (
                not ship_changed
                and "waypointSymbol" in data
                and "status" in data
                and "flightMode" in data
            ):
                ship["nav"] = wrap_box(data)
                ship_changed = True

            if "cooldown" in data:
                self._cooldown_notified.pop(ship_symbol, None)
            if "nav" in data and isinstance(data["nav"], dict):
                if data["nav"].get("status") == "IN_TRANSIT":
                    self._arrived_notified.pop(ship_symbol, None)

            if ship_changed:
                await self.event_bus.publish(ShipUpdated(ship_symbol=ship_symbol, ship=ship))

        if isinstance(data.get("surveys"), list):
            if not isinstance(self.surveys, Box):
                self.surveys = wrap_box(self.surveys) if isinstance(self.surveys, dict) else Box()
            now_dt = self.now()
            for raw_survey in data["surveys"]:
                if not isinstance(raw_survey, dict):
                    continue
                wp_sym = raw_survey.get("symbol")
                sig = raw_survey.get("signature")
                if not isinstance(wp_sym, str) or not wp_sym:
                    continue
                bucket = self.surveys.get(wp_sym)
                if not isinstance(bucket, QueryList):
                    bucket = wrap_box(bucket) if isinstance(bucket, list) else QueryList()
                    self.surveys[wp_sym] = bucket
                # Drop expired surveys from the bucket as new ones arrive
                bucket[:] = [
                    s for s in bucket
                    if (exp_dt := _parse_iso_datetime(s.get("expiration"))) is None or exp_dt > now_dt
                ]
                if sig and any(s.get("signature") == sig for s in bucket):
                    continue
                bucket.append(wrap_box(raw_survey))

        if isinstance(data.get("agent"), dict):
            if isinstance(self.agent, Box):
                _replace_box(self.agent, data["agent"])
            else:
                self.agent = wrap_box(data["agent"])
            await self.event_bus.publish(AgentUpdated(agent=self.agent))

        if isinstance(data.get("contract"), dict):
            contract = data["contract"]
            contract_id = contract.get("id")
            if isinstance(contract_id, str) and contract_id:
                live_contract = self._upsert_contract(contract)
                await self.event_bus.publish(
                    ContractUpdated(contract_id=contract_id, contract=live_contract)
                )

    def _upsert_contract(self, contract: dict[str, Any]) -> Box:
        contract_id = contract.get("id")
        if not isinstance(self.contracts, QueryList):
            self.contracts = wrap_box(self.contracts)
        for idx, existing in enumerate(self.contracts):
            if existing.get("id") == contract_id:
                if isinstance(existing, Box):
                    return _replace_box(existing, contract)
                wrapped = wrap_box(contract)
                self.contracts[idx] = wrapped
                return wrapped
        wrapped = wrap_box(contract)
        self.contracts.append(wrapped)
        return wrapped
