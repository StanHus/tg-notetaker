"""Configuration loader — env vars and .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Config:
    """Application configuration loaded from environment."""

    # Telegram MTProto credentials (from https://my.telegram.org)
    tg_api_id: int
    tg_api_hash: str
    tg_phone: str

    # OpenAI (Whisper transcription)
    openai_api_key: str

    # OpenClaw gateway (optional, for AI summary)
    openclaw_gateway_url: str = ""
    openclaw_gateway_token: str = ""

    # Anthropic (fallback for summary)
    anthropic_api_key: str = ""

    # Groups to watch for voice chats
    watch_groups: list[int] = field(default_factory=list)

    # Shadow bot ID for forwarding meeting notes (optional)
    shadow_bot_id: int = 0

    # Session storage
    session_dir: Path = Path("session")

    # Audio settings
    sample_rate: int = 48_000  # pytgcalls default
    whisper_sample_rate: int = 16_000  # Whisper expects 16kHz
    silence_threshold_ms: int = 1500  # silence detection threshold
    max_chunk_duration_s: int = 30  # max audio chunk before forced transcription

    @property
    def has_openclaw(self) -> bool:
        return bool(self.openclaw_gateway_url and self.openclaw_gateway_token)

    @property
    def has_anthropic(self) -> bool:
        return bool(self.anthropic_api_key)

    @property
    def can_summarize(self) -> bool:
        return self.has_openclaw or self.has_anthropic


def load_config(
    env_file: str | Path | None = None,
    require_telegram: bool = True,
) -> Config:
    """Load configuration from env vars, with optional .env file.

    Args:
        env_file: Path to a .env file to load.
        require_telegram: If True, raise if TG credentials are missing.
            Set to False for commands that don't need Telegram access
            (e.g. transcribe from file).
    """
    if env_file:
        load_dotenv(env_file)
    else:
        load_dotenv()  # looks for .env in cwd

    api_id = os.getenv("TG_API_ID", "")
    api_hash = os.getenv("TG_API_HASH", "")
    phone = os.getenv("TG_PHONE", "")

    if require_telegram:
        if not api_id:
            raise ValueError("TG_API_ID is required (get it from https://my.telegram.org)")
        if not api_hash:
            raise ValueError("TG_API_HASH is required (get it from https://my.telegram.org)")
        if not phone:
            raise ValueError("TG_PHONE is required (international format, e.g. +1234567890)")

    openai_key = os.getenv("OPENAI_API_KEY")
    if not openai_key:
        raise ValueError("OPENAI_API_KEY is required (for Whisper transcription)")

    watch_raw = os.getenv("WATCH_GROUPS", "")
    watch_groups = [int(g.strip()) for g in watch_raw.split(",") if g.strip()]

    return Config(
        tg_api_id=int(api_id) if api_id else 0,
        tg_api_hash=api_hash,
        tg_phone=phone,
        openai_api_key=openai_key,
        openclaw_gateway_url=os.getenv("OPENCLAW_GATEWAY_URL", ""),
        openclaw_gateway_token=os.getenv("OPENCLAW_GATEWAY_TOKEN", ""),
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", ""),
        watch_groups=watch_groups,
        shadow_bot_id=int(os.getenv("SHADOW_BOT_ID", "0")),
    )
