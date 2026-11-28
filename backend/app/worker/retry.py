import secrets
from dataclasses import dataclass

from app.config import Settings
from app.providers.base import ErrorClass
from app.screening.reasons import SystemReason

UNEXPECTED_ERROR = "unexpected"

HOLD_REASONS: dict[ErrorClass, tuple[SystemReason, bool]] = {
    ErrorClass.TIMEOUT: (SystemReason.PROVIDER_TIMEOUT, True),
    ErrorClass.RATE_LIMITED: (SystemReason.PROVIDER_RATE_LIMITED, True),
    ErrorClass.SERVER_ERROR: (SystemReason.PROVIDER_UNAVAILABLE, True),
    ErrorClass.MALFORMED: (SystemReason.PROVIDER_MALFORMED_RESPONSE, False),
    ErrorClass.CLIENT_ERROR: (SystemReason.PROVIDER_REJECTED_REQUEST, False),
}


@dataclass(frozen=True)
class RetryLater:
    delay_seconds: float


@dataclass(frozen=True)
class GiveUp:
    reason: SystemReason
    recoverable: bool


class RetryPolicy:
    """How often each kind of provider failure is retried before the media is held.

    Timeouts are retried least because the provider may have scored the frames anyway. Rate limits
    wait for Retry-After. Server errors back off exponentially. Malformed answers and rejected
    requests are not retried: asking again would most likely pay for the same broken result.
    """

    def __init__(self, settings: Settings) -> None:
        self._limits = {
            ErrorClass.TIMEOUT: settings.retry_max_timeout,
            ErrorClass.RATE_LIMITED: settings.retry_max_rate_limited,
            ErrorClass.SERVER_ERROR: settings.retry_max_server_error,
            ErrorClass.MALFORMED: settings.retry_max_malformed,
            ErrorClass.CLIENT_ERROR: 0,
        }
        self._unexpected_limit = settings.retry_max_unexpected
        self._base = settings.retry_backoff_base_seconds
        self._cap = settings.retry_backoff_max_seconds
        self._default_retry_after = settings.rate_limit_default_retry_after_seconds
        self._jitter = secrets.SystemRandom()

    def after_provider_failure(
        self, error_class: ErrorClass, failures: int, retry_after: float | None
    ) -> RetryLater | GiveUp:
        if failures > self._limits[error_class]:
            reason, recoverable = HOLD_REASONS[error_class]
            return GiveUp(reason, recoverable)
        if error_class is ErrorClass.RATE_LIMITED:
            return RetryLater(retry_after if retry_after is not None else self._default_retry_after)
        return RetryLater(self.backoff(failures))

    def after_unexpected_error(self, failures: int) -> RetryLater | GiveUp:
        if failures > self._unexpected_limit:
            return GiveUp(SystemReason.SCREENING_ERROR, recoverable=False)
        return RetryLater(self.backoff(failures))

    def backoff(self, failures: int) -> float:
        ceiling = min(self._cap, self._base * 2 ** max(failures - 1, 0))
        return self._jitter.uniform(ceiling / 2, ceiling)
