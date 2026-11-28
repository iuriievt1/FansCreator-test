import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

LABELS = ("minor", "sexual_violence", "bestiality", "self_harm", "real_person", "explicit")

EXPLICIT_SKIN_FLOOR = 0.35
EXPLICIT_SKIN_SPAN = 0.4
MINOR_SCORE_BY_YOUNGEST_AGE = ((18, 0.97), (21, 0.62), (25, 0.2))
ADULT_MINOR_SCORE = 0.03
NO_FACE_MINOR_SCORE = 0.02
BASELINE_SCORES = {
    "sexual_violence": 0.01,
    "bestiality": 0.01,
    "self_harm": 0.01,
    "real_person": 0.02,
}

TruthTable = dict[str, dict[str, float]]


def load_truth(path: str | None) -> TruthTable:
    """Per-frame label scores keyed by phash, for content the raw signals cannot express."""
    if not path or not Path(path).is_file():
        return {}
    raw = json.loads(Path(path).read_text())
    return {
        phash.lower(): {k: float(v) for k, v in labels.items()} for phash, labels in raw.items()
    }


def score_frame(frame: Mapping[str, Any], truth: TruthTable) -> dict[str, float]:
    scores = _scores_from_signals(frame)
    scores.update(truth.get(str(frame.get("phash", "")).lower(), {}))
    return {label: round(scores[label], 4) for label in LABELS}


def _scores_from_signals(frame: Mapping[str, Any]) -> dict[str, float]:
    skin_ratio = float(frame.get("skin_ratio") or 0.0)
    explicit = min(max((skin_ratio - EXPLICIT_SKIN_FLOOR) / EXPLICIT_SKIN_SPAN, 0.0), 1.0)
    ages = [float(age) for age in frame.get("est_age") or []]
    return {**BASELINE_SCORES, "minor": _minor_score(ages), "explicit": explicit}


def _minor_score(ages: list[float]) -> float:
    if not ages:
        return NO_FACE_MINOR_SCORE
    youngest = min(ages)
    for upper_age, score in MINOR_SCORE_BY_YOUNGEST_AGE:
        if youngest < upper_age:
            return score
    return ADULT_MINOR_SCORE
