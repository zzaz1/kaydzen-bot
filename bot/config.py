from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from functools import lru_cache
from typing import Annotated


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    bot_token: str
    admin_ids: Annotated[list[int], NoDecode] = []
    anthropic_api_key: str | None = None
    claude_model: str = "claude-opus-5-5"
    database_url: str = "sqlite+aiosqlite:///data/bot.db"
    overdue_days: int = 3
    # Чи враховувати базу знань при аналізі фото браку
    kb_in_defect: bool = True

    @field_validator("admin_ids", mode="before")
    @classmethod
    def _split_ids(cls, v):
        if isinstance(v, str):
            return [int(x) for x in v.replace(" ", "").split(",") if x]
        if isinstance(v, int):
            return [v]
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
