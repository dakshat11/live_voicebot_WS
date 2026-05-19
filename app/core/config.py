from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional

class Settings(BaseSettings):
    model: str = "gpt-realtime-mini"
    embedding: str = "text-embedding-3-small"
    openai_api_key: Optional[str] = None

    voice: str = "alloy"
    bot_name: str = "Priya"
    company_name: str = "TechnoGrowth Software Solutions"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8"
    )


settings = Settings()
