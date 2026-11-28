from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

CLASSIFIER_FILES = ("config.json", "preprocessor_config.json", "model.safetensors")
CLIP_FILES = (
    *CLASSIFIER_FILES,
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "vocab.json",
    "merges.txt",
)


class ModelSources(BaseSettings):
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

    @property
    def pinned(self) -> tuple[tuple[str, str, tuple[str, ...]], ...]:
        return (
            (self.nsfw_model, self.nsfw_revision, CLASSIFIER_FILES),
            (self.age_model, self.age_revision, CLASSIFIER_FILES),
            (self.clip_model, self.clip_revision, CLIP_FILES),
            (self.face_model, self.face_revision, (self.face_model_file,)),
        )

    def local_path(self, repository: str) -> Path:
        return self.model_dir / repository.replace("/", "--")
