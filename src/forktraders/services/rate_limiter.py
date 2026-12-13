"""In-memory token bucket rate limiter per IP and per token."""

from collections.abc import Callable
from dataclasses import dataclass
import math
import time


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    """Outcome of a rate-limit check with HTTP header values."""

    allowed: bool
    limit: int
    remaining: int
    reset_after: int
    retry_after: int

    def headers(self) -> dict[str, str]:
        """Return standard X-RateLimit-* headers (and Retry-After when throttled)."""
        hdrs = {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(self.remaining),
            "X-RateLimit-Reset": str(self.reset_after),
        }
        if not self.allowed:
            hdrs["Retry-After"] = str(max(1, self.retry_after))
        return hdrs


@dataclass(slots=True)
class _Bucket:
    tokens: float
    last_refill: float


class RateLimiter:
    """Token-bucket rate limiter keyed by client IP and optional auth token."""

    def __init__(
        self,
        burst: int = 10,
        rate_per_second: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._burst = max(1, burst)
        self._rate = max(0.01, rate_per_second)
        self._clock = clock
        self._buckets: dict[str, _Bucket] = {}

    def _refill(self, key: str, now: float) -> _Bucket:
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = _Bucket(tokens=float(self._burst), last_refill=now)
            self._buckets[key] = bucket
            return bucket
        elapsed = max(0.0, now - bucket.last_refill)
        bucket.tokens = min(float(self._burst), bucket.tokens + elapsed * self._rate)
        bucket.last_refill = now
        return bucket

    def check(self, ip: str, token_key: str | None = None) -> RateLimitResult:
        """Consume one token from the IP bucket (and token bucket if provided)."""
        now = self._clock()
        keys = [f"ip:{ip}"]
        if token_key:
            keys.append(f"tok:{token_key}")

        buckets = [self._refill(k, now) for k in keys]
        min_tokens = min(b.tokens for b in buckets)

        if min_tokens < 1.0:
            deficit = 1.0 - min_tokens
            retry_after = max(1, math.ceil(deficit / self._rate))
            reset_after = max(1, math.ceil((self._burst - min_tokens) / self._rate))
            return RateLimitResult(
                allowed=False,
                limit=self._burst,
                remaining=0,
                reset_after=reset_after,
                retry_after=retry_after,
            )

        for b in buckets:
            b.tokens -= 1.0

        remaining = max(0, int(math.floor(min(b.tokens for b in buckets))))
        reset_after = max(0, math.ceil((self._burst - min(b.tokens for b in buckets)) / self._rate))
        return RateLimitResult(
            allowed=True,
            limit=self._burst,
            remaining=remaining,
            reset_after=reset_after,
            retry_after=0,
        )
