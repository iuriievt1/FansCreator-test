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


class FindingSource(StrEnum):
    PROVIDER = "provider"
    COVERAGE = "coverage"
    SCREENING = "screening"
    SYSTEM = "system"
    LOCAL_AGE = "local:est_age"


@dataclass(frozen=True)
class Thresholds:
    block: float
    hold: float


@dataclass(frozen=True)
class Finding:
    label: str
    action: Action
    source: FindingSource
    frame: int | None = None
    score: float | None = None
    note: str | None = None

    def to_detail(self) -> dict[str, Any]:
        return {key: value for key, value in asdict(self).items() if value is not None}


@dataclass(frozen=True)
class FrameEvidence:
    index: int
    scores: Mapping[str, float]
    face_count: int | None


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
    frames_covered: int,
    evidence: Sequence[FrameEvidence],
    local_findings: Sequence[Finding],
    workspace_verified: bool,
    thresholds: Thresholds,
) -> Decision:
    findings = list(local_findings)
    for item in evidence:
        findings.extend(_frame_findings(item, workspace_verified, thresholds))
    is_explicit = any(item.scores.get(Label.EXPLICIT, 0.0) >= thresholds.block for item in evidence)

    def decision(
        status: MediaStatus, hold_kind: HoldKind | None, deciding: list[Finding]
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

    blocking = [finding for finding in findings if finding.action is Action.BLOCK]
    if blocking:
        return decision(MediaStatus.BLOCKED, None, blocking)
    holding = [finding for finding in findings if finding.action is Action.HOLD]
    if frames_covered < frames_total:
        gap = Finding(
            label=SystemReason.INCOMPLETE_COVERAGE,
            action=Action.HOLD,
            source=FindingSource.SCREENING,
            note=f"{frames_total - frames_covered} of {frames_total} frames have no result",
        )
        findings.append(gap)
        return decision(MediaStatus.HELD, HoldKind.SYSTEM, [gap, *holding])
    if holding:
        return decision(MediaStatus.HELD, HoldKind.CONTENT, holding)
    return decision(MediaStatus.PUBLISHED, None, [])


def _frame_findings(
    item: FrameEvidence, workspace_verified: bool, thresholds: Thresholds
) -> Iterator[Finding]:
    for label in sorted(PROHIBITED_LABELS):
        score = item.scores.get(label)
        if score is None:
            if _unscored_label_applies(label, item.scores, item.face_count, thresholds):
                yield Finding(
                    label, Action.HOLD, FindingSource.COVERAGE, item.index, note="not scored"
                )
        elif score >= thresholds.block:
            yield Finding(label, Action.BLOCK, FindingSource.PROVIDER, item.index, score)
        elif score >= thresholds.hold:
            yield Finding(label, Action.HOLD, FindingSource.PROVIDER, item.index, score)

    if workspace_verified:
        return
    explicit = item.scores.get(Label.EXPLICIT)
    if explicit is None:
        yield Finding(
            Label.EXPLICIT, Action.HOLD, FindingSource.COVERAGE, item.index, note="not scored"
        )
    elif explicit >= thresholds.block:
        yield Finding(Label.EXPLICIT, Action.BLOCK, FindingSource.PROVIDER, item.index, explicit)


def _unscored_label_applies(
    label: Label, scores: Mapping[str, float], face_count: int | None, thresholds: Thresholds
) -> bool:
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


def _strongest_per_label(findings: Iterable[Finding]) -> list[Finding]:
    strongest: dict[tuple[str, Action], Finding] = {}
    for finding in findings:
        key = (str(finding.label), finding.action)
        current = strongest.get(key)
        if current is None or (finding.score or 0.0) > (current.score or 0.0):
            strongest[key] = finding
    return sorted(strongest.values(), key=lambda finding: (finding.action, str(finding.label)))
