"""Typed settings read from environment variables.

The .env file is loaded by `uv run --env-file .env` locally and by systemd's
EnvironmentFile in production, so this module only reads os.environ.
"""

import os
from collections.abc import Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError, field_validator

REQUIRED = ("TELEGRAM_TOKEN", "ALLOWED_USER_IDS")


class ConfigError(Exception):
    """Raised with a human-readable message; never includes secret values."""


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    telegram_token: SecretStr
    allowed_user_ids: frozenset[int]
    log_level: str = "INFO"
    timezone: str = "Asia/Manila"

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

    @field_validator("timezone")
    @classmethod
    def _check_tz(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    missing = [name for name in REQUIRED if not env.get(name, "").strip()]
    if missing:
        raise ConfigError(f"Missing required environment variables: {', '.join(missing)}")

    raw = {
        "telegram_token": env["TELEGRAM_TOKEN"].strip(),
        "allowed_user_ids": env["ALLOWED_USER_IDS"],
    }
    for key in ("LOG_LEVEL", "TIMEZONE"):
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
