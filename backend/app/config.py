from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import URL

PAID_API_PROVIDER = "mock"
MODEL_SERVICE_PROVIDER = "real"
PROVIDER_NAMES = frozenset({PAID_API_PROVIDER, MODEL_SERVICE_PROVIDER})


class FaultInjection(StrEnum):
    NONE = ""
    CRASH_AFTER_PROVIDER_RESPONSE = "crash_after_provider_response"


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
    provider_callback_url: str
    provider_callback_secret: SecretStr
    provider_callback_deadline_seconds: float = Field(default=120.0, gt=0)

    model_service_url: str | None = None
    model_service_timeout_seconds: float = Field(default=60.0, gt=0)
    model_service_batch_size: int = Field(default=8, gt=0)

    upload_dir: Path
    upload_max_bytes: int = Field(default=200 * 1024 * 1024, gt=0)
    video_sample_fps: float = Field(default=1.0, gt=0)
    video_max_seconds: float = Field(default=600.0, gt=0)
    frame_max_side: int = Field(default=640, gt=0)
    frame_jpeg_quality: int = Field(default=85, ge=1, le=95)

    block_threshold: float = Field(default=0.8, gt=0, le=1)
    hold_threshold: float = Field(default=0.5, gt=0, le=1)
    adult_age: int = Field(gt=0)

    triage_clear_max_skin_ratio: float = Field(default=0.05, ge=0, le=1)
    triage_phash_max_distance: int = Field(default=8, ge=0)
    triage_max_skin_delta: float = Field(default=0.1, ge=0, le=1)
    triage_max_age_drop: float = Field(default=2.0, ge=0)
    document_max_frames: int = Field(default=3600, gt=0)

    worker_concurrency: int = Field(default=8, gt=0)
    worker_max_running_per_workspace: int = Field(default=4, gt=0)
    worker_idle_wait_seconds: float = Field(default=1.0, gt=0)
    job_lease_seconds: float = Field(default=30.0, gt=0)
    job_heartbeat_seconds: float = Field(default=10.0, gt=0)
    maintenance_interval_seconds: float = Field(default=1.0, gt=0)
    recovery_batch_size: int = Field(default=500, gt=0)

    retry_max_timeout: int = Field(default=2, ge=0)
    retry_max_rate_limited: int = Field(default=5, ge=0)
    retry_max_server_error: int = Field(default=3, ge=0)
    retry_max_malformed: int = Field(default=0, ge=0)
    retry_max_unexpected: int = Field(default=3, ge=0)
    retry_backoff_base_seconds: float = Field(default=1.0, ge=0)
    retry_backoff_max_seconds: float = Field(default=30.0, ge=0)
    rate_limit_default_retry_after_seconds: float = Field(default=5.0, ge=0)

    breaker_failure_threshold: int = Field(default=5, gt=0)
    breaker_failure_window_seconds: float = Field(default=60.0, gt=0)
    breaker_cooldown_seconds: float = Field(default=5.0, gt=0)

    fault_injection: FaultInjection = FaultInjection.NONE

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

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.hold_threshold >= self.block_threshold:
            raise ValueError("hold_threshold must be lower than block_threshold")
        if self.job_heartbeat_seconds >= self.job_lease_seconds:
            raise ValueError("job_heartbeat_seconds must be shorter than job_lease_seconds")
        if MODEL_SERVICE_PROVIDER in self.moderation_provider and not self.model_service_url:
            raise ValueError("MODEL_SERVICE_URL is required when the real provider is enabled")
        return self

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
