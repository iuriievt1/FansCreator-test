from enum import StrEnum


class Role(StrEnum):
    ADMIN = "admin"
    MEMBER = "member"


class MediaKind(StrEnum):
    DOCUMENT = "document"
    FILE = "file"


class MediaType(StrEnum):
    IMAGE = "image"
    VIDEO = "video"


class MediaSource(StrEnum):
    UPLOAD = "upload"
    GENERATION = "generation"


class MediaStatus(StrEnum):
    PENDING = "pending"
    PUBLISHED = "published"
    HELD = "held"
    BLOCKED = "blocked"


class HoldKind(StrEnum):
    CONTENT = "content"
    SYSTEM = "system"


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_CALLBACK = "waiting_callback"
    PARKED = "parked"
    DONE = "done"


class ProviderCallState(StrEnum):
    IN_FLIGHT = "in_flight"
    ACCEPTED = "accepted"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


UNFINISHED_JOB_STATES = (
    JobState.QUEUED,
    JobState.RUNNING,
    JobState.WAITING_CALLBACK,
    JobState.PARKED,
)

LIVE_PROVIDER_CALL_STATES = (
    ProviderCallState.IN_FLIGHT,
    ProviderCallState.ACCEPTED,
    ProviderCallState.SUCCEEDED,
)
