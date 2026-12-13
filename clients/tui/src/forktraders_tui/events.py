"""Async EventBus and immutable event types for ForkTraders TUI."""

from __future__ import annotations

import inspect
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, TypeVar

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ShipArrived:
    """Emitted when a ship finishes transit and arrives at its destination."""

    ship_symbol: str
    waypoint_symbol: str = ""
    ship: dict[str, Any] | None = None
    timestamp: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class CooldownReady:
    """Emitted when a ship's reactor cooldown expires."""

    ship_symbol: str
    ship: dict[str, Any] | None = None
    timestamp: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class ShipUpdated:
    """Emitted when a ship's state is refreshed or mutated."""

    ship_symbol: str
    ship: dict[str, Any]
    timestamp: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class AgentUpdated:
    """Emitted when the authenticated agent's state changes."""

    agent: dict[str, Any]
    timestamp: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class MarketUpdated:
    """Emitted when market data for a waypoint is fetched or updated."""

    system_symbol: str
    waypoint_symbol: str
    market: dict[str, Any]
    timestamp: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class ShipyardUpdated:
    """Emitted when shipyard data for a waypoint is fetched or updated."""

    system_symbol: str
    waypoint_symbol: str
    shipyard: dict[str, Any]
    timestamp: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class ContractUpdated:
    """Emitted when an agent contract is created, accepted, delivered, or fulfilled."""

    contract_id: str
    contract: dict[str, Any]
    timestamp: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class SocketDeparture:
    """Emitted when a Socket.IO `systems.{sys}.departure` broadcast arrives."""

    system_symbol: str
    payload: dict[str, Any]
    timestamp: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class ApiErrorEvent:
    """Emitted when an API request fails."""

    message: str
    status_code: int = 0
    code: int | None = None
    ship_symbol: str | None = None
    data: dict[str, Any] | None = None
    timestamp: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class ProcedureStateChanged:
    """Emitted when a ship's attached procedure changes state or is attached/detached."""

    ship_symbol: str
    procedure_name: str | None
    state_label: str
    active: bool
    timestamp: datetime = field(default_factory=_utc_now)


@dataclass(frozen=True, slots=True)
class LogMessage:
    """Emitted to append a line to the TUI comms log."""

    message: str
    level: str = "INFO"
    source: str = "SYSTEM"
    timestamp: datetime = field(default_factory=_utc_now)


type TuiEvent = (
    ShipArrived
    | CooldownReady
    | ShipUpdated
    | AgentUpdated
    | MarketUpdated
    | ShipyardUpdated
    | ContractUpdated
    | SocketDeparture
    | ApiErrorEvent
    | ProcedureStateChanged
    | LogMessage
)

EventT = TypeVar("EventT")
type EventHandler[T] = Callable[[T], Awaitable[None] | None]


class EventBus:
    """In-process async pub/sub event bus."""

    def __init__(self) -> None:
        self._subscribers: dict[type[Any] | None, list[EventHandler[Any]]] = defaultdict(list)

    def subscribe(
        self,
        event_type: type[EventT] | None,
        handler: EventHandler[EventT],
    ) -> Callable[[], None]:
        """Subscribe `handler` to `event_type` (or `None` for all events). Returns an unsubscribe callback."""
        handlers = self._subscribers[event_type]
        if handler not in handlers:
            handlers.append(handler)
        return lambda: self.unsubscribe(event_type, handler)

    def subscribe_all(self, handler: EventHandler[TuiEvent]) -> Callable[[], None]:
        """Subscribe `handler` to every published event."""
        return self.subscribe(None, handler)

    def unsubscribe(
        self,
        event_type: type[Any] | None,
        handler: EventHandler[Any],
    ) -> None:
        """Remove `handler` from `event_type` subscribers if present."""
        handlers = self._subscribers.get(event_type)
        if handlers and handler in handlers:
            handlers.remove(handler)

    async def publish(self, event: TuiEvent) -> None:
        """Publish `event` to matching typed subscribers and wildcard subscribers."""
        targets = list(self._subscribers.get(type(event), ())) + list(
            self._subscribers.get(None, ())
        )
        for handler in targets:
            try:
                result = handler(event)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception("EventBus handler %r failed for %s", handler, type(event).__name__)

    def clear(self) -> None:
        """Remove all registered subscribers."""
        self._subscribers.clear()
