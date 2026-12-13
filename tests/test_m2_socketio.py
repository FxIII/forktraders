"""Unit and integration tests for M2 Socket.IO server and departure publisher."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
import socketio
from socketio.exceptions import ConnectionRefusedError as SIOConnectionRefusedError
from surrealdb import AsyncSurreal

from forktraders.api.socketio import (
    DeparturePublisher,
    NoOpDeparturePublisher,
    SocketIODeparturePublisher,
    create_socketio_asgi_app,
    create_socketio_server,
    system_room,
)
from forktraders.config import AppSettings
from forktraders.db.client import record_id
from forktraders.services.auth_service import AuthService


async def _seed_auth_state(
    db: AsyncSurreal,
    *,
    account_id: str = "acc_test_1",
    agent_symbol: str = "BADGER",
    reset_id: str = "reset-2026-01",
    reset_date: str = "2026-01-01",
    token_version: int = 1,
) -> None:
    """Seed minimal server_state, account, and agent records in mem:// SurrealDB."""
    await db.query(
        """
        UPSERT $server_id CONTENT {
            reset_id: $reset_id,
            reset_date: $reset_date,
            next_reset: '2026-02-01',
            reset_frequency: 'monthly',
            status: 'online',
            version: 'v2.3.0',
            description: 'Test server',
            announcements: [],
            links: [],
            last_market_update: time::now()
        };
        UPSERT $account_id CONTENT {
            email: 'test@example.com',
            token_jti: 'jti-1',
            created_at: time::now()
        };
        UPSERT $agent_id CONTENT {
            account: $account_id,
            symbol: $agent_symbol,
            headquarters: 'X1-TEST-A1',
            credits: 175000,
            starting_faction: 'COSMIC',
            ship_count: 1,
            chart_count: 0,
            token_version: $token_version,
            reset_id: $reset_id,
            created_at: time::now(),
            version: 1
        };
        """,
        {
            "server_id": record_id("server_state", "active"),
            "account_id": record_id("account", account_id),
            "agent_id": record_id("agent", agent_symbol),
            "agent_symbol": agent_symbol,
            "reset_id": reset_id,
            "reset_date": reset_date,
            "token_version": token_version,
        },
    )


class _DummyEioSocket:
    """Minimal in-memory engine.io socket stub for AsyncServer session storage."""

    def __init__(self) -> None:
        self.session: dict[str, Any] = {}
        self.closed: bool = False


async def _connect_client(
    sio: socketio.AsyncServer,
    eio_sid: str,
    environ: dict[str, Any] | None = None,
    auth: dict[str, Any] | None = None,
) -> str:
    """Simulate a Socket.IO client handshake through AsyncServer's connect handler."""
    sio.eio.sockets[eio_sid] = _DummyEioSocket()
    sid = await sio.manager.connect(eio_sid, "/")
    handler = sio.handlers["/"]["connect"]
    try:
        result = await handler(sid, environ or {}, auth)
        if result is False:
            await sio.manager.disconnect(sid, "/")
            sio.eio.sockets.pop(eio_sid, None)
            raise SIOConnectionRefusedError("Connection rejected")
    except Exception:
        await sio.manager.disconnect(sid, "/")
        sio.eio.sockets.pop(eio_sid, None)
        raise
    return sid


async def test_connect_with_valid_agent_token_in_auth(
    test_settings: AppSettings,
    surreal_db: AsyncSurreal,
) -> None:
    await _seed_auth_state(surreal_db)
    auth_service = AuthService(test_settings, surreal_db)
    token = auth_service.issue_agent_token(
        agent_symbol="BADGER",
        account_id="acc_test_1",
        reset_id="reset-2026-01",
        reset_date="2026-01-01",
        token_version=1,
    )
    sio = create_socketio_server(auth_service)

    sid = await _connect_client(sio, "eio-1", auth={"token": token})

    session = await sio.get_session(sid)
    assert session["agent_symbol"] == "BADGER"
    assert session["account_id"] == "acc_test_1"


async def test_connect_with_valid_agent_token_in_headers(
    test_settings: AppSettings,
    surreal_db: AsyncSurreal,
) -> None:
    await _seed_auth_state(surreal_db)
    auth_service = AuthService(test_settings, surreal_db)
    token = auth_service.issue_agent_token(
        agent_symbol="BADGER",
        account_id="acc_test_1",
        reset_id="reset-2026-01",
        reset_date="2026-01-01",
        token_version=1,
    )
    sio = create_socketio_server(auth_service)

    # 1. HTTP_AUTHORIZATION in environ
    sid_http = await _connect_client(
        sio,
        "eio-http",
        environ={"HTTP_AUTHORIZATION": f"Bearer {token}"},
    )
    assert (await sio.get_session(sid_http))["agent_symbol"] == "BADGER"

    # 2. ASGI scope headers
    sid_asgi = await _connect_client(
        sio,
        "eio-asgi",
        environ={
            "asgi.scope": {
                "headers": [(b"authorization", f"Bearer {token}".encode("latin-1"))]
            }
        },
    )
    assert (await sio.get_session(sid_asgi))["agent_symbol"] == "BADGER"


async def test_connect_rejected_for_invalid_tokens(
    test_settings: AppSettings,
    surreal_db: AsyncSurreal,
) -> None:
    await _seed_auth_state(surreal_db, token_version=2)
    auth_service = AuthService(test_settings, surreal_db)
    sio = create_socketio_server(auth_service)

    # Missing token
    with pytest.raises(SIOConnectionRefusedError):
        await _connect_client(sio, "sid-missing")

    # Malformed token
    with pytest.raises(SIOConnectionRefusedError):
        await _connect_client(sio, "sid-bad", auth={"token": "not-a-jwt"})

    # AccountToken instead of AgentToken
    account_token = auth_service.issue_account_token("acc_test_1")
    with pytest.raises(SIOConnectionRefusedError):
        await _connect_client(sio, "sid-account", auth={"token": account_token})

    # Expired AgentToken
    expired_token = auth_service.issue_agent_token(
        agent_symbol="BADGER",
        account_id="acc_test_1",
        reset_id="reset-2026-01",
        reset_date="2026-01-01",
        token_version=2,
        expires_in_seconds=-10,
    )
    with pytest.raises(SIOConnectionRefusedError):
        await _connect_client(sio, "sid-expired", auth={"token": expired_token})

    # Reset mismatch
    wrong_reset_token = auth_service.issue_agent_token(
        agent_symbol="BADGER",
        account_id="acc_test_1",
        reset_id="reset-old",
        reset_date="2025-12-01",
        token_version=2,
    )
    with pytest.raises(SIOConnectionRefusedError):
        await _connect_client(sio, "sid-reset", auth={"token": wrong_reset_token})

    # Revoked token_version (agent has token_version=2, token has 1)
    revoked_token = auth_service.issue_agent_token(
        agent_symbol="BADGER",
        account_id="acc_test_1",
        reset_id="reset-2026-01",
        reset_date="2026-01-01",
        token_version=1,
    )
    with pytest.raises(SIOConnectionRefusedError):
        await _connect_client(sio, "sid-revoked", auth={"token": revoked_token})


async def test_subscribe_and_unsubscribe_rooms(
    test_settings: AppSettings,
    surreal_db: AsyncSurreal,
) -> None:
    await _seed_auth_state(surreal_db)
    auth_service = AuthService(test_settings, surreal_db)
    token = auth_service.issue_agent_token(
        agent_symbol="BADGER",
        account_id="acc_test_1",
        reset_id="reset-2026-01",
        reset_date="2026-01-01",
        token_version=1,
    )
    sio = create_socketio_server(auth_service)
    sid = await _connect_client(sio, "eio-sub", auth={"token": token})

    message_handler = sio.handlers["/"]["message"]
    subscribe_handler = sio.handlers["/"]["subscribe"]
    unsubscribe_handler = sio.handlers["/"]["unsubscribe"]

    # Subscribe via `message` event with dict payload
    res = await message_handler(
        sid, {"action": "subscribe", "systemSymbol": "x1-df55"}
    )
    assert res == {
        "status": "subscribed",
        "systemSymbol": "X1-DF55",
        "room": "system:X1-DF55",
    }
    assert system_room("X1-DF55") in sio.rooms(sid)

    # Unsubscribe via `message` event with JSON string payload
    res = await message_handler(
        sid,
        json.dumps({"action": "unsubscribe", "systemSymbol": "X1-DF55"}),
    )
    assert res == {
        "status": "unsubscribed",
        "systemSymbol": "X1-DF55",
        "room": "system:X1-DF55",
    }
    assert system_room("X1-DF55") not in sio.rooms(sid)

    # Subscribe and unsubscribe via dedicated `subscribe` / `unsubscribe` events
    res = await subscribe_handler(sid, {"systemSymbol": "X1-ALPHA"})
    assert res["status"] == "subscribed"
    assert "system:X1-ALPHA" in sio.rooms(sid)

    res = await unsubscribe_handler(sid, {"systemSymbol": "X1-ALPHA"})
    assert res["status"] == "unsubscribed"
    assert "system:X1-ALPHA" not in sio.rooms(sid)

    # Invalid payloads return error without raising
    err_action = await message_handler(
        sid, {"action": "invalid", "systemSymbol": "X1-ALPHA"}
    )
    assert err_action["status"] == "error"

    err_symbol = await message_handler(sid, {"action": "subscribe"})
    assert err_symbol["status"] == "error"


async def test_departure_publisher_emits_to_system_room(
    test_settings: AppSettings,
    surreal_db: AsyncSurreal,
) -> None:
    await _seed_auth_state(surreal_db)
    auth_service = AuthService(test_settings, surreal_db)
    sio = create_socketio_server(auth_service)

    publisher = SocketIODeparturePublisher(sio)
    assert isinstance(publisher, DeparturePublisher)

    noop = NoOpDeparturePublisher()
    assert isinstance(noop, DeparturePublisher)
    await noop.publish_departure("X1-DF55", {"shipSymbol": "BADGER-1"})

    sio.emit = AsyncMock()  # type: ignore[method-assign]
    payload = {
        "shipSymbol": "BADGER-1",
        "destination": "X1-DF55-B2",
        "arrival": "2026-01-01T00:05:00Z",
    }
    await publisher.publish_departure("x1-df55", payload)

    sio.emit.assert_awaited_once_with(
        "systems.X1-DF55.departure",
        payload,
        room="system:X1-DF55",
    )


def test_create_socketio_asgi_app(
    test_settings: AppSettings,
    surreal_db: AsyncSurreal,
) -> None:
    auth_service = AuthService(test_settings, surreal_db)
    sio = create_socketio_server(auth_service)
    asgi_app = create_socketio_asgi_app(sio)
    assert isinstance(asgi_app, socketio.ASGIApp)
    assert asgi_app.engineio_path == "/v2/my/socket.io/"
