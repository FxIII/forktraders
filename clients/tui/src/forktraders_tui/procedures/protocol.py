"""ShipProcedure protocol, ProcedureContext, and per-ship ProcedureRunner."""

from __future__ import annotations

import asyncio
from collections import deque
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from box import Box

from forktraders_tui.query import QueryList, wrap_box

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
    TuiEvent,
)

if TYPE_CHECKING:
    from forktraders_tui.store import StateStore


SCOPE_KEYS: frozenset[str] = frozenset(
    {
        "api",
        "client",
        "ctx",
        "ship",
        "wp",
        "wps",
        "waypoints",
        "agent",
        "ships",
        "markets",
        "shipyards",
        "constructions",
        "surveys",
        "contracts",
        "store",
        "bus",
        "lib",
        "proc",
    }
)


def _ensure_live_box(value: Any) -> Box:
    if isinstance(value, Box):
        return value
    if isinstance(value, dict):
        return wrap_box(value)
    return Box()


def _ensure_live_list(value: Any) -> QueryList:
    if isinstance(value, QueryList):
        return value
    if isinstance(value, list):
        return wrap_box(value)
    return QueryList([])

logger = logging.getLogger(__name__)

_ROUTED_EVENTS = (
    ShipArrived,
    CooldownReady,
    ShipUpdated,
    MarketUpdated,
    ShipyardUpdated,
    ContractUpdated,
    AgentUpdated,
    ApiErrorEvent,
)

_TUI_EVENT_NAMES: tuple[tuple[type[Any], str], ...] = (
    (ShipArrived, "arrived"),
    (CooldownReady, "cooldown_ready"),
    (ShipUpdated, "ship_updated"),
    (MarketUpdated, "market_updated"),
    (ShipyardUpdated, "shipyard_updated"),
    (ContractUpdated, "contract_updated"),
    (AgentUpdated, "agent_updated"),
    (ApiErrorEvent, "api_error"),
)


class ProcedureContext:
    """Scoped ship view and typed command surface exposed to a `ShipProcedure`."""

    def __init__(
        self,
        ship_symbol: str,
        store: StateStore,
        event_bus: EventBus,
        *,
        params: dict[str, Any] | None = None,
        signal_emitter: Callable[..., Awaitable[None]] | None = None,
        job_claimer: Callable[[str, str], bool] | None = None,
        job_releaser: Callable[[str, str], None] | None = None,
        prompt_handler: Callable[[str, dict[str, Any]], Awaitable[Any]] | None = None,
        ship_ctx: Box | None = None,
        switcher: Callable[..., Awaitable[None]] | None = None,
    ) -> None:
        self.ship_symbol = ship_symbol
        self._store = store
        self._event_bus = event_bus
        self.params: dict[str, Any] = dict(params) if params else {}
        self._scheduled_tasks: set[asyncio.Task[None]] = set()
        self._signal_emitter = signal_emitter
        self._job_claimer = job_claimer
        self._job_releaser = job_releaser
        self._prompt_handler = prompt_handler
        self._ship_ctx = ship_ctx if ship_ctx is not None else Box(default_box=True)
        self._switcher = switcher
        self.logs: deque[tuple[str, str, str]] = deque(maxlen=60)

    @property
    def ctx(self) -> Box:
        """Persistent per-ship shared Box(default_box=True) context surviving switches."""
        return self._ship_ctx

    async def switch_to(
        self,
        target: str | ShipProcedure,
        *,
        params: dict[str, Any] | None = None,
    ) -> None:
        """Hand off this ship to another procedure while preserving `self.ctx`."""
        if self._switcher is None:
            raise RuntimeError("Procedure switcher is not configured for this context")
        await self._switcher(self.ship_symbol, target, params=params)

    @property
    def ship(self) -> dict[str, Any]:
        """Live `Box` for the bound ship."""
        ships = self.ships
        existing = ships.get(self.ship_symbol)
        if isinstance(existing, Box):
            return existing
        if isinstance(existing, dict):
            wrapped = wrap_box(existing)
            ships[self.ship_symbol] = wrapped
            return wrapped
        return Box()

    @property
    def ships(self) -> dict[str, dict[str, Any]]:
        """Live `Box` of all ships known to the store."""
        if not isinstance(self._store.ships, Box):
            self._store.ships = _ensure_live_box(self._store.ships)
        return self._store.ships

    @property
    def agent(self) -> dict[str, Any]:
        """Live `Box` for the current authenticated agent."""
        if not isinstance(self._store.agent, Box):
            self._store.agent = _ensure_live_box(self._store.agent)
        return self._store.agent

    @property
    def waypoints(self) -> dict[str, list[dict[str, Any]]]:
        """Live `Box` of cached waypoints across systems, keyed by system symbol."""
        if not isinstance(self._store.waypoints, Box):
            self._store.waypoints = _ensure_live_box(self._store.waypoints)
        return self._store.waypoints

    @property
    def wps(self) -> list[dict[str, Any]]:
        """Live `QueryList` of waypoints in the bound ship's current system."""
        system_symbol = self.ship.get("nav", {}).get("systemSymbol", "")
        if not isinstance(system_symbol, str) or not system_symbol:
            return QueryList([])
        all_wps = self.waypoints
        existing = all_wps.get(system_symbol)
        if isinstance(existing, QueryList):
            return existing
        if isinstance(existing, list):
            wrapped = wrap_box(existing)
            all_wps[system_symbol] = wrapped
            return wrapped
        return QueryList([])

    @property
    def markets(self) -> dict[str, dict[str, Any]]:
        """Live `Box` of cached market payloads keyed by waypoint symbol."""
        if not isinstance(self._store.markets, Box):
            self._store.markets = _ensure_live_box(self._store.markets)
        return self._store.markets

    @property
    def shipyards(self) -> dict[str, dict[str, Any]]:
        """Live `Box` of cached shipyard payloads keyed by waypoint symbol."""
        if not isinstance(self._store.shipyards, Box):
            self._store.shipyards = _ensure_live_box(self._store.shipyards)
        return self._store.shipyards

    @property
    def constructions(self) -> dict[str, dict[str, Any]]:
        """Live `Box` of cached construction site payloads keyed by waypoint symbol."""
        if not isinstance(self._store.constructions, Box):
            self._store.constructions = _ensure_live_box(self._store.constructions)
        return self._store.constructions

    @property
    def surveys(self) -> dict[str, list[dict[str, Any]]]:
        """Live `Box` of cached surveys keyed by waypoint symbol."""
        raw = getattr(self._store, "surveys", None)
        if not isinstance(raw, Box):
            self._store.surveys = _ensure_live_box(raw)
        return self._store.surveys

    @property
    def contracts(self) -> list[dict[str, Any]]:
        """Live `QueryList` of cached agent contracts."""
        if not isinstance(self._store.contracts, QueryList):
            self._store.contracts = _ensure_live_list(self._store.contracts)
        return self._store.contracts

    @property
    def waypoint_symbol(self) -> str:
        """Current waypoint symbol of the bound ship."""
        return str(self.ship.get("nav", {}).get("waypointSymbol") or "")

    @property
    def system_symbol(self) -> str:
        """Current system symbol of the bound ship."""
        return str(self.ship.get("nav", {}).get("systemSymbol") or "")

    @property
    def wp(self) -> dict[str, Any] | None:
        """Live `Box` for the bound ship's current waypoint, if cached."""
        wp_sym = self.waypoint_symbol
        if not wp_sym:
            return None
        return next((w for w in self.wps if w.get("symbol") == wp_sym), None)

    @property
    def current_waypoint(self) -> dict[str, Any] | None:
        """Alias for `wp` (current waypoint of the bound ship, if cached)."""
        return self.wp

    @property
    def client(self) -> Any:
        """Underlying raw HTTP client from the store."""
        return getattr(self._store, "client", None)

    def scope(self) -> dict[str, Any]:
        """Return the shared live runtime bindings used by both FSM DI and the REPL."""
        from forktraders_tui.procedures import lib as proc_lib

        return {
            "api": self,
            "client": self.client,
            "ctx": self._ship_ctx,
            "ship": self.ship,
            "wp": self.wp,
            "wps": self.wps,
            "waypoints": self.waypoints,
            "agent": self.agent,
            "ships": self.ships,
            "markets": self.markets,
            "shipyards": self.shipyards,
            "constructions": self.constructions,
            "surveys": self.surveys,
            "contracts": self.contracts,
            "store": self._store,
            "bus": self._event_bus,
            "lib": proc_lib,
        }

    @property
    def now(self) -> datetime:
        """Current UTC datetime from the store clock."""
        return self._store.now()

    async def sleep(self, seconds: float) -> None:
        """Sleep asynchronously for `seconds` (cancellable on stop/transition)."""
        await asyncio.sleep(max(0.0, seconds))

    async def emit(self, signal: str, **payload: Any) -> None:
        """Broadcast a `fleet:<signal>` event to other active procedures."""
        if self._signal_emitter is not None:
            await self._signal_emitter(signal, source_ship=self.ship_symbol, **payload)

    async def ask_choice(
        self,
        title: str,
        options: list[tuple[str, str]],
        *,
        prompt: str = "",
    ) -> str | None:
        """Ask the user to select an option via the UI (returns None if cancelled/headless)."""
        if self._prompt_handler is None or not options:
            return None
        result = await self._prompt_handler(
            "choice",
            {"title": title, "prompt": prompt, "options": list(options)},
        )
        return str(result) if result is not None else None

    async def ask_number(
        self,
        title: str,
        *,
        prompt: str = "",
        min_amount: int = 1,
        max_amount: int | None = None,
    ) -> int | None:
        """Ask the user for an integer quantity via the UI (returns None if cancelled/headless)."""
        if self._prompt_handler is None:
            return None
        result = await self._prompt_handler(
            "number",
            {
                "title": title,
                "prompt": prompt,
                "min_amount": min_amount,
                "max_amount": max_amount,
            },
        )
        return int(result) if result is not None else None

    def claim_job(self, job_id: str) -> bool:
        """Atomically claim `job_id` for this ship (returns False if already claimed)."""
        if self._job_claimer is None:
            return True
        return self._job_claimer(job_id, self.ship_symbol)

    def release_job(self, job_id: str) -> None:
        """Release a previously claimed `job_id`."""
        if self._job_releaser is not None:
            self._job_releaser(job_id, self.ship_symbol)

    def remaining_transit_seconds(self) -> int:
        """Return remaining transit seconds for the bound ship."""
        return self._store.remaining_transit_seconds(self.ship_symbol)

    def remaining_cooldown_seconds(self) -> int:
        """Return remaining reactor cooldown seconds for the bound ship."""
        return self._store.remaining_cooldown_seconds(self.ship_symbol)

    def schedule_after(
        self,
        delay_seconds: float,
        callback: Callable[[ProcedureContext], Awaitable[Any] | Any],
    ) -> asyncio.Task[None]:
        """Schedule a cancellable async/sync callback after `delay_seconds`."""

        async def _runner() -> None:
            try:
                if delay_seconds > 0:
                    await asyncio.sleep(delay_seconds)
                result = callback(self)
                if asyncio.iscoroutine(result) or isinstance(result, Awaitable):
                    await result
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception(
                    "Scheduled callback failed for %s: %s", self.ship_symbol, exc
                )
                self.log(f"Scheduled task error: {exc}", level="ERROR")

        task = asyncio.get_running_loop().create_task(_runner())
        self._scheduled_tasks.add(task)
        task.add_done_callback(self._scheduled_tasks.discard)
        return task

    def cancel_scheduled(self) -> None:
        """Cancel all pending tasks created via `schedule_after`."""
        for task in list(self._scheduled_tasks):
            if not task.done():
                task.cancel()
        self._scheduled_tasks.clear()

    def log(self, message: str, *, level: str = "INFO") -> None:
        """Append a procedure log line and publish a `LogMessage` event."""
        ts = datetime.now(UTC).strftime("%H:%M:%S")
        self.logs.append((ts, level, message))
        formatted = f"[{self.ship_symbol}] {message}"
        self._store.append_log(formatted)
        event = LogMessage(
            message=message,
            level=level,
            source=f"PROC:{self.ship_symbol}",
        )
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._event_bus.publish(event))
        except RuntimeError:
            pass

    async def refresh(self) -> dict[str, Any] | None:
        return await self._store.refresh_ship(self.ship_symbol)

    async def refresh_system(self, system_symbol: str | None = None) -> None:
        sys_sym = system_symbol or str(self.ship.get("nav", {}).get("systemSymbol") or "")
        if sys_sym:
            await self._store.refresh_system(sys_sym)

    async def refresh_waypoint(self, waypoint_symbol: str | None = None) -> None:
        wp_sym = waypoint_symbol or str(self.ship.get("nav", {}).get("waypointSymbol") or "")
        sys_sym = str(self.ship.get("nav", {}).get("systemSymbol") or "")
        if not sys_sym and wp_sym and "-" in wp_sym:
            parts = wp_sym.split("-")
            if len(parts) >= 2:
                sys_sym = f"{parts[0]}-{parts[1]}"
        if sys_sym and wp_sym:
            await self._store.refresh_waypoint_details(sys_sym, wp_sym)

    async def refresh_contracts(self) -> list[dict[str, Any]]:
        return await self._store.refresh_contracts()

    async def orbit(self) -> Any:
        return await self._store.orbit(self.ship_symbol)

    async def dock(self) -> Any:
        return await self._store.dock(self.ship_symbol)

    async def navigate(self, waypoint_symbol: str) -> Any:
        return await self._store.navigate(self.ship_symbol, waypoint_symbol)

    async def warp(self, waypoint_symbol: str) -> Any:
        return await self._store.warp(self.ship_symbol, waypoint_symbol)

    async def jump(self, waypoint_symbol: str) -> Any:
        return await self._store.jump(self.ship_symbol, waypoint_symbol)

    async def patch_nav(self, flight_mode: str) -> Any:
        return await self._store.patch_nav(self.ship_symbol, flight_mode)

    async def extract(self) -> Any:
        return await self._store.extract(self.ship_symbol)

    async def survey(self) -> Any:
        return await self._store.survey(self.ship_symbol)

    async def extract_survey(self, survey: dict[str, Any]) -> Any:
        return await self._store.extract_survey(self.ship_symbol, survey)

    async def siphon(self) -> Any:
        return await self._store.siphon(self.ship_symbol)

    async def refine(self, produce: str) -> Any:
        return await self._store.refine(self.ship_symbol, produce)

    async def chart(self) -> Any:
        return await self._store.chart(self.ship_symbol)

    async def scan_systems(self) -> Any:
        return await self._store.scan_systems(self.ship_symbol)

    async def scan_waypoints(self) -> Any:
        return await self._store.scan_waypoints(self.ship_symbol)

    async def scan_ships(self) -> Any:
        return await self._store.scan_ships(self.ship_symbol)

    async def refuel(
        self,
        *,
        units: int | None = None,
        from_cargo: bool | None = None,
    ) -> Any:
        return await self._store.refuel(
            self.ship_symbol, units=units, from_cargo=from_cargo
        )

    async def purchase(self, symbol: str, units: int) -> Any:
        return await self._store.purchase(self.ship_symbol, symbol, units)

    async def sell(self, symbol: str, units: int) -> Any:
        return await self._store.sell(self.ship_symbol, symbol, units)

    async def jettison(self, symbol: str, units: int) -> Any:
        return await self._store.jettison(self.ship_symbol, symbol, units)

    async def transfer(
        self,
        trade_symbol: str,
        units: int,
        target_ship_symbol: str,
    ) -> Any:
        return await self._store.transfer(
            self.ship_symbol, trade_symbol, units, target_ship_symbol
        )

    async def negotiate_contract(self) -> Any:
        return await self._store.negotiate_contract(self.ship_symbol)

    async def deliver_contract(
        self,
        contract_id: str,
        trade_symbol: str,
        units: int,
    ) -> Any:
        return await self._store.deliver_contract(
            contract_id, self.ship_symbol, trade_symbol, units
        )

    async def accept_contract(self, contract_id: str) -> Any:
        return await self._store.accept_contract(contract_id)

    async def fulfill_contract(self, contract_id: str) -> Any:
        return await self._store.fulfill_contract(contract_id)

    async def supply_construction(
        self,
        waypoint_symbol: str,
        trade_symbol: str,
        units: int,
    ) -> Any:
        return await self._store.supply_construction(
            waypoint_symbol, self.ship_symbol, trade_symbol, units
        )

    async def repair(self) -> Any:
        return await self._store.repair_ship(self.ship_symbol)

    async def scrap(self) -> Any:
        return await self._store.scrap_ship(self.ship_symbol)

    async def install_module(self, module_symbol: str) -> Any:
        return await self._store.install_module(self.ship_symbol, module_symbol)

    async def remove_module(self, module_symbol: str) -> Any:
        return await self._store.remove_module(self.ship_symbol, module_symbol)

    async def install_mount(self, mount_symbol: str) -> Any:
        return await self._store.install_mount(self.ship_symbol, mount_symbol)

    async def remove_mount(self, mount_symbol: str) -> Any:
        return await self._store.remove_mount(self.ship_symbol, mount_symbol)


@runtime_checkable
class ShipProcedure(Protocol):
    """Protocol implemented by per-ship state-machine procedures."""

    name: str

    @property
    def state_label(self) -> str: ...

    async def on_start(self, ctx: ProcedureContext) -> None: ...

    async def on_event(self, event: TuiEvent, ctx: ProcedureContext) -> None: ...

    async def on_stop(self, ctx: ProcedureContext) -> None: ...


class ManualProcedure:
    """Passive default procedure representing direct human / REPL control.

    Requires no background asyncio task or event queue while giving every ship
    a live ``proc.api`` (``ProcedureContext``) and shared ``proc.ctx`` at all times.
    """

    name: str = "manual"
    passive: bool = True

    def __init__(self, context: ProcedureContext | None = None) -> None:
        self.api: ProcedureContext | None = context
        self.ctx: Box = context.ctx if context is not None else Box(default_box=True)

    @property
    def state_label(self) -> str:
        return "MANUAL"

    def context_snapshot(self) -> dict[str, Any]:
        return self.ctx.to_dict()

    def bind_context(self, ctx: ProcedureContext) -> None:
        self.api = ctx
        self.ctx = ctx.ctx

    async def on_start(self, ctx: ProcedureContext) -> None:
        self.bind_context(ctx)

    async def on_event(self, event: TuiEvent, ctx: ProcedureContext) -> None:
        return None

    async def on_stop(self, ctx: ProcedureContext) -> None:
        return None


@dataclass(slots=True)
class _ProcedureEntry:
    ship_symbol: str
    procedure: ShipProcedure
    context: ProcedureContext
    queue: asyncio.Queue[TuiEvent] | None = None
    task: asyncio.Task[None] | None = None
    paused: bool = False
    passive: bool = False
    last_state_label: str = ""


class ProcedureRunner:
    """Manages at most one active `ShipProcedure` per ship with isolated event queues."""

    def __init__(self, store: StateStore, event_bus: EventBus) -> None:
        self._store = store
        self._event_bus = event_bus
        self._entries: dict[str, _ProcedureEntry] = {}
        self._ship_contexts: dict[str, Box] = {}
        self._claimed_jobs: dict[str, str] = {}
        self._prompt_handler: Callable[[str, dict[str, Any]], Awaitable[Any]] | None = None
        self._unsubscribers = [
            event_bus.subscribe(event_type, self._on_bus_event)
            for event_type in _ROUTED_EVENTS
        ]

    def ship_ctx(self, ship_symbol: str) -> Box:
        """Return the persistent shared `Box(default_box=True)` context for `ship_symbol`."""
        ctx = self._ship_contexts.get(ship_symbol)
        if ctx is None:
            ctx = Box(default_box=True)
            self._ship_contexts[ship_symbol] = ctx
        return ctx

    def _build_context(
        self,
        ship_symbol: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> ProcedureContext:
        return ProcedureContext(
            ship_symbol,
            self._store,
            self._event_bus,
            params=params,
            signal_emitter=self.broadcast_signal,
            job_claimer=self._claim_job,
            job_releaser=self._release_job,
            prompt_handler=self._prompt_handler,
            ship_ctx=self.ship_ctx(ship_symbol),
            switcher=self.switch_to,
        )

    def _ensure_manual_entry(self, ship_symbol: str) -> _ProcedureEntry:
        entry = self._entries.get(ship_symbol)
        if entry is not None:
            return entry
        ctx = self._build_context(ship_symbol)
        manual_proc = ManualProcedure(ctx)
        entry = _ProcedureEntry(
            ship_symbol=ship_symbol,
            procedure=manual_proc,
            context=ctx,
            queue=None,
            task=None,
            paused=False,
            passive=True,
            last_state_label=manual_proc.state_label,
        )
        self._entries[ship_symbol] = entry
        return entry

    def _resolve_procedure(self, target: str | ShipProcedure) -> ShipProcedure:
        if not isinstance(target, str):
            return target
        if target.strip().lower() in ("manual", "manual.py"):
            return ManualProcedure()
        from forktraders_tui.procedures.loader import (
            default_procedures_dir,
            load_procedure_from_file,
        )

        filename = target if target.endswith(".py") else f"{target}.py"
        candidates = (
            default_procedures_dir() / filename,
            Path(__file__).resolve().parent / "templates" / filename,
        )
        for path in candidates:
            if path.is_file():
                return load_procedure_from_file(path)
        raise FileNotFoundError(f"Procedure '{target}' not found")

    async def switch_to(
        self,
        ship_symbol: str,
        target: str | ShipProcedure,
        *,
        params: dict[str, Any] | None = None,
    ) -> None:
        """Switch `ship_symbol` to `target` procedure, keeping its shared `ctx`."""
        next_proc = self._resolve_procedure(target)

        async def _do_switch() -> None:
            await self.attach(ship_symbol, next_proc, params=params)

        # Spawn independently so callers running inside the current procedure's task
        # do not cancel themselves mid-await during detach().
        asyncio.get_running_loop().create_task(_do_switch())

    def set_prompt_handler(
        self,
        handler: Callable[[str, dict[str, Any]], Awaitable[Any]] | None,
    ) -> None:
        """Register an async UI prompt callback used by `ProcedureContext.ask_*`."""
        self._prompt_handler = handler

    def get_procedure(self, ship_symbol: str) -> ShipProcedure | None:
        """Return the procedure currently attached to `ship_symbol` (defaults to `ManualProcedure`)."""
        if not ship_symbol:
            return None
        return self._ensure_manual_entry(ship_symbol).procedure

    def is_active(self, ship_symbol: str) -> bool:
        """Return True if `ship_symbol` has an active, non-passive, unpaused procedure."""
        entry = self._entries.get(ship_symbol)
        return bool(entry is not None and not entry.passive and not entry.paused)

    def is_paused(self, ship_symbol: str) -> bool:
        """Return True if `ship_symbol` has a paused non-passive procedure."""
        entry = self._entries.get(ship_symbol)
        return bool(entry is not None and not entry.passive and entry.paused)

    def status_for(self, ship_symbol: str) -> tuple[str | None, str, bool]:
        """Return `(procedure_name, state_label, active)` for `ship_symbol`."""
        entry = self._entries.get(ship_symbol)
        if entry is None or entry.passive:
            return (None, "MANUAL", False)
        if entry.paused:
            return (entry.procedure.name, f"PAUSED ({entry.procedure.state_label})", False)
        return (entry.procedure.name, entry.procedure.state_label, True)

    def get_logs(self, ship_symbol: str) -> list[tuple[str, str, str]]:
        """Return recent `(timestamp, level, message)` log entries for `ship_symbol`."""
        entry = self._entries.get(ship_symbol)
        return list(entry.context.logs) if entry is not None else []

    def _claim_job(self, job_id: str, ship_symbol: str) -> bool:
        owner = self._claimed_jobs.get(job_id)
        if owner is None or owner == ship_symbol:
            self._claimed_jobs[job_id] = ship_symbol
            return True
        return False

    def _release_job(self, job_id: str, ship_symbol: str) -> None:
        if self._claimed_jobs.get(job_id) == ship_symbol:
            self._claimed_jobs.pop(job_id, None)

    def _release_all_jobs_for(self, ship_symbol: str) -> None:
        for job_id, owner in list(self._claimed_jobs.items()):
            if owner == ship_symbol:
                self._claimed_jobs.pop(job_id, None)

    async def fire_ui_event(self, ship_symbol: str, event_name: str) -> bool:
        """Trigger a UI-exposed transition on a `YamlFSM` attached to `ship_symbol`."""
        entry = self._entries.get(ship_symbol)
        if entry is None or not hasattr(entry.procedure, "fire"):
            return False
        if entry.paused:
            entry.paused = False
        fired = await entry.procedure.fire(event_name)  # type: ignore[attr-defined]
        await self._emit_state(entry, active=not entry.paused)
        return bool(fired)

    async def broadcast_signal(
        self, signal: str, *, source_ship: str, **payload: Any
    ) -> None:
        """Deliver a `fleet:<signal>` event to all `YamlFSM` procedures listening for it."""
        fleet_event = f"fleet:{signal}"
        data = {"signal": signal, "ship_symbol": source_ship, **payload}
        for entry in list(self._entries.values()):
            if entry.paused or entry.passive:
                continue
            declared = getattr(entry.procedure, "declared_events", None)
            if callable(declared) and fleet_event in declared():
                await entry.procedure.fire(fleet_event, data)  # type: ignore[attr-defined]
                await self._maybe_emit_state_change(entry)

    async def attach(
        self,
        ship_symbol: str,
        procedure: ShipProcedure,
        *,
        params: dict[str, Any] | None = None,
    ) -> None:
        """Attach `procedure` to `ship_symbol`, replacing any existing procedure."""
        if ship_symbol in self._entries:
            await self._detach_entry(ship_symbol)

        ctx = self._build_context(ship_symbol, params=params)
        is_passive = bool(getattr(procedure, "passive", False))

        if is_passive:
            bind = getattr(procedure, "bind_context", None)
            if callable(bind):
                bind(ctx)
            entry = _ProcedureEntry(
                ship_symbol=ship_symbol,
                procedure=procedure,
                context=ctx,
                queue=None,
                task=None,
                paused=False,
                passive=True,
                last_state_label=procedure.state_label,
            )
            self._entries[ship_symbol] = entry
            await self._emit_state(entry, active=False)
            return

        queue: asyncio.Queue[TuiEvent] = asyncio.Queue()
        entry = _ProcedureEntry(
            ship_symbol=ship_symbol,
            procedure=procedure,
            context=ctx,
            queue=queue,
            task=asyncio.get_running_loop().create_task(self._run_loop(ship_symbol)),
            paused=False,
            passive=False,
            last_state_label=procedure.state_label,
        )
        if hasattr(procedure, "_on_transition_cb"):
            def _notify_transition() -> None:
                try:
                    asyncio.get_running_loop().create_task(
                        self._emit_state(entry, active=not entry.paused)
                    )
                except RuntimeError:
                    pass

            procedure._on_transition_cb = _notify_transition
        self._entries[ship_symbol] = entry
        await self._emit_state(entry, active=True)

    async def _detach_entry(self, ship_symbol: str) -> None:
        """Stop and remove any entry currently registered for `ship_symbol`."""
        entry = self._entries.pop(ship_symbol, None)
        if entry is None:
            return

        entry.context.cancel_scheduled()
        self._release_all_jobs_for(ship_symbol)
        if entry.task is not None:
            entry.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await entry.task

        if entry.passive:
            return

        try:
            await entry.procedure.on_stop(entry.context)
        except Exception:
            logger.exception("on_stop failed for %s (%s)", ship_symbol, entry.procedure.name)

        await self._event_bus.publish(
            ProcedureStateChanged(
                ship_symbol=ship_symbol,
                procedure_name=entry.procedure.name,
                state_label="DETACHED",
                active=False,
            )
        )

    async def detach(self, ship_symbol: str) -> None:
        """Stop any active procedure on `ship_symbol` and return it to passive `manual` mode."""
        await self._detach_entry(ship_symbol)
        self._ensure_manual_entry(ship_symbol)

    async def pause_for_manual(self, ship_symbol: str) -> None:
        """Pause an active procedure before executing a manual ship command."""
        entry = self._entries.get(ship_symbol)
        if entry is None or entry.passive or entry.paused:
            return
        entry.paused = True
        entry.context.cancel_scheduled()
        self._release_all_jobs_for(ship_symbol)
        await self._event_bus.publish(
            ProcedureStateChanged(
                ship_symbol=ship_symbol,
                procedure_name=entry.procedure.name,
                state_label=f"PAUSED ({entry.procedure.state_label})",
                active=False,
            )
        )

    async def resume(self, ship_symbol: str) -> None:
        """Resume a paused procedure on `ship_symbol`."""
        entry = self._entries.get(ship_symbol)
        if entry is None or entry.passive or not entry.paused:
            return
        entry.paused = False
        await self._emit_state(entry, active=True)

    async def shutdown(self) -> None:
        """Detach all procedures and unsubscribe from the EventBus."""
        for unsub in self._unsubscribers:
            unsub()
        self._unsubscribers.clear()
        for ship_symbol in list(self._entries.keys()):
            await self._detach_entry(ship_symbol)

    def _on_bus_event(self, event: TuiEvent) -> None:
        tui_name = next(
            (name for etype, name in _TUI_EVENT_NAMES if isinstance(event, etype)),
            None,
        )
        ship_symbol = getattr(event, "ship_symbol", None)
        for entry in list(self._entries.values()):
            if entry.paused or entry.queue is None:
                continue
            declared = getattr(entry.procedure, "declared_events", None)
            if callable(declared):
                if tui_name and tui_name in declared():
                    entry.queue.put_nowait(event)
                continue
            if isinstance(ship_symbol, str) and ship_symbol == entry.ship_symbol:
                entry.queue.put_nowait(event)

    async def _run_loop(self, ship_symbol: str) -> None:
        # Yield once so self._entries[ship_symbol] is populated before on_start runs.
        await asyncio.sleep(0)
        entry = self._entries.get(ship_symbol)
        if entry is None or entry.queue is None:
            return

        try:
            await entry.procedure.on_start(entry.context)
            await self._maybe_emit_state_change(entry)

            while True:
                event = await entry.queue.get()
                try:
                    if entry.paused:
                        continue
                    await entry.procedure.on_event(event, entry.context)
                    await self._maybe_emit_state_change(entry)
                finally:
                    entry.queue.task_done()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception(
                "Procedure %s on %s crashed", entry.procedure.name, ship_symbol
            )
            entry.context.log(f"Procedure error: {exc}", level="ERROR")
            await self._event_bus.publish(
                ProcedureStateChanged(
                    ship_symbol=ship_symbol,
                    procedure_name=entry.procedure.name,
                    state_label=f"ERROR: {exc}",
                    active=False,
                )
            )

    async def _emit_state(self, entry: _ProcedureEntry, *, active: bool) -> None:
        entry.last_state_label = entry.procedure.state_label
        await self._event_bus.publish(
            ProcedureStateChanged(
                ship_symbol=entry.ship_symbol,
                procedure_name=entry.procedure.name,
                state_label=entry.procedure.state_label,
                active=active,
            )
        )

    async def _maybe_emit_state_change(self, entry: _ProcedureEntry) -> None:
        current_label = entry.procedure.state_label
        if current_label != entry.last_state_label:
            await self._emit_state(entry, active=not entry.paused)
