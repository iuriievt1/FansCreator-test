from functools import lru_cache
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import URL

PROVIDER_NAMES = frozenset({"mock"})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(frozen=True, extra="ignore")

    postgres_host: str
    postgres_port: int = 5432
    postgres_user: str
    postgres_password: SecretStr
    postgres_db: str
    database_pool_size: int = Field(default=10, gt=0)
    redis_url: str
    log_level: str = "INFO"

    moderation_provider: Annotated[tuple[str, ...], NoDecode]

    paid_api_url: str
    paid_api_score_path: str = "/score"
    paid_api_timeout_seconds: float = Field(default=10.0, gt=0)
    paid_api_max_frames_per_request: int = Field(default=8, gt=0)
    provider_callback_url: str
    provider_callback_secret: SecretStr

    block_threshold: float = Field(default=0.8, gt=0, le=1)
    hold_threshold: float = Field(default=0.5, gt=0, le=1)

    worker_concurrency: int = Field(default=8, gt=0)
    worker_idle_wait_seconds: float = Field(default=1.0, gt=0)
    job_lease_seconds: float = Field(default=30.0, gt=0)
    job_max_attempts: int = Field(default=5, gt=0)
    job_retry_delay_seconds: float = Field(default=5.0, ge=0)
    maintenance_interval_seconds: float = Field(default=2.0, gt=0)

    @field_validator("moderation_provider", mode="before")
    @classmethod
    def _split_provider_list(cls, value: object) -> object:
        if isinstance(value, str):
            names = tuple(part.strip() for part in value.split(",") if part.strip())
            unknown = set(names) - PROVIDER_NAMES
            if unknown:
                raise ValueError(f"unknown moderation providers: {sorted(unknown)}")
            if not names:
                raise ValueError("at least one moderation provider is required")
            return names
        return value

    @property
    def database_url(self) -> str:
        return URL.create(
            "postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        ).render_as_string(hide_password=False)


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
