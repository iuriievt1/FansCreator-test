import secrets
from dataclasses import dataclass
from typing import Self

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


@dataclass(frozen=True)
class RetryPolicy:
    limits: dict[ErrorClass, int]
    unexpected_limit: int
    backoff_base_seconds: float
    backoff_max_seconds: float
    default_retry_after_seconds: float

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(
            limits={
                ErrorClass.TIMEOUT: settings.retry_max_timeout,
                ErrorClass.RATE_LIMITED: settings.retry_max_rate_limited,
                ErrorClass.SERVER_ERROR: settings.retry_max_server_error,
                ErrorClass.MALFORMED: settings.retry_max_malformed,
                ErrorClass.CLIENT_ERROR: 0,
            },
            unexpected_limit=settings.retry_max_unexpected,
            backoff_base_seconds=settings.retry_backoff_base_seconds,
            backoff_max_seconds=settings.retry_backoff_max_seconds,
            default_retry_after_seconds=settings.rate_limit_default_retry_after_seconds,
        )

    def after_provider_failure(
        self, error_class: ErrorClass, failures: int, retry_after: float | None
    ) -> RetryLater | GiveUp:
        if failures > self.limits[error_class]:
            reason, recoverable = HOLD_REASONS[error_class]
            return GiveUp(reason, recoverable)
        if error_class is ErrorClass.RATE_LIMITED:
            return RetryLater(self.retry_after(retry_after))
        return RetryLater(self.backoff(failures))

    def after_unexpected_error(self, failures: int) -> RetryLater | GiveUp:
        if failures > self.unexpected_limit:
            return GiveUp(SystemReason.SCREENING_ERROR, recoverable=False)
        return RetryLater(self.backoff(failures))

    def retry_after(self, retry_after: float | None) -> float:
        return self.default_retry_after_seconds if retry_after is None else retry_after

    def backoff(self, failures: int) -> float:
        ceiling = min(
            self.backoff_max_seconds, self.backoff_base_seconds * 2 ** max(failures - 1, 0)
        )
        return secrets.SystemRandom().uniform(ceiling / 2, ceiling)
