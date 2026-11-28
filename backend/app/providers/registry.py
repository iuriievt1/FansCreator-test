from collections.abc import Callable, Sequence

from app.config import Settings
from app.providers.base import FrameKind, ModerationProvider
from app.providers.inference import InferenceProvider
from app.providers.paid import PaidApiProvider


class ProviderRegistry:
    """Providers in the order configured; each media item goes to the first that can score it."""

    def __init__(self, providers: Sequence[ModerationProvider]) -> None:
        self._providers = tuple(providers)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(provider.name for provider in self._providers)

    def for_kind(self, kind: FrameKind) -> ModerationProvider | None:
        return next((p for p in self._providers if p.accepts is kind), None)

    def get(self, name: str) -> ModerationProvider | None:
        return next((p for p in self._providers if p.name == name), None)

    async def aclose(self) -> None:
        for provider in self._providers:
            await provider.aclose()


def build_providers(settings: Settings) -> ProviderRegistry:
    factories: dict[str, Callable[[], ModerationProvider]] = {
        PaidApiProvider.name: lambda: PaidApiProvider(
            base_url=settings.paid_api_url,
            score_path=settings.paid_api_score_path,
            timeout_seconds=settings.paid_api_timeout_seconds,
            callback_url=settings.provider_callback_url,
        ),
        InferenceProvider.name: lambda: InferenceProvider(
            base_url=settings.model_service_url or "",
            timeout_seconds=settings.model_service_timeout_seconds,
            batch_size=settings.model_service_batch_size,
        ),
    }
    return ProviderRegistry([factories[name]() for name in settings.moderation_provider])
