from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    database_url: str = "sqlite:///./pilgrim.db"
    run_worker_in_process: bool = False

    admin_email: str = ""
    admin_password: SecretStr = SecretStr("")
    session_secret: SecretStr = SecretStr("")

    telegram_bot_token: SecretStr = SecretStr("")
    telegram_chat_id: str = ""
    email_provider: Literal["resend", "brevo"] = "resend"
    resend_api_key: SecretStr = SecretStr("")
    brevo_api_key: SecretStr = SecretStr("")
    email_from: str = ""
    email_test_recipient: str = ""

    llm_provider: Literal["openai", "gemini", "groq"] = "openai"
    llm_model: str = "gpt-4o-mini"
    llm_api_key: SecretStr = SecretStr("")
    llm_timeout_seconds: float = Field(default=30, gt=0, le=120)
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    publish_timeout_seconds: float = Field(default=20, gt=0, le=120)
    max_publish_retries: int = Field(default=3, ge=0, le=10)
    worker_poll_seconds: float = Field(default=5, gt=0, le=60)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
