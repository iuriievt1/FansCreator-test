from pydantic import Field

from app.sources import ModelSources


class Settings(ModelSources):
    adult_age: int = Field(gt=0)
    face_score_threshold: float = Field(default=0.8, gt=0, lt=1)
    face_crop_margin: float = Field(default=0.25, ge=0)
    torch_threads: int = Field(default=4, gt=0)
    max_frames_per_request: int = Field(default=32, gt=0)
    max_image_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    log_level: str = "INFO"
