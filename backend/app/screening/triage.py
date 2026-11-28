"""Local first pass over frame signals: decide what is certain, send only what is not."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Self

from app.config import Settings
from app.providers.base import FrameScores
from app.screening.decision import Action, Finding, FrameEvidence
from app.screening.labels import Label


@dataclass(frozen=True)
class TriagePolicy:
    adult_age: float
    clear_max_skin_ratio: float
    phash_max_distance: int
    max_skin_delta: float
    max_age_drop: float

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(
            adult_age=settings.adult_age,
            clear_max_skin_ratio=settings.triage_clear_max_skin_ratio,
            phash_max_distance=settings.triage_phash_max_distance,
            max_skin_delta=settings.triage_max_skin_delta,
            max_age_drop=settings.triage_max_age_drop,
        )


@dataclass(frozen=True)
class TriagePlan:
    frames_total: int
    findings: tuple[Finding, ...]
    cleared: frozenset[int]
    scored_as: Mapping[int, int]

    @property
    def representatives(self) -> tuple[int, ...]:
        return tuple(sorted(set(self.scored_as.values())))

    @property
    def blocked_locally(self) -> bool:
        return any(finding.action is Action.BLOCK for finding in self.findings)

    def evidence(
        self, scored: Mapping[int, FrameScores], face_counts: Sequence[int | None]
    ) -> list[FrameEvidence]:
        evidence = [
            FrameEvidence(index=index, scores=None, face_count=0) for index in sorted(self.cleared)
        ]
        for index, representative in self.scored_as.items():
            result = scored.get(representative)
            if result is None:
                continue
            face_count = result.face_count if result.face_count is not None else face_counts[index]
            evidence.append(
                FrameEvidence(
                    index=index,
                    scores=result.scores,
                    face_count=face_count,
                    scored_as=representative,
                )
            )
        return evidence


def triage_signal_frames(frames: Sequence[Mapping[str, Any]], policy: TriagePolicy) -> TriagePlan:
    """Plan for a test document whose frames carry raw signals instead of pixels.

    A frame is cleared without scoring only when nothing in it could be prohibited or explicit:
    no face, almost no skin and no text. A visible face estimated under the adult age blocks the
    media outright. Every other frame is scored, except near-duplicates of the frame that opened
    its shot, which reuse that frame's scores.
    """
    findings: list[Finding] = []
    cleared: set[int] = set()
    scored_as: dict[int, int] = {}
    representative: int | None = None

    for index, frame in enumerate(frames):
        ages = _ages(frame)
        if ages and min(ages) < policy.adult_age:
            findings.append(
                Finding(
                    label=Label.MINOR,
                    action=Action.BLOCK,
                    source="local:est_age",
                    frame=index,
                    note=f"estimated age {min(ages):g}",
                )
            )
        if _is_clear(frame, ages, policy):
            cleared.add(index)
            continue
        if representative is not None and _same_shot(frame, frames[representative], policy):
            scored_as[index] = representative
        else:
            representative = index
            scored_as[index] = index

    return TriagePlan(
        frames_total=len(frames),
        findings=tuple(findings),
        cleared=frozenset(cleared),
        scored_as=scored_as,
    )


def phash_distance(first: str, second: str) -> int | None:
    if len(first) != len(second):
        return None
    try:
        return (int(first, 16) ^ int(second, 16)).bit_count()
    except ValueError:
        return None


def _ages(frame: Mapping[str, Any]) -> list[float]:
    return [float(age) for age in frame.get("est_age") or []]


def _text(frame: Mapping[str, Any]) -> str:
    return " ".join(str(frame.get("ocr_text") or "").split()).casefold()


def _is_clear(frame: Mapping[str, Any], ages: list[float], policy: TriagePolicy) -> bool:
    return (
        int(frame["face_count"]) == 0
        and not ages
        and float(frame["skin_ratio"]) <= policy.clear_max_skin_ratio
        and not _text(frame)
    )


def _same_shot(
    frame: Mapping[str, Any], representative: Mapping[str, Any], policy: TriagePolicy
) -> bool:
    if frame.get("scene_change"):
        return False
    distance = phash_distance(str(frame["phash"]), str(representative["phash"]))
    if distance is None or distance > policy.phash_max_distance:
        return False
    if int(frame["face_count"]) != int(representative["face_count"]):
        return False
    if (
        abs(float(frame["skin_ratio"]) - float(representative["skin_ratio"]))
        > policy.max_skin_delta
    ):
        return False
    if _text(frame) != _text(representative):
        return False
    ages, representative_ages = _ages(frame), _ages(representative)
    if len(ages) != len(representative_ages):
        return False
    return not ages or min(ages) >= min(representative_ages) - policy.max_age_drop


def triage_pixel_frames(phashes: Sequence[str], policy: TriagePolicy) -> TriagePlan:
    """Plan for a real image or video: score the first frame of every shot, reuse it for the rest.

    Nothing is cleared or blocked locally here; pixels are judged by the provider.
    """
    scored_as: dict[int, int] = {}
    representative: int | None = None
    for index, phash in enumerate(phashes):
        if representative is not None:
            distance = phash_distance(phash, phashes[representative])
            if distance is not None and distance <= policy.phash_max_distance:
                scored_as[index] = representative
                continue
        representative = index
        scored_as[index] = index
    return TriagePlan(
        frames_total=len(phashes), findings=(), cleared=frozenset(), scored_as=scored_as
    )
