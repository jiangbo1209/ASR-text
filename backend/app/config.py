from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
MAX_FILE_BYTES = 50 * 1024 * 1024


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    db_host: str = "127.0.0.1"
    db_port: int = Field(default=55432, ge=1, le=65535)
    postgres_db: str = "asr_text"
    postgres_user: str = "asr_app"
    postgres_password: SecretStr = Field(min_length=1)
    audio_dir: Path = ROOT / "data" / "audio"
    worker_concurrency: int = Field(default=1, ge=1, le=32)
    worker_poll_seconds: float = Field(default=0.5, gt=0, le=60)
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_timeout_seconds: float = Field(default=30, gt=0, le=600)

    @property
    def llm_configured(self) -> bool:
        return bool(
            self.llm_base_url.strip()
            and self.llm_model.strip()
            and self.llm_api_key.get_secret_value().strip()
        )
