from dataclasses import dataclass
from enum import StrEnum

import structlog
from redis.asyncio import Redis

from app.config import Settings
from app.providers.base import ErrorClass

logger = structlog.get_logger(__name__)

BREAKER_ERRORS = frozenset({ErrorClass.TIMEOUT, ErrorClass.SERVER_ERROR, ErrorClass.MALFORMED})
MILLISECONDS = 1000


class GateState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class Refusal(StrEnum):
    BREAKER_OPEN = "breaker_open"
    RATE_LIMITED = "rate_limited"


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    refusal: Refusal | None = None
    retry_after: float | None = None


ALLOWED = GateDecision(allowed=True)


class ProviderGate:
    """Circuit breaker and rate-limit pause for one provider, shared by every worker through Redis.

    After `failure_threshold` timeouts, 5xx or malformed answers inside the failure window the
    breaker opens and no call is made for `cooldown`. Then a single probe call is let through:
    success closes the breaker, failure opens it again. A 429 pauses all calls for Retry-After.
    """

    def __init__(
        self,
        redis: Redis,
        provider: str,
        *,
        failure_threshold: int,
        failure_window_seconds: float,
        cooldown_seconds: float,
    ) -> None:
        self._redis = redis
        self._provider = provider
        self._failure_threshold = failure_threshold
        self._failure_window_ms = round(failure_window_seconds * MILLISECONDS)
        self._cooldown_ms = round(cooldown_seconds * MILLISECONDS)
        prefix = f"moderation:provider:{provider}"
        self._failures_key = f"{prefix}:failures"
        self._tripped_key = f"{prefix}:tripped"
        self._open_key = f"{prefix}:open"
        self._probe_key = f"{prefix}:probe"
        self._paused_key = f"{prefix}:paused"

    @property
    def provider(self) -> str:
        return self._provider

    async def acquire(self) -> GateDecision:
        paused_ms = await self._redis.pttl(self._paused_key)
        if paused_ms > 0:
            return GateDecision(False, Refusal.RATE_LIMITED, paused_ms / MILLISECONDS)
        if not await self._redis.exists(self._tripped_key):
            return ALLOWED
        open_ms = await self._redis.pttl(self._open_key)
        if open_ms > 0:
            return GateDecision(False, Refusal.BREAKER_OPEN, open_ms / MILLISECONDS)
        if await self._redis.set(self._probe_key, 1, nx=True, px=self._cooldown_ms):
            logger.info("breaker.probe", provider=self._provider)
            return ALLOWED
        return GateDecision(False, Refusal.BREAKER_OPEN, self._cooldown_ms / MILLISECONDS)

    async def record_success(self) -> None:
        was_tripped = await self._redis.delete(self._tripped_key, self._open_key, self._probe_key)
        await self._redis.delete(self._failures_key)
        if was_tripped:
            logger.info("breaker.closed", provider=self._provider)

    async def record_failure(self, error_class: ErrorClass) -> None:
        if error_class not in BREAKER_ERRORS:
            return
        if await self._redis.exists(self._tripped_key):
            await self._open(reason="probe failed")
            return
        failures = await self._redis.incr(self._failures_key)
        if failures == 1:
            await self._redis.pexpire(self._failures_key, self._failure_window_ms)
        if failures >= self._failure_threshold:
            await self._redis.set(self._tripped_key, 1)
            await self._open(reason=f"{failures} failures in the window")

    async def pause(self, seconds: float) -> None:
        await self._redis.set(self._paused_key, 1, px=max(1, round(seconds * MILLISECONDS)))
        logger.warning("provider.paused", provider=self._provider, seconds=seconds)

    async def state(self) -> GateState:
        if not await self._redis.exists(self._tripped_key):
            return GateState.CLOSED
        if await self._redis.exists(self._open_key):
            return GateState.OPEN
        return GateState.HALF_OPEN

    async def _open(self, *, reason: str) -> None:
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.set(self._open_key, 1, px=self._cooldown_ms)
            pipe.delete(self._probe_key)
            await pipe.execute()
        logger.warning(
            "breaker.opened",
            provider=self._provider,
            reason=reason,
            cooldown_seconds=self._cooldown_ms / MILLISECONDS,
        )


class ProviderGates:
    def __init__(self, redis: Redis, settings: Settings) -> None:
        self._redis = redis
        self._settings = settings
        self._gates: dict[str, ProviderGate] = {}

    def for_provider(self, provider: str) -> ProviderGate:
        if provider not in self._gates:
            self._gates[provider] = ProviderGate(
                self._redis,
                provider,
                failure_threshold=self._settings.breaker_failure_threshold,
                failure_window_seconds=self._settings.breaker_failure_window_seconds,
                cooldown_seconds=self._settings.breaker_cooldown_seconds,
            )
        return self._gates[provider]
