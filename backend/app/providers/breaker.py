import time
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

import structlog
from redis.asyncio import Redis

from app.config import Settings
from app.providers.base import ErrorClass

logger = structlog.get_logger(__name__)

BREAKER_ERRORS = frozenset({ErrorClass.TIMEOUT, ErrorClass.SERVER_ERROR, ErrorClass.MALFORMED})
MS_PER_SECOND = 1000


class GateState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"
    PROBING = "probing"


class Refusal(StrEnum):
    BREAKER_OPEN = "breaker_open"
    RATE_LIMITED = "rate_limited"


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    probe: bool = False
    refusal: Refusal | None = None
    retry_after: float | None = None


class ProviderGate:
    def __init__(self, redis: Redis, provider: str, settings: Settings) -> None:
        self._redis = redis
        self._provider = provider
        self._failure_threshold = settings.breaker_failure_threshold
        self._failure_window_ms = round(settings.breaker_failure_window_seconds * MS_PER_SECOND)
        self._cooldown_ms = round(settings.breaker_cooldown_seconds * MS_PER_SECOND)
        self._probe_ms = round(settings.breaker_probe_seconds * MS_PER_SECOND)
        prefix = f"moderation:provider:{provider}"
        self._failures_key = f"{prefix}:failures"
        self._tripped_key = f"{prefix}:tripped"
        self._open_key = f"{prefix}:open"
        self._probe_key = f"{prefix}:probe"
        self._paused_key = f"{prefix}:paused"
        self._last_success_key = f"{prefix}:last-success"

    async def acquire(self) -> GateDecision:
        paused_ms = await self._redis.pttl(self._paused_key)
        if paused_ms > 0:
            return GateDecision(
                False, refusal=Refusal.RATE_LIMITED, retry_after=paused_ms / MS_PER_SECOND
            )
        if not await self._redis.exists(self._tripped_key):
            return GateDecision(True)
        open_ms = await self._redis.pttl(self._open_key)
        if open_ms > 0:
            return GateDecision(
                False, refusal=Refusal.BREAKER_OPEN, retry_after=open_ms / MS_PER_SECOND
            )
        if await self._redis.set(self._probe_key, 1, nx=True, px=self._probe_ms):
            logger.info("breaker.probe", provider=self._provider)
            return GateDecision(True, probe=True)
        return GateDecision(False, refusal=Refusal.BREAKER_OPEN)

    async def release_probe(self) -> None:
        await self._redis.delete(self._probe_key)

    async def record_success(self) -> None:
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.delete(self._tripped_key, self._open_key, self._probe_key)
            pipe.delete(self._failures_key)
            pipe.set(self._last_success_key, time.time())
            was_tripped, *_ = await pipe.execute()
        if was_tripped:
            logger.info("breaker.closed", provider=self._provider)

    async def record_failure(self, error_class: ErrorClass) -> None:
        if error_class not in BREAKER_ERRORS:
            return
        if await self._redis.exists(self._tripped_key):
            await self._open(reason="probe failed")
            return
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.incr(self._failures_key)
            pipe.pexpire(self._failures_key, self._failure_window_ms, nx=True)
            failures, _ = await pipe.execute()
        if failures >= self._failure_threshold:
            await self._redis.set(self._tripped_key, 1)
            await self._open(reason=f"{failures} failures in the window")

    async def pause(self, seconds: float) -> None:
        await self._redis.set(self._paused_key, 1, px=max(1, round(seconds * MS_PER_SECOND)))
        logger.warning("provider.paused", provider=self._provider, seconds=seconds)

    async def state(self) -> GateState:
        if not await self._redis.exists(self._tripped_key):
            return GateState.CLOSED
        if await self._redis.exists(self._open_key):
            return GateState.OPEN
        if await self._redis.exists(self._probe_key):
            return GateState.PROBING
        return GateState.HALF_OPEN

    async def last_success_at(self) -> datetime | None:
        value = await self._redis.get(self._last_success_key)
        return None if value is None else datetime.fromtimestamp(float(value), UTC)

    async def _open(self, *, reason: str) -> None:
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.set(self._open_key, 1, px=self._cooldown_ms)
            pipe.delete(self._probe_key)
            await pipe.execute()
        logger.warning(
            "breaker.opened",
            provider=self._provider,
            reason=reason,
            cooldown_seconds=self._cooldown_ms / MS_PER_SECOND,
        )


class ProviderGates:
    def __init__(self, redis: Redis, settings: Settings) -> None:
        self._redis = redis
        self._settings = settings
        self._gates: dict[str, ProviderGate] = {}

    def for_provider(self, provider: str) -> ProviderGate:
        if provider not in self._gates:
            self._gates[provider] = ProviderGate(self._redis, provider, self._settings)
        return self._gates[provider]
