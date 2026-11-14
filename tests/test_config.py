import pytest

from albie.config import ConfigError, load_settings


def test_loads_required_values(env):
    s = load_settings(env)
    assert s.allowed_user_ids == frozenset({111, 222})
    assert s.telegram_token.get_secret_value() == "123456:TEST-TOKEN"
    assert s.log_level == "INFO"
    assert s.timezone == "Asia/Manila"


def test_token_is_not_exposed_in_repr(env):
    assert "TEST-TOKEN" not in repr(load_settings(env))


def test_missing_vars_are_named(env):
    with pytest.raises(ConfigError, match="TELEGRAM_TOKEN, ALLOWED_USER_IDS"):
        load_settings({})


def test_blank_counts_as_missing(env):
    env["ALLOWED_USER_IDS"] = "  "
    with pytest.raises(ConfigError, match="ALLOWED_USER_IDS"):
        load_settings(env)


def test_bad_user_id_reports_field_without_value(env):
    env["ALLOWED_USER_IDS"] = "111,abc"
    with pytest.raises(ConfigError) as exc:
        load_settings(env)
    assert "ALLOWED_USER_IDS" in str(exc.value)
    assert "TEST-TOKEN" not in str(exc.value)


def test_optional_overrides(env):
    env |= {"LOG_LEVEL": "debug", "TIMEZONE": "UTC"}
    s = load_settings(env)
    assert s.log_level == "DEBUG"
    assert s.timezone == "UTC"


def test_unknown_timezone_rejected(env):
    env["TIMEZONE"] = "Mars/Olympus"
    with pytest.raises(ConfigError, match="TIMEZONE"):
        load_settings(env)


def test_settings_are_immutable(env):
    s = load_settings(env)
    with pytest.raises(Exception):
        s.allowed_user_ids = frozenset({999})
