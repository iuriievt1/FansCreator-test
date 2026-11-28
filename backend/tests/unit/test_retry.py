import os

import pytest

from app.config import Settings
from app.providers.base import ErrorClass
from app.screening.reasons import SystemReason
from app.worker.retry import GiveUp, RetryLater, RetryPolicy

REQUIRED = {
    "postgres_host": "db",
    "postgres_user": "user",
    "postgres_password": "password",
    "postgres_db": "db_test",
    "redis_url": "redis://redis/15",
    "moderation_provider": "mock",
    "paid_api_url": "http://paid-api",
    "provider_callback_url": "http://api/provider/callback",
    "provider_callback_secret": "secret",
    "adult_age": 18,
    "upload_dir": os.devnull,
}


@pytest.fixture
def policy() -> RetryPolicy:
    return RetryPolicy(
        Settings(
            **REQUIRED,
            retry_max_timeout=1,
            retry_max_rate_limited=3,
            retry_max_server_error=2,
            retry_max_malformed=0,
            retry_backoff_base_seconds=1.0,
            retry_backoff_max_seconds=4.0,
            rate_limit_default_retry_after_seconds=7.0,
        )
    )


@pytest.mark.parametrize(
    ("error_class", "allowed_retries", "reason", "recoverable"),
    [
        (ErrorClass.TIMEOUT, 1, SystemReason.PROVIDER_TIMEOUT, True),
        (ErrorClass.RATE_LIMITED, 3, SystemReason.PROVIDER_RATE_LIMITED, True),
        (ErrorClass.SERVER_ERROR, 2, SystemReason.PROVIDER_UNAVAILABLE, True),
        (ErrorClass.MALFORMED, 0, SystemReason.PROVIDER_MALFORMED_RESPONSE, False),
        (ErrorClass.CLIENT_ERROR, 0, SystemReason.PROVIDER_REJECTED_REQUEST, False),
    ],
)
def test_each_failure_class_has_its_own_retry_limit(
    policy: RetryPolicy,
    error_class: ErrorClass,
    allowed_retries: int,
    reason: SystemReason,
    recoverable: bool,
) -> None:
    for failures in range(1, allowed_retries + 1):
        assert isinstance(policy.after_provider_failure(error_class, failures, None), RetryLater)

    assert policy.after_provider_failure(error_class, allowed_retries + 1, None) == GiveUp(
        reason, recoverable
    )


def test_rate_limit_waits_for_retry_after(policy: RetryPolicy) -> None:
    assert policy.after_provider_failure(ErrorClass.RATE_LIMITED, 1, 12.0) == RetryLater(12.0)
    assert policy.after_provider_failure(ErrorClass.RATE_LIMITED, 1, None) == RetryLater(7.0)


def test_backoff_grows_exponentially_up_to_the_cap(policy: RetryPolicy) -> None:
    for failures, ceiling in [(1, 1.0), (2, 2.0), (3, 4.0), (6, 4.0)]:
        delay = policy.backoff(failures)
        assert ceiling / 2 <= delay <= ceiling
