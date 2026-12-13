"""Socket.IO AsyncServer for SpaceTraders /v2/my/socket.io."""

from __future__ import annotations

import json
from typing import Any

import socketio
from socketio.exceptions import ConnectionRefusedError as SIOConnectionRefusedError

from forktraders.domain.errors import AppError
from forktraders.services.auth_service import AuthService


def system_room(system_symbol: str) -> str:
    """Return the Socket.IO room name for a star system."""
    return f"system:{system_symbol.strip().upper()}"


def _extract_bearer_token(value: str | None) -> str | None:
    if not value:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if stripped.lower().startswith("bearer "):
        token = stripped[7:].strip()
        return token or None
    return stripped


def _extract_token_from_handshake(
    environ: dict[str, Any] | None,
    auth: dict[str, Any] | None,
) -> str | None:
    """Extract an AgentToken from Socket.IO auth payload or HTTP Authorization header."""
    if isinstance(auth, dict):
        raw = auth.get("token")
        if isinstance(raw, str):
            token = _extract_bearer_token(raw)
            if token:
                return token

    if isinstance(environ, dict):
        http_auth = environ.get("HTTP_AUTHORIZATION")
        if isinstance(http_auth, str):
            token = _extract_bearer_token(http_auth)
            if token:
                return token

        asgi_scope = environ.get("asgi.scope")
        if isinstance(asgi_scope, dict):
            headers = asgi_scope.get("headers") or []
            for header_name, header_val in headers:
                name_str = (
                    header_name.decode("latin-1").lower()
                    if isinstance(header_name, (bytes, bytearray))
                    else str(header_name).lower()
                )
                if name_str == "authorization":
                    val_str = (
                        header_val.decode("latin-1")
                        if isinstance(header_val, (bytes, bytearray))
                        else str(header_val)
                    )
                    token = _extract_bearer_token(val_str)
                    if token:
                        return token

    return None


def _parse_payload(data: Any) -> dict[str, Any] | None:
    if isinstance(data, dict):
        return data
    if isinstance(data, str):
        try:
            parsed = json.loads(data)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return None
    return None


def create_socketio_server(
    auth_service: AuthService,
    *,
    cors_allowed_origins: str | list[str] = "*",
) -> socketio.AsyncServer:
    """Create and configure a python-socketio AsyncServer with in-memory manager."""
    sio = socketio.AsyncServer(
        async_mode="asgi",
        cors_allowed_origins=cors_allowed_origins,
    )

    @sio.event
    async def connect(
        sid: str,
        environ: dict[str, Any],
        auth: dict[str, Any] | None = None,
    ) -> bool:
        token = _extract_token_from_handshake(environ, auth)
        if not token:
            raise SIOConnectionRefusedError("Missing authentication token")

        try:
            claims = await auth_service.verify_agent_token(token)
        except AppError as exc:
            raise SIOConnectionRefusedError(exc.message) from exc

        await sio.save_session(
            sid,
            {
                "agent_symbol": claims.agent_symbol,
                "account_id": claims.account_id,
            },
        )
        return True

    @sio.event
    async def disconnect(sid: str) -> None:  # noqa: ARG001
        return None

    async def _handle_subscription(
        sid: str,
        data: Any,
        default_action: str | None = None,
    ) -> dict[str, Any]:
        payload = _parse_payload(data)
        if payload is None:
            return {"status": "error", "message": "Invalid payload; expected JSON object"}

        action = payload.get("action", default_action)
        system_symbol = payload.get("systemSymbol")

        if action not in ("subscribe", "unsubscribe"):
            return {
                "status": "error",
                "message": "Invalid action; expected 'subscribe' or 'unsubscribe'",
            }
        if not isinstance(system_symbol, str) or not system_symbol.strip():
            return {"status": "error", "message": "Missing or invalid systemSymbol"}

        normalized_symbol = system_symbol.strip().upper()
        room = system_room(normalized_symbol)

        if action == "subscribe":
            await sio.enter_room(sid, room)
            return {
                "status": "subscribed",
                "systemSymbol": normalized_symbol,
                "room": room,
            }

        await sio.leave_room(sid, room)
        return {
            "status": "unsubscribed",
            "systemSymbol": normalized_symbol,
            "room": room,
        }

    @sio.event
    async def message(sid: str, data: Any) -> dict[str, Any]:
        return await _handle_subscription(sid, data)

    @sio.event
    async def subscribe(sid: str, data: Any) -> dict[str, Any]:
        return await _handle_subscription(sid, data, default_action="subscribe")

    @sio.event
    async def unsubscribe(sid: str, data: Any) -> dict[str, Any]:
        return await _handle_subscription(sid, data, default_action="unsubscribe")

    return sio


def create_socketio_asgi_app(
    sio: socketio.AsyncServer,
    other_asgi_app: Any = None,
    socketio_path: str = "v2/my/socket.io",
) -> socketio.ASGIApp:
    """Wrap the AsyncServer into an ASGIApp mounted at the SpaceTraders Socket.IO path."""
    return socketio.ASGIApp(
        sio,
        other_asgi_app=other_asgi_app,
        socketio_path=socketio_path,
    )
