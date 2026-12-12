"""Typed settings read from environment variables.

The .env file is loaded by `uv run --env-file .env` locally and by systemd's
EnvironmentFile in production, so this module only reads os.environ.
"""

import os
from collections.abc import Mapping
from datetime import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError, field_validator

DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")  # index = python-telegram-bot's day number
REQUIRED = ("TELEGRAM_TOKEN", "ALLOWED_USER_IDS", "GOOGLE_SA_JSON_PATH", "SHEET_ID", "ANTHROPIC_API_KEY")


class ConfigError(Exception):
    """Raised with a human-readable message; never includes secret values."""


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    telegram_token: SecretStr
    allowed_user_ids: frozenset[int]
    google_sa_json_path: Path
    sheet_id: str
    anthropic_api_key: SecretStr
    log_level: str = "INFO"
    count_day: str = "sun"  # weekly stock count prompt: day and time, Manila time
    count_time: time = time(18, 0)
    orders_poll_minutes: int = 3  # how often the orders tab is checked for new rows
    checkin_time: time = time(20, 0)  # evening "any sales today?" prompt, Manila time
    briefing_time: time = time(7, 0)  # morning briefing, Manila time

    @field_validator("allowed_user_ids", mode="before")
    @classmethod
    def _parse_ids(cls, value: object) -> object:
        if isinstance(value, str):
            parts = [p.strip() for p in value.split(",") if p.strip()]
            if not parts:
                raise ValueError("must list at least one Telegram user ID")
            return frozenset(int(p) for p in parts)
        return value

    @field_validator("log_level")
    @classmethod
    def _check_level(cls, value: str) -> str:
        level = value.upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ValueError("must be DEBUG, INFO, WARNING or ERROR")
        return level

    @field_validator("count_day")
    @classmethod
    def _check_day(cls, value: str) -> str:
        day = value.strip().lower()[:3]
        if day not in DAYS:
            raise ValueError("must be a weekday such as sun or monday")
        return day

    @field_validator("count_time", "checkin_time", "briefing_time", mode="before")
    @classmethod
    def _parse_time(cls, value: object) -> object:
        if isinstance(value, str):
            hh, sep, mm = value.strip().partition(":")
            if not (sep and hh.isdigit() and mm.isdigit() and int(hh) < 24 and int(mm) < 60):
                raise ValueError("must look like 18:00")
            return time(int(hh), int(mm))
        return value

    @field_validator("orders_poll_minutes")
    @classmethod
    def _check_poll(cls, value: int) -> int:
        if not 1 <= value <= 60:
            raise ValueError("must be between 1 and 60")
        return value

    @field_validator("google_sa_json_path")
    @classmethod
    def _check_sa_file(cls, value: Path) -> Path:
        if not value.is_file():
            raise ValueError("service account file not found")
        return value


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    missing = [name for name in REQUIRED if not env.get(name, "").strip()]
    if missing:
        raise ConfigError(f"Missing required environment variables: {', '.join(missing)}")

    raw = {
        "telegram_token": env["TELEGRAM_TOKEN"].strip(),
        "allowed_user_ids": env["ALLOWED_USER_IDS"],
        "google_sa_json_path": env["GOOGLE_SA_JSON_PATH"].strip(),
        "sheet_id": env["SHEET_ID"].strip(),
        "anthropic_api_key": env["ANTHROPIC_API_KEY"].strip(),
    }
    for key in ("LOG_LEVEL", "COUNT_DAY", "COUNT_TIME", "ORDERS_POLL_MINUTES", "CHECKIN_TIME", "BRIEFING_TIME"):
        if env.get(key, "").strip():
            raw[key.lower()] = env[key].strip()

    try:
        return Settings(**raw)
    except ValidationError as exc:
        # Report field names and reasons only, never the input values.
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']).upper()}: {err['msg']}" for err in exc.errors()
        )
        raise ConfigError(f"Invalid configuration: {problems}") from None
