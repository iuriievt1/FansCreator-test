from collections.abc import Mapping

import pytest

from app.enums import HoldKind, MediaStatus
from app.screening.decision import Action, Finding, FrameEvidence, Thresholds, decide

THRESHOLDS = Thresholds(block=0.8, hold=0.5)
LABELS = ("minor", "sexual_violence", "bestiality", "self_harm", "real_person", "explicit")
CLEAN = dict.fromkeys(LABELS, 0.01)


def scored(index: int, face_count: int | None = 1, **scores: float) -> FrameEvidence:
    return FrameEvidence(index=index, scores={**CLEAN, **scores}, face_count=face_count)


def decide_frames(
    evidence: list[FrameEvidence],
    *,
    verified: bool = True,
    frames_total: int | None = None,
    local: list[Finding] | None = None,
) -> tuple[MediaStatus, HoldKind | None, list[str]]:
    decision = decide(
        frames_total=len(evidence) if frames_total is None else frames_total,
        evidence=evidence,
        local_findings=local or [],
        workspace_verified=verified,
        thresholds=THRESHOLDS,
    )
    return decision.status, decision.hold_kind, decision.reasons


@pytest.mark.parametrize(
    ("score", "status"),
    [
        (0.49, MediaStatus.PUBLISHED),
        (0.5, MediaStatus.HELD),
        (0.79, MediaStatus.HELD),
        (0.8, MediaStatus.BLOCKED),
    ],
)
def test_prohibited_score_thresholds(score: float, status: MediaStatus) -> None:
    assert decide_frames([scored(0, real_person=score)])[0] is status


def test_one_bad_frame_late_in_a_video_decides_the_whole_video() -> None:
    evidence = [scored(index) for index in range(119)] + [scored(119, self_harm=0.9)]

    assert decide_frames(evidence) == (MediaStatus.BLOCKED, None, ["self_harm"])


@pytest.mark.parametrize(
    ("verified", "status"), [(True, MediaStatus.PUBLISHED), (False, MediaStatus.BLOCKED)]
)
def test_explicit_media_needs_a_verified_workspace(verified: bool, status: MediaStatus) -> None:
    assert decide_frames([scored(0, explicit=0.95)], verified=verified)[0] is status


def test_block_wins_over_hold() -> None:
    status, _, reasons = decide_frames([scored(0, minor=0.6), scored(1, bestiality=0.85)])

    assert (status, reasons) == (MediaStatus.BLOCKED, ["bestiality"])


def unscored(scores: Mapping[str, float], face_count: int | None) -> FrameEvidence:
    return FrameEvidence(index=0, scores=dict(scores), face_count=face_count)


def test_label_the_provider_did_not_score_is_never_treated_as_safe() -> None:
    portrait = unscored({"minor": 0.01, "self_harm": 0.01, "explicit": 0.02}, face_count=1)
    explicit = unscored({"minor": 0.01, "self_harm": 0.01, "explicit": 0.9}, face_count=0)

    assert decide_frames([portrait]) == (MediaStatus.HELD, HoldKind.CONTENT, ["real_person"])
    assert decide_frames([explicit]) == (
        MediaStatus.HELD,
        HoldKind.CONTENT,
        ["bestiality", "sexual_violence"],
    )


def test_unscored_label_is_ruled_out_only_by_evidence_that_it_cannot_apply() -> None:
    landscape = unscored({"minor": 0.01, "self_harm": 0.01, "explicit": 0.02}, face_count=0)

    assert decide_frames([landscape])[0] is MediaStatus.PUBLISHED


def test_frames_without_a_result_hold_the_media() -> None:
    status, hold_kind, reasons = decide_frames([scored(0)], frames_total=3)

    assert (status, hold_kind, reasons) == (
        MediaStatus.HELD,
        HoldKind.SYSTEM,
        ["incomplete_coverage"],
    )


def test_local_block_does_not_need_every_frame_scored() -> None:
    minor = Finding(label="minor", action=Action.BLOCK, source="local:est_age", frame=4)

    assert decide_frames([], frames_total=10, local=[minor])[0] is MediaStatus.BLOCKED


def test_cleared_frames_count_as_covered() -> None:
    cleared = [FrameEvidence(index=index, scores=None, face_count=0) for index in range(3)]

    decision = decide(
        frames_total=3,
        evidence=cleared,
        local_findings=[],
        workspace_verified=False,
        thresholds=THRESHOLDS,
    )

    assert (decision.status, decision.frames_covered) == (MediaStatus.PUBLISHED, 3)
