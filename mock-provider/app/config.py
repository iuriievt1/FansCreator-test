from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(frozen=True, extra="ignore")

    provider_callback_secret: SecretStr
    provider_callback_url: str
    mock_price_per_frame_usd: float = 0.004
    mock_async_frame_threshold: int = 30
    mock_hang_seconds: float = 300.0
    mock_callback_delay_seconds: float = 0.5
    mock_callback_attempts: int = 3
    mock_callback_timeout_seconds: float = 10.0
    mock_rate_limit_retry_after_seconds: int = 2
    mock_truth_file: str | None = None
    log_level: str = "INFO"
