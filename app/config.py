"""Application settings, loaded from environment variables or a .env file."""

from functools import lru_cache
from typing import Annotated

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite:///data/cert_dispatch.db"
    upload_dir: str = "uploads"
    max_upload_mb: int = 100
    max_certificate_mb: int = 25
    max_retries: int = 3
    default_delay_seconds: float = 1.0
    smtp_timeout_seconds: int = 30
    retry_backoff_base_seconds: float = 2.0  # waits 2s, 4s, 8s...
    retry_jitter_seconds: float = 0.5
    allowed_extensions: Annotated[list[str], NoDecode] = ["pdf", "png", "jpg", "jpeg"]
    host: str = "127.0.0.1"
    port: int = 8000
    log_dir: str = "data"
    log_level: str = "INFO"

    @field_validator("allowed_extensions", mode="before")
    @classmethod
    def _split_extensions(cls, v: object) -> object:
        if isinstance(v, str):
            return [p.strip().lower().lstrip(".") for p in v.split(",") if p.strip()]
        return v

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
