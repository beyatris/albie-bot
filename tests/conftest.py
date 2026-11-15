from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram import Update

ALLOWED = frozenset({111, 222})


def make_update(user_id: int | None, text: str = "/ping", update_id: int = 1) -> MagicMock:
    """A minimal fake Update with an async reply_text."""
    update = MagicMock(spec=Update)
    update.update_id = update_id
    update.effective_user = SimpleNamespace(id=user_id) if user_id is not None else None
    update.effective_message = MagicMock()
    update.effective_message.text = text
    update.effective_message.reply_text = AsyncMock()
    return update


@pytest.fixture
def context() -> MagicMock:
    return MagicMock()


@pytest.fixture
def env(tmp_path) -> dict[str, str]:
    sa = tmp_path / "sa.json"
    sa.write_text("{}")
    return {
        "TELEGRAM_TOKEN": "123456:TEST-TOKEN",
        "ALLOWED_USER_IDS": "111, 222",
        "GOOGLE_SA_JSON_PATH": str(sa),
        "SHEET_ID": "sheet-123",
        "ANTHROPIC_API_KEY": "sk-ant-test",
    }
