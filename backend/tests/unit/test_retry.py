import pytest

from app.providers.base import ErrorClass
from app.providers.retry import GiveUp, RetryLater, RetryPolicy
from app.screening.reasons import SystemReason

POLICY = RetryPolicy(
    limits={
        ErrorClass.TIMEOUT: 1,
        ErrorClass.RATE_LIMITED: 3,
        ErrorClass.SERVER_ERROR: 2,
        ErrorClass.MALFORMED: 0,
        ErrorClass.CLIENT_ERROR: 0,
    },
    unexpected_limit=2,
    backoff_base_seconds=1.0,
    backoff_max_seconds=4.0,
    default_retry_after_seconds=7.0,
)


@pytest.mark.parametrize(
    ("error_class", "reason", "recoverable"),
    [
        (ErrorClass.TIMEOUT, SystemReason.PROVIDER_TIMEOUT, True),
        (ErrorClass.RATE_LIMITED, SystemReason.PROVIDER_RATE_LIMITED, True),
        (ErrorClass.SERVER_ERROR, SystemReason.PROVIDER_UNAVAILABLE, True),
        (ErrorClass.MALFORMED, SystemReason.PROVIDER_MALFORMED_RESPONSE, False),
        (ErrorClass.CLIENT_ERROR, SystemReason.PROVIDER_REJECTED_REQUEST, False),
    ],
)
def test_each_failure_class_has_its_own_retry_limit(
    error_class: ErrorClass, reason: SystemReason, recoverable: bool
) -> None:
    allowed_retries = POLICY.limits[error_class]
    for failures in range(1, allowed_retries + 1):
        assert isinstance(POLICY.after_provider_failure(error_class, failures, None), RetryLater)

    assert POLICY.after_provider_failure(error_class, allowed_retries + 1, None) == GiveUp(
        reason, recoverable
    )


def test_rate_limit_waits_for_retry_after() -> None:
    assert POLICY.after_provider_failure(ErrorClass.RATE_LIMITED, 1, 12.0) == RetryLater(12.0)
    assert POLICY.after_provider_failure(ErrorClass.RATE_LIMITED, 1, None) == RetryLater(7.0)


def test_unexpected_errors_are_retried_then_held_for_a_human() -> None:
    assert isinstance(POLICY.after_unexpected_error(2), RetryLater)
    assert POLICY.after_unexpected_error(3) == GiveUp(SystemReason.SCREENING_ERROR, False)


def test_backoff_grows_exponentially_up_to_the_cap() -> None:
    for failures, ceiling in [(1, 1.0), (2, 2.0), (3, 4.0), (6, 4.0)]:
        delay = POLICY.backoff(failures)
        assert ceiling / 2 <= delay <= ceiling
