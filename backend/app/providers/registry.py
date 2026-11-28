from app.config import Settings
from app.providers.base import ModerationProvider
from app.providers.paid import PaidApiProvider


def build_providers(settings: Settings) -> dict[str, ModerationProvider]:
    factories = {
        PaidApiProvider.name: lambda: PaidApiProvider(
            base_url=settings.paid_api_url,
            score_path=settings.paid_api_score_path,
            timeout_seconds=settings.paid_api_timeout_seconds,
            callback_url=settings.provider_callback_url,
        ),
    }
    return {name: factories[name]() for name in settings.moderation_provider}
