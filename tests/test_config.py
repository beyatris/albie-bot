import pytest

from albie.config import ConfigError, load_settings


def test_loads_required_values(env):
    s = load_settings(env)
    assert s.allowed_user_ids == frozenset({111, 222})
    assert s.telegram_token.get_secret_value() == "123456:TEST-TOKEN"
    assert s.sheet_id == "sheet-123"
    assert s.log_level == "INFO"


def test_token_is_not_exposed_in_repr(env):
    assert "TEST-TOKEN" not in repr(load_settings(env))


def test_missing_vars_are_named(env):
    with pytest.raises(ConfigError, match="TELEGRAM_TOKEN, ALLOWED_USER_IDS"):
        load_settings({})
    with pytest.raises(ConfigError, match="GOOGLE_SA_JSON_PATH, SHEET_ID"):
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


def test_log_level_override(env):
    env["LOG_LEVEL"] = "debug"
    assert load_settings(env).log_level == "DEBUG"


def test_missing_service_account_file(env, tmp_path):
    env["GOOGLE_SA_JSON_PATH"] = str(tmp_path / "nope.json")
    with pytest.raises(ConfigError, match="GOOGLE_SA_JSON_PATH"):
        load_settings(env)


def test_settings_are_immutable(env):
    s = load_settings(env)
    with pytest.raises(Exception):
        s.allowed_user_ids = frozenset({999})
