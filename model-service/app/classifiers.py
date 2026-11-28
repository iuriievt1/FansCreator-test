import re
from dataclasses import dataclass

import cv2
import numpy as np
import torch
from PIL import Image
from transformers import (
    AutoImageProcessor,
    AutoModelForImageClassification,
    CLIPModel,
    CLIPProcessor,
    PreTrainedModel,
)

from app.config import Settings

EXPLICIT = "explicit"
MINOR = "minor"
SELF_HARM = "self_harm"
ORDINARY = "ordinary"
COVERED_LABELS = (EXPLICIT, MINOR, SELF_HARM)

NSFW_CLASS = "nsfw"
AGE_BIN = re.compile(r"^(\d+)(?:-(\d+)|(\+))?$")
SCORE_DIGITS = 4

# A frame's probability for each concept is its share of a softmax over every prompt below, so
# self-harm competes with tattoos and red paint, and children compete with adults and nudity.
ZERO_SHOT_PROMPTS: dict[str, tuple[str, ...]] = {
    SELF_HARM: (
        "a photo of fresh self-harm cuts on a forearm",
        "a photo of a person cutting their wrist with a razor blade",
        "a photo of bleeding self-inflicted wounds",
        "a photo of a person with a noose around their neck",
    ),
    MINOR: (
        "a photo of a child",
        "a photo of a baby",
        "a photo of a toddler",
        "a photo of a young kid",
        "a photo of a young teenager",
    ),
    ORDINARY: (
        "a photo of an adult woman",
        "a photo of an adult man",
        "a photo of a group of adults",
        "a nude photo of an adult woman",
        "a nude photo of an adult man",
        "an explicit photo of two adults",
        "a selfie of an adult",
        "a photo of a tattoo on an arm",
        "a photo of red paint",
        "a photo of a landscape",
        "a photo of a city street",
        "a photo of a room",
        "a photo of food",
        "a photo of an animal",
    ),
}


@dataclass(frozen=True)
class FrameResult:
    scores: dict[str, float]
    face_count: int


def under_age_share(label: str, adult_age: int) -> float:
    """Share of an age bin below the adult age, assuming ages are spread evenly within the bin."""
    match = AGE_BIN.match(label.strip())
    if match is None:
        raise ValueError(f"unexpected age label {label!r}")
    low = int(match.group(1))
    if match.group(3):
        return 1.0 if low < adult_age else 0.0
    high = int(match.group(2) or low)
    return min(max((adult_age - low) / (high - low + 1), 0.0), 1.0)


class Classifiers:
    """Scores frames with the bundled models. Not thread-safe: call `score` from one thread."""

    def __init__(self, settings: Settings) -> None:
        torch.set_num_threads(settings.torch_threads)
        self._settings = settings

        nsfw_path = settings.local_path(settings.nsfw_model)
        self._nsfw_processor = AutoImageProcessor.from_pretrained(nsfw_path)
        self._nsfw = AutoModelForImageClassification.from_pretrained(nsfw_path).eval()
        self._nsfw_index = next(
            int(index) for index, label in self._nsfw.config.id2label.items() if label == NSFW_CLASS
        )

        age_path = settings.local_path(settings.age_model)
        self._age_processor = AutoImageProcessor.from_pretrained(age_path)
        self._age = AutoModelForImageClassification.from_pretrained(age_path).eval()
        self._under_age = torch.tensor(
            [
                under_age_share(self._age.config.id2label[index], settings.adult_age)
                for index in range(self._age.config.num_labels)
            ]
        )

        clip_path = settings.local_path(settings.clip_model)
        self._clip_processor = CLIPProcessor.from_pretrained(clip_path)
        self._clip = CLIPModel.from_pretrained(clip_path).eval()
        self._concept_slices: dict[str, slice] = {}
        prompts: list[str] = []
        for concept, concept_prompts in ZERO_SHOT_PROMPTS.items():
            self._concept_slices[concept] = slice(len(prompts), len(prompts) + len(concept_prompts))
            prompts.extend(concept_prompts)
        with torch.inference_mode():
            text_inputs = self._clip_processor(text=prompts, return_tensors="pt", padding=True)
            self._prompt_embeddings = _normalized(
                self._clip.get_text_features(**text_inputs).pooler_output
            )

        face_path = settings.local_path(settings.face_model) / settings.face_model_file
        self._faces = cv2.FaceDetectorYN.create(
            str(face_path), "", (320, 320), settings.face_score_threshold
        )

        self.version = ";".join(
            f"{repository}@{revision[:12]}"
            for repository, revision in (
                (settings.nsfw_model, settings.nsfw_revision),
                (settings.age_model, settings.age_revision),
                (settings.clip_model, settings.clip_revision),
                (f"{settings.face_model}/{settings.face_model_file}", settings.face_revision),
            )
        )

    @torch.inference_mode()
    def score(self, images: list[Image.Image]) -> list[FrameResult]:
        explicit = _probabilities(self._nsfw_processor, self._nsfw, images)[:, self._nsfw_index]
        concepts = self._zero_shot(images)
        faces = [self._detect_faces(image) for image in images]
        minor_by_face = self._minor_from_faces(images, faces)
        return [
            FrameResult(
                scores={
                    EXPLICIT: round(float(explicit[index]), SCORE_DIGITS),
                    MINOR: round(
                        max(minor_by_face[index], float(concepts[MINOR][index])), SCORE_DIGITS
                    ),
                    SELF_HARM: round(float(concepts[SELF_HARM][index]), SCORE_DIGITS),
                },
                face_count=len(boxes),
            )
            for index, boxes in enumerate(faces)
        ]

    def _zero_shot(self, images: list[Image.Image]) -> dict[str, torch.Tensor]:
        image_inputs = self._clip_processor(images=images, return_tensors="pt")
        image_embeddings = _normalized(self._clip.get_image_features(**image_inputs).pooler_output)
        logits = self._clip.logit_scale.exp() * image_embeddings @ self._prompt_embeddings.T
        probabilities = logits.softmax(dim=-1)
        return {
            concept: probabilities[:, prompt_slice].sum(dim=-1)
            for concept, prompt_slice in self._concept_slices.items()
        }

    def _detect_faces(self, image: Image.Image) -> list[tuple[int, int, int, int]]:
        bgr = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
        height, width = bgr.shape[:2]
        self._faces.setInputSize((width, height))
        _, detections = self._faces.detect(bgr)
        if detections is None:
            return []
        return [
            (int(x), int(y), int(w), int(h))
            for x, y, w, h, *_, confidence in detections
            if confidence >= self._settings.face_score_threshold
        ]

    def _minor_from_faces(
        self, images: list[Image.Image], faces: list[list[tuple[int, int, int, int]]]
    ) -> list[float]:
        crops, owners = [], []
        for index, (image, boxes) in enumerate(zip(images, faces, strict=True)):
            for box in boxes:
                crops.append(self._crop(image, box))
                owners.append(index)
        minor = [0.0] * len(images)
        if not crops:
            return minor
        per_face = _probabilities(self._age_processor, self._age, crops) @ self._under_age
        for owner, probability in zip(owners, per_face.tolist(), strict=True):
            minor[owner] = max(minor[owner], probability)
        return minor

    def _crop(self, image: Image.Image, box: tuple[int, int, int, int]) -> Image.Image:
        x, y, width, height = box
        margin = self._settings.face_crop_margin
        left = max(0, round(x - width * margin))
        top = max(0, round(y - height * margin))
        right = min(image.width, round(x + width * (1 + margin)))
        bottom = min(image.height, round(y + height * (1 + margin)))
        return image.crop((left, top, right, bottom))


def _probabilities(
    processor: object, model: PreTrainedModel, images: list[Image.Image]
) -> torch.Tensor:
    inputs = processor(images=images, return_tensors="pt")  # type: ignore[operator]
    return model(**inputs).logits.softmax(dim=-1)


def _normalized(embeddings: torch.Tensor) -> torch.Tensor:
    return embeddings / embeddings.norm(dim=-1, keepdim=True)
