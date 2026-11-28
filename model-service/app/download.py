"""Download the pinned model files into MODEL_DIR. Runs once, at image build time."""

from huggingface_hub import hf_hub_download, snapshot_download

from app.config import ModelSources

CLASSIFIER_FILES = ["config.json", "preprocessor_config.json", "model.safetensors"]
CLIP_FILES = [
    *CLASSIFIER_FILES,
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "vocab.json",
    "merges.txt",
]


def main() -> None:
    sources = ModelSources()
    for repository, revision, files in (
        (sources.nsfw_model, sources.nsfw_revision, CLASSIFIER_FILES),
        (sources.age_model, sources.age_revision, CLASSIFIER_FILES),
        (sources.clip_model, sources.clip_revision, CLIP_FILES),
    ):
        snapshot_download(
            repository,
            revision=revision,
            allow_patterns=files,
            local_dir=sources.local_path(repository),
        )
    hf_hub_download(
        sources.face_model,
        sources.face_model_file,
        revision=sources.face_revision,
        local_dir=sources.local_path(sources.face_model),
    )


if __name__ == "__main__":
    main()
