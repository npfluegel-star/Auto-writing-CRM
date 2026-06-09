"""Application configuration.

Loaded once at import time from environment variables (and a local .env file when
present). Railway injects a ``DATABASE_URL`` in the plain ``postgresql://`` form; we
coerce it to the psycopg3 async driver form the rest of the app expects.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _coerce_async_dsn(dsn: str) -> str:
    """Normalize a Postgres DSN to the SQLAlchemy + psycopg3 async form.

    Railway / Heroku style URLs come as ``postgres://`` or ``postgresql://``.
    SQLAlchemy's async engine needs an explicit ``+psycopg`` driver suffix.
    """
    if dsn.startswith("postgres://"):
        dsn = "postgresql://" + dsn[len("postgres://") :]
    if dsn.startswith("postgresql://"):
        dsn = "postgresql+psycopg://" + dsn[len("postgresql://") :]
    return dsn


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Core
    database_url: str = Field(default="postgresql+psycopg://crm:crm@localhost:5432/crm")
    secret_key: str = Field(default="change-me-in-production")
    frontend_origins: str = Field(default="http://localhost:3000")
    public_base_url: str = Field(default="http://localhost:8000")
    app_env: str = Field(default="local")

    # Worker
    worker_poll_interval_seconds: float = Field(default=2.0)
    worker_max_attempts: int = Field(default=5)

    # Google OAuth (Phase 2)
    google_client_id: str = Field(default="")
    google_client_secret: str = Field(default="")

    # Google push — Phase 2/3
    gmail_pubsub_topic: str = Field(default="")  # projects/<proj>/topics/<topic>
    google_pubsub_verification_token: str = Field(default="")  # Gmail Pub/Sub push token
    google_calendar_channel_token: str = Field(default="")  # Calendar watch channel token

    # Anthropic (Phase 2)
    anthropic_api_key: str = Field(default="")
    anthropic_extraction_model: str = Field(default="claude-haiku-4-5")
    anthropic_resolution_model: str = Field(default="claude-sonnet-4-6")

    # Recall.ai (Phase 4)
    recall_api_key: str = Field(default="")
    recall_api_base: str = Field(default="https://us-east-1.recall.ai")
    recall_webhook_secret: str = Field(default="")  # Svix signing secret (whsec_...)

    # Harmonic (Phase 5)
    harmonic_api_key: str = Field(default="")

    # Embeddings / semantic search (Phase 6)
    voyage_api_key: str = Field(default="")
    embedding_model: str = Field(default="voyage-3")

    # Reconnect nudges (Phase 6): default staleness threshold in days.
    nudge_default_days: int = Field(default=30)

    @field_validator("database_url")
    @classmethod
    def _normalize_db_url(cls, v: str) -> str:
        return _coerce_async_dsn(v)

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.frontend_origins.split(",") if o.strip()]

    @property
    def google_redirect_uri(self) -> str:
        return f"{self.public_base_url.rstrip('/')}/api/auth/google/callback"

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"


# Fixed embedding dimension. Must match the pgvector column width; changing it requires a
# migration. voyage-3 emits 1024-d vectors; the dev fallback matches.
EMBEDDING_DIM = 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
