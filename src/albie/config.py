"""Typed settings read from environment variables.

The .env file is loaded by `uv run --env-file .env` locally and by systemd's
EnvironmentFile in production, so this module only reads os.environ.
"""

import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError, field_validator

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
    for key in ("LOG_LEVEL",):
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
