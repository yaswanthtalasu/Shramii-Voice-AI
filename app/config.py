"""Environment configuration loading and validation."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class ConfigurationError(ValueError):
    """Raised when required application configuration is missing or invalid."""


class Settings(BaseModel):
    """Validated application settings loaded from environment variables."""

    database_url: str = Field(..., min_length=1, description="PostgreSQL SQLAlchemy URL")
    mongodb_uri: str = Field(..., min_length=1, description="MongoDB connection URI")
    mongodb_database: str = Field(..., min_length=1, description="MongoDB database name")

    # Phase 2+: LLM & Tracing
    gemini_api_key: str | None = Field(default=None)
    gemini_model: str = Field(default="gemini-3.5-flash-lite")
    langsmith_api_key: str | None = Field(default=None)
    langsmith_project: str = Field(default="shramii-voice-ai-agent")
    langsmith_endpoint: str | None = Field(default=None)

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned.startswith(("postgresql://", "postgresql+psycopg://", "postgresql+psycopg2://")):
            raise ValueError(
                "DATABASE_URL must be a valid PostgreSQL connection string "
                "(e.g. postgresql+psycopg://user:password@localhost:5432/shramii_voice_ai)."
            )
        return cleaned

    @field_validator("mongodb_uri")
    @classmethod
    def validate_mongodb_uri(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned.startswith(("mongodb://", "mongodb+srv://")):
            raise ValueError(
                "MONGODB_URI must start with 'mongodb://' or 'mongodb+srv://'."
            )
        return cleaned

    @field_validator("mongodb_database")
    @classmethod
    def validate_mongodb_database(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("MONGODB_DATABASE must not be empty.")
        return cleaned


def load_settings(env_file: Path | str | None = None) -> Settings:
    """Load and validate required database settings from environment / .env file."""
    target_env = Path(env_file) if env_file else PROJECT_ROOT / ".env"
    if target_env.exists():
        load_dotenv(dotenv_path=target_env, override=False)

    missing = [
        var
        for var in ("DATABASE_URL", "MONGODB_URI", "MONGODB_DATABASE")
        if not os.getenv(var, "").strip()
    ]
    if missing:
        raise ConfigurationError(
            "Missing required environment variable(s): "
            f"{', '.join(missing)}. "
            "Copy .env.example to .env and configure PostgreSQL and MongoDB settings."
        )

    try:
        return Settings(
            database_url=os.environ["DATABASE_URL"],
            mongodb_uri=os.environ["MONGODB_URI"],
            mongodb_database=os.environ["MONGODB_DATABASE"],
            gemini_api_key=os.getenv("GEMINI_API_KEY") or None,
            gemini_model=os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite",
            langsmith_api_key=os.getenv("LANGSMITH_API_KEY") or None,
            langsmith_project=os.getenv("LANGSMITH_PROJECT") or "shramii-voice-ai-agent",
            langsmith_endpoint=(
                os.getenv("LANGSMITH_ENDPOINT")
                or os.getenv("LANGCHAIN_ENDPOINT")
                or None
            ),
        )
    except Exception as exc:
        raise ConfigurationError(f"Invalid configuration: {exc}") from exc


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached validated settings."""
    return load_settings()
