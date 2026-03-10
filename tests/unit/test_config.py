import pytest
from pydantic import ValidationError


# -----------------------
# Helpers
# -----------------------

def load_settings(monkeypatch, **env):
    """
    Utility to load settings with custom env vars.
    """
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    from reinvention_ai_connectors.config import Settings
    return Settings()


# -----------------------
# Default values
# -----------------------

def test_settings_load_defaults():
    from reinvention_ai_connectors.config import settings

    assert settings.APP_NAME == "Connectors API"
    assert settings.VERSION == "1.0.0"
    assert settings.REGION == "US-EAST"
    assert settings.DEBUG is False

    assert settings.DATABASE_URL.startswith("postgresql")
    assert settings.DB_POOL_SIZE == 10
    assert settings.DB_MAX_OVERFLOW == 20

    assert settings.REDIS_URL.startswith("redis://")
    assert settings.REDIS_IDEMPOTENCY_TTL == 3600

    assert settings.OPA_URL == "http://localhost:8181"
    assert settings.OPA_TIMEOUT == 5

    assert settings.ALLOWED_ORIGINS == ["*"]
    assert settings.PII_DETECTION_ENABLED is True
    assert settings.MAX_PAYLOAD_SIZE_MB == 10


# -----------------------
# Environment overrides
# -----------------------

def test_env_override_simple_string(monkeypatch):
    settings = load_settings(
        monkeypatch,
        APP_NAME="Test API",
        REGION="EU-WEST",
    )

    assert settings.APP_NAME == "Test API"
    assert settings.REGION == "EU-WEST"


def test_env_override_integer(monkeypatch):
    settings = load_settings(
        monkeypatch,
        DB_POOL_SIZE="25",
        OPA_TIMEOUT="15",
    )

    assert settings.DB_POOL_SIZE == 25
    assert settings.OPA_TIMEOUT == 15


def test_env_override_boolean(monkeypatch):
    settings = load_settings(
        monkeypatch,
        DEBUG="true",
        PII_DETECTION_ENABLED="false",
    )

    assert settings.DEBUG is True
    assert settings.PII_DETECTION_ENABLED is False


# -----------------------
# List parsing
# -----------------------

def test_allowed_origins_list(monkeypatch):
    settings = load_settings(
        monkeypatch,
        ALLOWED_ORIGINS='["https://example.com","https://test.com"]',
    )

    assert isinstance(settings.ALLOWED_ORIGINS, list)
    assert settings.ALLOWED_ORIGINS == [
        "https://example.com",
        "https://test.com",
    ]


# -----------------------
# URL fields
# -----------------------

def test_opa_url_format():
    from reinvention_ai_connectors.config import settings

    assert "http" in settings.OPA_URL
    assert "8181" in settings.OPA_URL or "localhost" in settings.OPA_URL


def test_vault_url_override(monkeypatch):
    settings = load_settings(
        monkeypatch,
        VAULT_URL="https://vault.internal",
    )

    assert settings.VAULT_URL == "https://vault.internal"


# -----------------------
# Invalid values
# -----------------------

def test_invalid_integer_raises_error(monkeypatch):
    monkeypatch.setenv("OPA_TIMEOUT", "not-a-number")

    from reinvention_ai_connectors.config import Settings

    with pytest.raises(ValidationError):
        Settings()


def test_invalid_boolean_raises_error(monkeypatch):
    monkeypatch.setenv("DEBUG", "not-a-bool")

    from reinvention_ai_connectors.config import Settings

    with pytest.raises(ValidationError):
        Settings()


# -----------------------
# Isolation
# -----------------------

def test_env_does_not_leak_between_tests(monkeypatch):
    settings = load_settings(
        monkeypatch,
        REGION="AP-SOUTH",
    )

    assert settings.REGION == "AP-SOUTH"

    # reload without env override
    monkeypatch.delenv("REGION", raising=False)
    from reinvention_ai_connectors.config import Settings
    fresh_settings = Settings()

    assert fresh_settings.REGION == "US-EAST"
