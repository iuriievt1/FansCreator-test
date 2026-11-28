from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Self

from app.config import Settings
from app.providers.base import FrameScores
from app.screening.decision import Action, Finding, FindingSource, FrameEvidence
from app.screening.labels import Label


@dataclass(frozen=True)
class TriagePolicy:
    adult_age: int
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

    @classmethod
    def every_frame(cls, frames_total: int) -> Self:
        return cls(
            frames_total=frames_total,
            findings=(),
            cleared=frozenset(),
            scored_as={index: index for index in range(frames_total)},
        )

    @property
    def representatives(self) -> tuple[int, ...]:
        return tuple(sorted(set(self.scored_as.values())))

    @property
    def blocked_locally(self) -> bool:
        return any(finding.action is Action.BLOCK for finding in self.findings)

    def frames_covered(self, scored: Collection[int]) -> int:
        mapped = sum(1 for representative in self.scored_as.values() if representative in scored)
        return len(self.cleared) + mapped

    def evidence(
        self, scored: Mapping[int, FrameScores], face_counts: Sequence[int | None]
    ) -> list[FrameEvidence]:
        return [
            FrameEvidence(
                index=index,
                scores=scored[index].scores,
                face_count=scored[index].face_count
                if scored[index].face_count is not None
                else face_counts[index],
            )
            for index in self.representatives
            if index in scored
        ]


def triage_signal_frames(frames: Sequence[Mapping[str, Any]], policy: TriagePolicy) -> TriagePlan:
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
                    source=FindingSource.LOCAL_AGE,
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
    skin_delta = abs(float(frame["skin_ratio"]) - float(representative["skin_ratio"]))
    if skin_delta > policy.max_skin_delta or _text(frame) != _text(representative):
        return False
    ages, representative_ages = _ages(frame), _ages(representative)
    if len(ages) != len(representative_ages):
        return False
    return not ages or min(ages) >= min(representative_ages) - policy.max_age_drop
