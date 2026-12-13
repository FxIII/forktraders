"""FastAPI dependencies for authentication and rate limiting."""

import hashlib

from fastapi import Request, Response

from forktraders.domain.errors import AppError, ErrorCode
from forktraders.services.auth_service import AccountClaims, AgentClaims, AuthService
from forktraders.services.rate_limiter import RateLimiter, RateLimitResult


class _RateLimitError(AppError):
    """AppError carrying HTTP rate-limit headers for 429 responses."""

    def __init__(self, result: RateLimitResult) -> None:
        super().__init__(
            code=ErrorCode.RATE_LIMIT_EXCEEDED,
            message="You have reached your API rate limit.",
            status_code=429,
            data={"retryAfter": result.retry_after},
        )
        self.headers = result.headers()


def _get_auth_service(request: Request) -> AuthService:
    auth_service = getattr(request.app.state, "auth_service", None)
    if isinstance(auth_service, AuthService):
        return auth_service
    auth_service = AuthService(request.app.state.settings, request.app.state.db)
    request.app.state.auth_service = auth_service
    return auth_service


def _get_rate_limiter(request: Request) -> RateLimiter:
    limiter = getattr(request.app.state, "rate_limiter", None)
    if isinstance(limiter, RateLimiter):
        return limiter
    settings = request.app.state.settings
    limiter = RateLimiter(
        burst=settings.rate_limit_burst,
        rate_per_second=settings.rate_limit_per_second,
    )
    request.app.state.rate_limiter = limiter
    return limiter


def _extract_bearer_token(request: Request, *, required: bool) -> str | None:
    auth_header = request.headers.get("Authorization")
    if auth_header is None:
        if required:
            raise AppError(
                ErrorCode.TOKEN_EMPTY,
                "Missing Authorization header",
                status_code=401,
            )
        return None

    parts = auth_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AppError(
            ErrorCode.TOKEN_EMPTY,
            "Invalid Authorization header; expected 'Bearer <token>'",
            status_code=401,
        )
    return parts[1].strip()


async def rate_limit(request: Request, response: Response) -> RateLimitResult:
    """Enforce per-IP and per-token rate limiting and attach X-RateLimit-* headers."""
    limiter = _get_rate_limiter(request)
    client_ip = request.client.host if request.client else "unknown"

    token_key: str | None = None
    auth_header = request.headers.get("Authorization")
    if auth_header:
        token_key = hashlib.sha256(auth_header.encode("utf-8")).hexdigest()[:16]

    result = limiter.check(ip=client_ip, token_key=token_key)
    if not result.allowed:
        raise _RateLimitError(result)

    for key, value in result.headers().items():
        response.headers[key] = value
    return result


async def require_account_token(request: Request) -> AccountClaims:
    """Require a valid AccountToken Bearer JWT."""
    token = _extract_bearer_token(request, required=True)
    assert token is not None
    return await _get_auth_service(request).verify_account_token(token)


async def require_agent_token(request: Request) -> AgentClaims:
    """Require a valid AgentToken Bearer JWT."""
    token = _extract_bearer_token(request, required=True)
    assert token is not None
    return await _get_auth_service(request).verify_agent_token(token)


async def require_agent_or_account_token(request: Request) -> AgentClaims | AccountClaims:
    """Require either a valid AgentToken or AccountToken Bearer JWT."""
    token = _extract_bearer_token(request, required=True)
    assert token is not None
    return await _get_auth_service(request).verify_agent_or_account_token(token)


async def optional_agent_token(request: Request) -> AgentClaims | None:
    """Allow anonymous access, or validate an AgentToken fail-fast with 401 if provided."""
    token = _extract_bearer_token(request, required=False)
    if token is None:
        return None
    return await _get_auth_service(request).verify_agent_token(token)
