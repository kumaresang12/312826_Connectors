"""Runtime settings for schema-registry-proxy."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict

from schema_registry_proxy.compat import CompatibilityMode


class Settings(BaseSettings):
    """Environment-configurable knobs.

    Everything is opt-in — the defaults are chosen so a fresh
    ``create_app()`` starts up correctly in-process for tests and
    local development.
    """

    model_config = SettingsConfigDict(env_prefix="CF_SCHEMAREG_", extra="ignore")

    # Global default when a subject has no per-subject override.
    default_compatibility: CompatibilityMode = CompatibilityMode.BACKWARD

    # How many versions to keep per subject; 0 means unbounded.
    max_versions_per_subject: int = 0
