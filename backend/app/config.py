from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
MAX_FILE_BYTES = 50 * 1024 * 1024
ASRBackend = Literal["mock", "faster_whisper", "bailian_realtime"]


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
    asr_backend: ASRBackend = "mock"
    asr_model: str = Field(default="small", min_length=1)
    asr_device: str = Field(default="cpu", min_length=1)
    asr_compute_type: str = Field(default="int8", min_length=1)
    asr_language: str = ""
    asr_download_root: str = ""
    asr_api_key: SecretStr = SecretStr("")
    asr_ws_url: str = "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"
    asr_hotwords: str = ""
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_timeout_seconds: float = Field(default=30, gt=0, le=600)

    @field_validator("asr_backend", mode="before")
    @classmethod
    def _normalize_asr_backend(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower().replace("-", "_")
        return value

    @field_validator("asr_model", "asr_device", "asr_compute_type")
    @classmethod
    def _strip_required_asr_fields(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("ASR 配置不能为空")
        return value

    @property
    def llm_configured(self) -> bool:
        return bool(
            self.llm_base_url.strip()
            and self.llm_model.strip()
            and self.llm_api_key.get_secret_value().strip()
        )
