"""Настройки приложения. Все значения берутся из переменных окружения или файла .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    bot_token: SecretStr
    data_key: SecretStr
    public_url: str

    database_url: str = "sqlite+aiosqlite:///data/app.db"
    data_dir: Path = Path("data")

    # code     — вход с refresh-токеном, магазин обновляется сам;
    # implicit — только короткий access-токен, входить придётся перед каждым просмотром.
    riot_auth_mode: Literal["code", "implicit"] = "code"
    riot_dpop: bool = True

    catalog_language: str = "ru-RU"
    refresh_cooldown_s: int = 60
    init_data_max_age_s: int = 24 * 3600

    @field_validator("public_url")
    @classmethod
    def _https_only(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("PUBLIC_URL должен начинаться с https:// — иначе Telegram не откроет Mini App")
        return value.rstrip("/")


@lru_cache
def get_settings() -> Settings:
    return Settings()
