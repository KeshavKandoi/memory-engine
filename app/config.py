from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = (
        "postgresql+psycopg://memory_engine:memory_engine@localhost:5432/memory_engine"
    )
    database_pool_size: int = Field(default=10, ge=1, le=200)
    database_max_overflow: int = Field(default=10, ge=0, le=200)
    database_pool_timeout: int = Field(default=10, ge=1, le=120)
    database_pool_recycle: int = Field(default=1800, ge=60, le=86400)

    app_timezone: str = "UTC"
    extraction_mode: Literal["rules", "model", "model_only", "adaptive"] = "rules"

    ollama_enabled: bool = False
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:3b"
    ollama_timeout_seconds: float = Field(default=15.0, gt=0.1, le=120.0)
    ollama_max_concurrency: int = Field(default=2, ge=1, le=16)
    ollama_max_response_bytes: int = Field(default=65536, ge=1024, le=1048576)
    ollama_num_predict: int = Field(default=512, ge=64, le=4096)

    max_note_length: int = Field(default=20000, ge=100, le=200000)
    max_user_id_length: int = Field(default=128, ge=1, le=128)
    change_feed_default_limit: int = Field(default=100, ge=1, le=500)
    change_feed_max_limit: int = Field(default=500, ge=1, le=1000)
    cursor_secret: str = "change-me-local-development-secret"
    include_overdue_in_brief: bool = True
    log_level: str = "INFO"

    @field_validator("app_timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        ZoneInfo(value)
        return value

    @property
    def timezone(self) -> ZoneInfo:
        return ZoneInfo(self.app_timezone)


@lru_cache
def get_settings() -> Settings:
    return Settings()
