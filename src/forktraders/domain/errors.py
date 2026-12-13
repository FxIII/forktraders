"""Domain error codes and AppError exception."""

from enum import IntEnum
from typing import Any


class ErrorCode(IntEnum):
    # General / HTTP / Auth (4000-4199)
    COOLDOWN_CONFLICT = 4000
    WAYPOINT_NO_ACCESS = 4001
    TOKEN_EMPTY = 4100
    TOKEN_MISSING_SUBJECT = 4101
    TOKEN_INVALID_SUBJECT = 4102
    TOKEN_MISSING_IDENTIFIER = 4103
    TOKEN_INVALID_IDENTIFIER = 4104
    AGENT_NOT_FOUND = 4105
    ACCOUNT_NOT_FOUND = 4106
    TOKEN_EXPIRED = 4107
    TOKEN_RESET_MISMATCH = 4108
    TOKEN_VERSION_REVOKED = 4109
    AGENT_SYMBOL_CONFLICT = 4111

    # Fleet & Navigation (4200-4299)
    NAVIGATE_IN_TRANSIT = 4200
    NAVIGATE_INVALID_DESTINATION = 4201
    NAVIGATE_OUTSIDE_SYSTEM = 4202
    NAVIGATE_INSUFFICIENT_FUEL = 4203
    NAVIGATE_SAME_DESTINATION = 4204
    SHIP_IN_TRANSIT = 4214
    SHIP_NOT_IN_ORBIT = 4216
    SHIP_NOT_DOCKED = 4217
    SHIP_CARGO_EXCEEDS_LIMIT = 4219
    SHIP_CARGO_MISSING = 4220
    SHIP_MISSING_MOUNT = 4226
    SHIP_MISSING_MODULE = 4227
    WAYPOINT_CHARTED = 4230
    JUMP_GATE_UNDER_CONSTRUCTION = 4236
    JUMP_GATE_NOT_CONNECTED = 4237
    MARKET_INSUFFICIENT_CREDITS = 4600
    MARKET_TRADE_GOOD_NOT_FOUND = 4601
    MARKET_TRADE_VOLUME_EXCEEDED = 4604

    # Contracts (4500-4599)
    CONTRACT_ALREADY_ACCEPTED = 4500
    CONTRACT_NOT_ACCEPTED = 4501
    CONTRACT_ALREADY_FULFILLED = 4502
    CONTRACT_EXPIRED = 4503
    CONTRACT_LIMIT_REACHED = 4510

    # Generic / Rate limit
    RATE_LIMIT_EXCEEDED = 4290
    CONCURRENCY_CONFLICT = 4090
    NOT_FOUND = 4040
    VALIDATION_ERROR = 4220


class AppError(Exception):
    """Domain/protocol error mapped to SpaceTraders {"error": {"message", "code", "data"}}."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        status_code: int = 400,
        data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.data = data
