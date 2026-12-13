"""Departure event publisher for Socket.IO system rooms."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

import socketio

from forktraders.api.socketio.server import system_room


@runtime_checkable
class DeparturePublisher(Protocol):
    """Protocol for publishing ship departure events post-commit."""

    async def publish_departure(
        self,
        system_symbol: str,
        payload: dict[str, Any],
    ) -> None: ...


class SocketIODeparturePublisher:
    """Emits `systems.{systemSymbol}.departure` to room `system:{systemSymbol}`."""

    def __init__(self, sio: socketio.AsyncServer) -> None:
        self._sio = sio

    async def publish_departure(
        self,
        system_symbol: str,
        payload: dict[str, Any],
    ) -> None:
        normalized = system_symbol.strip().upper()
        event_name = f"systems.{normalized}.departure"
        room = system_room(normalized)
        await self._sio.emit(event_name, payload, room=room)


class NoOpDeparturePublisher:
    """No-op publisher for contexts where real-time emission is disabled."""

    async def publish_departure(
        self,
        system_symbol: str,
        payload: dict[str, Any],
    ) -> None:
        return None
