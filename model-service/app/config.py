from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ModelSources(BaseSettings):
    """Model sources are pinned to exact Hugging Face revisions, like a lockfile."""

    model_config = SettingsConfigDict(frozen=True, extra="ignore")

    model_dir: Path = Path("/models")
    nsfw_model: str = "Falconsai/nsfw_image_detection"
    nsfw_revision: str = "96cb0d0342c7afb80cab76ecc58b265fa44da256"
    age_model: str = "dima806/facial_age_image_detection"
    age_revision: str = "ad35933da48272de7295530766f3d6c56702eba8"
    clip_model: str = "laion/CLIP-ViT-B-32-laion2B-s34B-b79K"
    clip_revision: str = "1a25a446712ba5ee05982a381eed697ef9b435cf"
    face_model: str = "opencv/face_detection_yunet"
    face_revision: str = "3cc26e7f1014a5ee5d74a42acee58bafc9d0a310"
    face_model_file: str = "face_detection_yunet_2023mar.onnx"

    def local_path(self, repository: str) -> Path:
        return self.model_dir / repository.replace("/", "--")


class Settings(ModelSources):
    adult_age: int = Field(gt=0)
    face_score_threshold: float = Field(default=0.8, gt=0, lt=1)
    face_crop_margin: float = Field(default=0.25, ge=0)
    torch_threads: int = Field(default=4, gt=0)
    max_frames_per_request: int = Field(default=32, gt=0)
    max_image_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
