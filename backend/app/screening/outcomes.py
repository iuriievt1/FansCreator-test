from typing import Any

from sqlalchemy import func

from app.enums import HoldKind, MediaStatus
from app.models import Media
from app.screening.decision import Decision
from app.screening.reasons import SystemReason


def is_screenable(media: Media) -> bool:
    """Pending media, or media held only because screening could not finish, may be screened."""
    return media.status is MediaStatus.PENDING or (
        media.status is MediaStatus.HELD and media.hold_kind is HoldKind.SYSTEM
    )


def apply_decision(media: Media, decision: Decision) -> None:
    media.status = decision.status
    media.hold_kind = decision.hold_kind
    media.reasons = decision.reasons
    media.details = decision.details
    media.is_explicit = decision.is_explicit
    media.frames_total = decision.frames_total
    media.frames_covered = decision.frames_covered
    media.screened_at = func.now()


def hold_for_system(media: Media, reason: SystemReason, **detail: Any) -> None:
    media.status = MediaStatus.HELD
    media.hold_kind = HoldKind.SYSTEM
    media.reasons = [reason.value]
    media.details = [{"label": reason.value, "action": "hold", "source": "system", **detail}]
