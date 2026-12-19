from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


AVAILABLE_GROQ_MODELS = [
    {"id": "openai/gpt-oss-120b", "label": "GPT-OSS 120B", "tier": "Flagship Reasoning"},
    {"id": "qwen/qwen3.8-27b", "label": "Qwen 3.8 27B", "tier": "Balanced DevOps"},
    {"id": "openai/gpt-oss-20b", "label": "GPT-OSS 20B", "tier": "Ultra-Fast"},
]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parent.parent / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    hindsight_base_url: str = "https://api.hindsight.vectorize.io"
    hindsight_api_key: str = ""
    hindsight_bank_id: str = "sre-prod-team"

    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    groq_base_url: str = "https://api.groq.com/openai/v1"

    cors_origins: list[str] = [
        "http://127.0.0.1:5174",
        "http://localhost:5174",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ]
    database_path: str = "incidents.db"

    def resolved_db_path(self) -> Path:
        p = Path(self.database_path)
        if p.is_absolute():
            return p
        return Path(__file__).resolve().parent.parent / p


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
