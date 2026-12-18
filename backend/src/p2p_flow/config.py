"""Application configuration loaded from environment variables and .env files."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent


def _default_upload_dir() -> Path:
    if os.environ.get("VERCEL"):
        return Path("/tmp/p2p_uploads")
    return BACKEND_DIR / "data" / "uploads"


def normalize_psycopg_url(url: str) -> str:
    """Ensure SQLAlchemy routes Postgres URLs through psycopg v3."""
    if not url:
        return url
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


class Settings(BaseSettings):
    """Runtime settings for P2P Compliance Flow."""

    model_config = SettingsConfigDict(
        env_file=(str(PROJECT_ROOT / ".env"), str(BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = Field(default="", alias="DATABASE_URL")
    database_url_unpooled: str = Field(default="", alias="DATABASE_URL_UNPOOLED")

    subq_api_key: str = Field(default="", alias="SUBQ_API_KEY")
    subq_base_url: str = Field(default="https://api.subq.ai/v1", alias="SUBQ_BASE_URL")
    subq_model: str = Field(default="subq-savant-1.4", alias="SUBQ_MODEL")

    embedding_provider: str = Field(default="local", alias="EMBEDDING_PROVIDER")
    embedding_model: str = Field(default="text-embedding-3-small", alias="EMBEDDING_MODEL")
    embedding_dim: int = Field(default=384, alias="EMBEDDING_DIM")

    auto_approve_limit_cents: int = Field(default=500_000, alias="AUTO_APPROVE_LIMIT_CENTS")
    upload_dir: Path = Field(default_factory=_default_upload_dir, alias="UPLOAD_DIR")
    max_upload_mb: int = Field(default=50, alias="MAX_UPLOAD_MB")
    vision_page_batch_size: int = Field(default=4, alias="VISION_PAGE_BATCH_SIZE")
    allowed_origins: str = Field(
        default="http://localhost:3000,http://127.0.0.1:3000",
        alias="ALLOWED_ORIGINS",
    )

    @field_validator("database_url", "database_url_unpooled", mode="before")
    @classmethod
    def _normalize_db_url(cls, value: str) -> str:
        return normalize_psycopg_url(value or "")

    @field_validator("upload_dir", mode="before")
    @classmethod
    def _resolve_upload_dir(cls, value: str | Path) -> Path:
        if os.environ.get("VERCEL") and str(value) == "./data/uploads":
            return Path("/tmp/p2p_uploads")
        path = Path(value)
        if not path.is_absolute():
            return (BACKEND_DIR / path).resolve()
        return path

    @property
    def cors_origins(self) -> list[str]:
        origins = [item.strip() for item in self.allowed_origins.split(",") if item.strip()]
        for env_key in ("VERCEL_URL", "VERCEL_BRANCH_URL", "VERCEL_PROJECT_PRODUCTION_URL"):
            host = os.environ.get(env_key, "").strip()
            if host:
                origin = host if host.startswith(("http://", "https://")) else f"https://{host}"
                if origin not in origins:
                    origins.append(origin)
        return origins

    @property
    def unpooled_or_default_db_url(self) -> str:
        return self.database_url_unpooled or self.database_url

    @property
    def has_live_subq_key(self) -> bool:
        key = self.subq_api_key.strip()
        return bool(key) and key != "your_subq_api_key_here"


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
