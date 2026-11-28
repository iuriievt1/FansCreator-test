from enum import StrEnum


class SystemReason(StrEnum):
    """Why media is held when no screening decision could be made."""

    PROVIDER_TIMEOUT = "provider_timeout"
    PROVIDER_RATE_LIMITED = "provider_rate_limited"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_MALFORMED_RESPONSE = "provider_malformed_response"
    PROVIDER_REJECTED_REQUEST = "provider_rejected_request"
    NO_PROVIDER_FOR_MEDIA = "no_provider_for_media"
    UNREADABLE_MEDIA = "unreadable_media"
    VIDEO_TOO_LONG = "video_too_long"
    SCREENING_ERROR = "screening_error"
    INCOMPLETE_COVERAGE = "incomplete_coverage"
    RESCREEN_REQUIRED = "rescreen_required"
