from huggingface_hub import snapshot_download

from app.sources import ModelSources


def main() -> None:
    sources = ModelSources()
    for repository, revision, files in sources.pinned:
        snapshot_download(
            repository,
            revision=revision,
            allow_patterns=list(files),
            local_dir=sources.local_path(repository),
        )


if __name__ == "__main__":
    main()
