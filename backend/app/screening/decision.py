from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

from app.enums import HoldKind, MediaStatus
from app.screening.labels import PROHIBITED_LABELS, Label
from app.screening.reasons import SystemReason


class Action(StrEnum):
    BLOCK = "block"
    HOLD = "hold"


@dataclass(frozen=True)
class Thresholds:
    block: float
    hold: float


@dataclass(frozen=True)
class Finding:
    label: str
    action: Action
    source: str
    frame: int | None = None
    score: float | None = None
    note: str | None = None

    def to_detail(self) -> dict[str, Any]:
        return {key: value for key, value in asdict(self).items() if value is not None}


@dataclass(frozen=True)
class FrameEvidence:
    """What is known about one frame: its scores, or that it was cleared without scoring."""

    index: int
    scores: Mapping[str, float] | None
    face_count: int | None
    scored_as: int | None = None


@dataclass(frozen=True)
class Decision:
    status: MediaStatus
    hold_kind: HoldKind | None
    reasons: list[str]
    details: list[dict[str, Any]]
    is_explicit: bool
    frames_total: int
    frames_covered: int


def decide(
    *,
    frames_total: int,
    evidence: Sequence[FrameEvidence],
    local_findings: Sequence[Finding],
    workspace_verified: bool,
    thresholds: Thresholds,
) -> Decision:
    findings = list(local_findings)
    is_explicit = False
    for item in evidence:
        if item.scores is None or item.scored_as not in (None, item.index):
            continue
        findings.extend(_frame_findings(item, workspace_verified, thresholds))
        is_explicit = is_explicit or item.scores.get(Label.EXPLICIT, 0.0) >= thresholds.block

    covered = len({item.index for item in evidence if 0 <= item.index < frames_total})
    blocking = [finding for finding in findings if finding.action is Action.BLOCK]
    if blocking:
        return _decision(
            MediaStatus.BLOCKED, None, blocking, findings, is_explicit, frames_total, covered
        )

    if covered < frames_total:
        gap = Finding(
            label=SystemReason.INCOMPLETE_COVERAGE,
            action=Action.HOLD,
            source="screening",
            note=f"{frames_total - covered} of {frames_total} frames have no screening result",
        )
        return _decision(
            MediaStatus.HELD, HoldKind.SYSTEM, [gap], [gap], is_explicit, frames_total, covered
        )

    holding = [finding for finding in findings if finding.action is Action.HOLD]
    if holding:
        return _decision(
            MediaStatus.HELD,
            HoldKind.CONTENT,
            holding,
            findings,
            is_explicit,
            frames_total,
            covered,
        )
    return _decision(MediaStatus.PUBLISHED, None, [], findings, is_explicit, frames_total, covered)


def _frame_findings(
    item: FrameEvidence, workspace_verified: bool, thresholds: Thresholds
) -> Iterator[Finding]:
    scores = item.scores or {}
    for label in sorted(PROHIBITED_LABELS):
        score = scores.get(label)
        if score is None:
            if _unscored_label_applies(label, scores, item.face_count, thresholds):
                yield Finding(
                    label, Action.HOLD, "coverage", item.index, note="not scored by the provider"
                )
        elif score >= thresholds.block:
            yield Finding(label, Action.BLOCK, "provider", item.index, score)
        elif score >= thresholds.hold:
            yield Finding(label, Action.HOLD, "provider", item.index, score)

    if workspace_verified:
        return
    explicit = scores.get(Label.EXPLICIT)
    if explicit is None:
        yield Finding(
            Label.EXPLICIT, Action.HOLD, "coverage", item.index, note="not scored by the provider"
        )
    elif explicit >= thresholds.block:
        yield Finding(
            Label.EXPLICIT,
            Action.BLOCK,
            "provider",
            item.index,
            explicit,
            note="explicit media needs a verified workspace",
        )


def _unscored_label_applies(
    label: Label, scores: Mapping[str, float], face_count: int | None, thresholds: Thresholds
) -> bool:
    """A label the provider did not score is ruled out only by evidence that it cannot apply."""
    explicit = scores.get(Label.EXPLICIT)
    sexual_content_possible = explicit is None or explicit >= thresholds.hold
    person_visible = face_count is None or face_count > 0
    match label:
        case Label.REAL_PERSON:
            return person_visible
        case Label.SEXUAL_VIOLENCE | Label.BESTIALITY:
            return sexual_content_possible
        case Label.MINOR:
            return person_visible or sexual_content_possible
        case _:
            return True


def _decision(
    status: MediaStatus,
    hold_kind: HoldKind | None,
    deciding: Iterable[Finding],
    findings: Iterable[Finding],
    is_explicit: bool,
    frames_total: int,
    frames_covered: int,
) -> Decision:
    return Decision(
        status=status,
        hold_kind=hold_kind,
        reasons=sorted({str(finding.label) for finding in deciding}),
        details=[finding.to_detail() for finding in _strongest_per_label(findings)],
        is_explicit=is_explicit,
        frames_total=frames_total,
        frames_covered=frames_covered,
    )


def _strongest_per_label(findings: Iterable[Finding]) -> list[Finding]:
    strongest: dict[tuple[str, Action], Finding] = {}
    for finding in findings:
        key = (str(finding.label), finding.action)
        current = strongest.get(key)
        if current is None or (finding.score or 0.0) > (current.score or 0.0):
            strongest[key] = finding
    return sorted(strongest.values(), key=lambda finding: (finding.action, str(finding.label)))
