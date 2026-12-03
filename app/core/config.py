"""Application configuration loaded from environment variables."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings read from the .env file and environment."""

    APP_NAME: str = "POS-Cafe"
    APP_ENV: str = "development"
    DEBUG: bool = False
    SECRET_KEY: str = Field(..., repr=False)
    DATABASE_URL: str = Field(..., repr=False)
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 480
    LOGIN_RATE_LIMIT_MAX_ATTEMPTS: int = 5
    LOGIN_RATE_LIMIT_WINDOW_SECONDS: int = 60
    ADMIN_USERNAME: str = "admin"
    ADMIN_EMAIL: str = "admin@poscafe.local"
    ADMIN_FULL_NAME: str = "Cafe Administrator"
    ADMIN_PASSWORD: str | None = Field(default=None, repr=False)
    RAZORPAY_KEY_ID: str | None = Field(default=None, repr=False)
    RAZORPAY_KEY_SECRET: str | None = Field(default=None, repr=False)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
