from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-backed configuration; secret values never appear in repr output."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="JARVIS_ACQ_",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    environment: Literal["development", "test", "production"] = "development"
    host: str = "127.0.0.1"
    port: int = Field(default=8788, ge=1, le=65535)
    database_url: str = "sqlite:///./data/acquisition.sqlite3"
    log_dir: Path = Path("./logs")
    profile_dir: Path = Path("./profiles")
    knowledge_dir: Path = Path("./knowledge")
    backup_dir: Path = Path("./backups")
    download_dir: Path = Path("./downloads")
    public_base_url: str = "http://127.0.0.1:8788"
    api_admin_token: SecretStr | None = None
    auto_migrate: bool = True
    scheduler_enabled: bool = True
    log_level: str = "INFO"

    ebay_client_id: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("EBAY_CLIENT_ID", "JARVIS_ACQ_EBAY_CLIENT_ID"),
    )
    ebay_client_secret: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("EBAY_CLIENT_SECRET", "JARVIS_ACQ_EBAY_CLIENT_SECRET"),
    )
    ebay_marketplace_id: str = Field(
        default="EBAY_GB",
        validation_alias=AliasChoices("EBAY_MARKETPLACE_ID", "JARVIS_ACQ_EBAY_MARKETPLACE_ID"),
    )
    ebay_cache_ttl_seconds: int = Field(default=120, ge=0, le=3600)
    ebay_search_page_size: int = Field(default=100, ge=1, le=200)
    ebay_search_max_pages: int = Field(default=3, ge=1, le=10)
    ebay_detail_enrichment_limit: int = Field(default=75, ge=1, le=500)

    ai_mode: Literal["off", "manual", "openai", "local"] = Field(
        default="off", validation_alias=AliasChoices("AI_MODE", "JARVIS_ACQ_AI_MODE")
    )
    openai_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENAI_API_KEY", "JARVIS_ACQ_OPENAI_API_KEY"),
    )
    openai_model: str = Field(
        default="gpt-5.6-terra",
        validation_alias=AliasChoices("OPENAI_MODEL", "JARVIS_ACQ_OPENAI_MODEL"),
    )
    openai_light_model: str = Field(
        default="gpt-5.6-luna",
        validation_alias=AliasChoices("OPENAI_LIGHT_MODEL", "JARVIS_ACQ_OPENAI_LIGHT_MODEL"),
    )
    openai_base_url: str = Field(
        default="https://api.openai.com/v1",
        validation_alias=AliasChoices("OPENAI_BASE_URL", "JARVIS_ACQ_OPENAI_BASE_URL"),
    )

    telegram_bot_token: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("TELEGRAM_BOT_TOKEN", "JARVIS_ACQ_TELEGRAM_BOT_TOKEN"),
    )
    telegram_chat_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("TELEGRAM_CHAT_ID", "JARVIS_ACQ_TELEGRAM_CHAT_ID"),
    )

    listing_freshness_hours: int = Field(default=24, ge=1, le=720)
    alert_quiet_minutes: int = Field(default=60, ge=0, le=10080)
    notification_retry_minutes: int = Field(default=5, ge=1, le=1440)
    max_image_bytes: int = Field(default=10 * 1024 * 1024, ge=1024, le=50 * 1024 * 1024)
    max_concurrent_scans: Literal[1] = 1

    @field_validator(
        "ebay_client_id",
        "ebay_client_secret",
        "openai_api_key",
        "telegram_bot_token",
        "api_admin_token",
        mode="before",
    )
    @classmethod
    def empty_secret_is_none(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("telegram_chat_id", mode="before")
    @classmethod
    def empty_string_is_none(cls, value: object) -> object:
        return None if value == "" else value

    def ensure_directories(self) -> None:
        for path in (self.log_dir, self.backup_dir, self.download_dir):
            path.expanduser().resolve().mkdir(parents=True, exist_ok=True)
        if self.database_url.startswith("sqlite:///"):
            db_path = Path(self.database_url.removeprefix("sqlite:///"))
            db_path.expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)

    def public_status(self) -> dict[str, object]:
        return {
            "environment": self.environment,
            "host": self.host,
            "port": self.port,
            "database_backend": self.database_url.split(":", maxsplit=1)[0],
            "public_base_url": self.public_base_url,
            "ai_mode": self.ai_mode,
            "openai_model": self.openai_model if self.ai_mode == "openai" else None,
            "scheduler_enabled": self.scheduler_enabled,
            "ebay_configured": bool(self.ebay_client_id and self.ebay_client_secret),
            "openai_configured": bool(self.openai_api_key and self.ai_mode == "openai"),
            "telegram_configured": bool(self.telegram_bot_token and self.telegram_chat_id),
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
