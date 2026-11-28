from typing import Any

from app.providers.base import FrameScores
from app.screening.decision import Action
from app.screening.triage import TriagePlan, TriagePolicy, phash_distance, triage_signal_frames

POLICY = TriagePolicy(
    adult_age=18,
    clear_max_skin_ratio=0.05,
    phash_max_distance=8,
    max_skin_delta=0.1,
    max_age_drop=2.0,
)
SHOT = "c3a1f0e29b7d4410"
OTHER_SHOT = "3c5e0f1d6482bbef"


def frame(**overrides: Any) -> dict[str, Any]:
    signals: dict[str, Any] = {
        "skin_ratio": 0.2,
        "face_count": 1,
        "est_age": [30],
        "phash": SHOT,
        "motion": 0.1,
        "ocr_text": "",
        "scene_change": False,
    }
    signals.update(overrides)
    return signals


def flip_bits(phash: str, count: int) -> str:
    return f"{int(phash, 16) ^ ((1 << count) - 1):016x}"


def test_frame_with_no_person_skin_or_text_is_cleared_without_scoring() -> None:
    plan = triage_signal_frames([frame(face_count=0, est_age=[], skin_ratio=0.01)], POLICY)

    assert plan.cleared == {0}
    assert plan.representatives == ()


def test_text_in_frame_keeps_it_from_being_cleared() -> None:
    plan = triage_signal_frames(
        [frame(face_count=0, est_age=[], skin_ratio=0.01, ocr_text="DM me")], POLICY
    )

    assert plan.cleared == frozenset()
    assert plan.representatives == (0,)


def test_face_estimated_under_adult_age_blocks_locally() -> None:
    plan = triage_signal_frames([frame(), frame(est_age=[30, 16])], POLICY)

    assert plan.blocked_locally
    assert [(f.label, f.action, f.frame) for f in plan.findings] == [("minor", Action.BLOCK, 1)]


def test_near_identical_frames_of_a_shot_reuse_one_score() -> None:
    frames = [frame(phash=flip_bits(SHOT, bits)) for bits in (0, 2, 4, 3)]

    plan = triage_signal_frames(frames, POLICY)

    assert plan.representatives == (0,)
    assert dict(plan.scored_as) == {0: 0, 1: 0, 2: 0, 3: 0}


def test_a_new_shot_or_changed_signals_get_their_own_score() -> None:
    frames = [
        frame(),
        frame(skin_ratio=0.85),
        frame(skin_ratio=0.85, phash=OTHER_SHOT, scene_change=True),
        frame(skin_ratio=0.85, phash=OTHER_SHOT, face_count=2, est_age=[30, 31]),
        frame(skin_ratio=0.85, phash=OTHER_SHOT, face_count=2, est_age=[30, 22]),
        frame(skin_ratio=0.85, phash=OTHER_SHOT, face_count=2, est_age=[30, 22], ocr_text="hi"),
    ]

    plan = triage_signal_frames(frames, POLICY)

    assert plan.representatives == (0, 1, 2, 3, 4, 5)


def test_every_frame_is_either_cleared_or_mapped_to_a_scored_frame() -> None:
    frames = [frame(face_count=0, est_age=[], skin_ratio=0.0)] * 3 + [frame()] * 5

    plan = triage_signal_frames(frames, POLICY)

    assert plan.cleared | set(plan.scored_as) == set(range(len(frames)))


def test_cleared_frames_and_frames_of_a_scored_shot_count_as_covered() -> None:
    frames = [frame(face_count=0, est_age=[], skin_ratio=0.0)] * 3 + [frame()] * 5

    plan = triage_signal_frames(frames, POLICY)

    assert plan.frames_covered(set()) == 3
    assert plan.frames_covered({3}) == 8


def test_every_sampled_file_frame_is_scored_on_its_own() -> None:
    plan = TriagePlan.every_frame(3)

    assert plan.representatives == (0, 1, 2)
    assert plan.frames_covered({0, 2}) == 2


def test_faces_counted_by_the_provider_take_precedence() -> None:
    plan = TriagePlan.every_frame(2)
    scored = {0: FrameScores(index=0, scores={"explicit": 0.1}, face_count=2)}

    evidence = plan.evidence(scored, face_counts=[None, None])

    assert [(item.index, item.face_count) for item in evidence] == [(0, 2)]


def test_phash_distance_is_none_for_incomparable_hashes() -> None:
    assert phash_distance(SHOT, SHOT) == 0
    assert phash_distance(SHOT, "abc") is None
    assert phash_distance(SHOT, "zz" * 8) is None
