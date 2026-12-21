"""Environment configuration loader for the Personal JARVIS backend."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _parse_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _parse_bool(value: str, default: bool = False) -> bool:
    if not value:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Typed runtime configuration loaded from environment variables."""

    # Auth & server
    api_key: str = field(default_factory=lambda: os.getenv("JARVIS_API_KEY", "").strip())
    host: str = field(default_factory=lambda: os.getenv("HOST", "0.0.0.0").strip())
    port: int = field(default_factory=lambda: int(os.getenv("PORT", "8000")))
    cors_origins: list[str] = field(
        default_factory=lambda: _parse_csv(
            os.getenv(
                "CORS_ORIGINS",
                "http://localhost:8000,http://127.0.0.1:8000,http://localhost:5173",
            )
        )
    )
    serve_web_client: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("SERVE_WEB_CLIENT", "true"), True)
    )

    # Personalization
    user_name: str = field(default_factory=lambda: os.getenv("USER_NAME", "").strip())
    default_city: str = field(default_factory=lambda: os.getenv("DEFAULT_CITY", "Dhaka").strip())
    timezone: str = field(default_factory=lambda: os.getenv("JARVIS_TIMEZONE", "Asia/Dhaka").strip())

    # Gemini (fast primary Flash model + automatic fallback chain on 503/429/timeout)
    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", "").strip())
    gemini_model: str = field(
        default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
    )
    gemini_fallback_models: list[str] = field(
        default_factory=lambda: _parse_csv(
            os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.1-flash-lite,gemini-3.8-flash")
        )
    )
    gemini_temperature: float = field(
        default_factory=lambda: float(os.getenv("GEMINI_TEMPERATURE", "0.45"))
    )
    gemini_timeout_ms: int = field(
        default_factory=lambda: int(os.getenv("GEMINI_TIMEOUT_MS", "25000"))
    )

    # Edge-TTS voices
    tts_voice_en: str = field(
        default_factory=lambda: os.getenv("TTS_VOICE_EN", "en-GB-RyanNeural").strip()
    )
    tts_voice_bn: str = field(
        default_factory=lambda: os.getenv("TTS_VOICE_BN", "bn-BD-PradeepNeural").strip()
    )
    tts_rate: str = field(default_factory=lambda: os.getenv("TTS_RATE", "+4%").strip())

    # Storage & safe workspace for generated code/web artifacts
    db_path: Path = field(
        default_factory=lambda: Path(os.getenv("DB_PATH", str(BASE_DIR / "jarvis.db")))
    )
    workspace_dir: Path = field(
        default_factory=lambda: Path(
            os.getenv("JARVIS_WORKSPACE_DIR", str(BASE_DIR.parent / "workspace"))
        ).resolve()
    )
    max_history_turns: int = field(
        default_factory=lambda: int(os.getenv("MAX_HISTORY_TURNS", "16"))
    )
    max_audio_bytes: int = field(
        default_factory=lambda: int(os.getenv("MAX_AUDIO_MB", "15")) * 1024 * 1024
    )
    agent_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("AGENT_TIMEOUT_SECONDS", "15"))
    )
    confirmation_ttl_seconds: int = field(
        default_factory=lambda: int(os.getenv("CONFIRMATION_TTL_SECONDS", "90"))
    )
    web_client_dir: Path = field(
        default_factory=lambda: BASE_DIR.parent / "web_client"
    )

    @property
    def model_chain(self) -> list[str]:
        seen: list[str] = []
        for m in [self.gemini_model, *self.gemini_fallback_models]:
            if m and m not in seen:
                seen.append(m)
        return seen

    @property
    def is_api_key_configured(self) -> bool:
        return bool(self.api_key) and self.api_key != "change-me-to-a-long-random-secret"

    @property
    def is_gemini_configured(self) -> bool:
        return bool(self.gemini_api_key) and self.gemini_api_key != "your-gemini-api-key"


settings = Settings()
