
from functools import lru_cache
from pathlib import Path

from pydantic import AnyHttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    app_env: str = "development"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    supabase_url: AnyHttpUrl
    supabase_secret_key: SecretStr

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def get_cors_origins() -> list[str]:
    """Read a comma-separated allowlist for browser PWA origins."""
    origins = [origin.strip().rstrip("/") for origin in get_settings().cors_origins.split(",")]
    return [origin for origin in origins if origin]
