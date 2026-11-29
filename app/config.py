"""Environment-based settings. Values come from `.env` (see `.env.example`, doc 02)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    # Business defaults (owner can change name/phone/hours on the Settings page)
    business_name: str = "Vennela Associates"
    business_tagline: str = "RTA works & insurance"
    area: str = "Karmanghat"
    city: str = "Hyderabad"
    owner_name: str = "Owner"
    owner_phone: str = ""
    working_hours: str = "10:00-19:00"
    default_language: str = "te"
    timezone: str = "Asia/Kolkata"

    # Storage
    database_url: str = f"sqlite:///{(BASE_DIR / 'data' / 'vennela.db').as_posix()}"
    storage_dir: Path = BASE_DIR / "data" / "files"
    file_encryption_key: str = ""  # Fernet key; documents can't be uploaded without it
    run_migrations: bool = True    # run Alembic on startup

    # Voice platform -> our API
    voice_platform: str = "generic_json"  # generic_json | huskyvoice | sarvam | bolna
    voice_tool_secret: str = Field(default="", validation_alias=AliasChoices("VOICE_TOOL_SECRET", "AGENT_API_SECRET"))
    voice_platform_api_key: str = ""
    voice_agent_id: str = ""

    # Office app login
    session_secret: str = ""
    cookie_secure: bool = False  # true in production (HTTPS only)
    session_hours: int = 12      # login expires after this many hours without use
    demo_login: bool = False     # one-click demo login buttons (local testing only — never in production)

    # WhatsApp: console = record in DB/log only, nothing sent
    whatsapp_provider: str = Field(default="console", validation_alias=AliasChoices("WHATSAPP_PROVIDER", "WA_PROVIDER"))

    # Daily jobs
    reminder_scheduler: bool = True
    reminder_hour: int = 18
    document_retention_days: int = 180   # scans: deleted this long after the job is done (doc 09 E21)
    recording_retention_days: int = 180  # call recordings (doc 09 E20); transcripts/summaries are kept


@lru_cache
def get_settings() -> Settings:
    return Settings()
