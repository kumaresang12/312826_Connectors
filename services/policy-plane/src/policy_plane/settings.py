"""Environment-driven settings for the policy plane."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration.

    All fields are optional so tests can construct `create_app()` with
    a manually-built engine and skip disk I/O entirely.
    """

    model_config = SettingsConfigDict(
        env_prefix="POLICY_PLANE_",
        env_file=None,
        extra="ignore",
    )

    # Where the Rego bundles live on disk (`deploy/policy/opa/` by
    # default). When set, `create_app` loads every `*.rego` file under
    # the directory into the engine at startup.
    opa_bundles_dir: Path | None = Field(default=None)

    # Live OpenFGA server. When set, the app builds an
    # `HTTPOpenFGAClient` at startup instead of the in-memory backend.
    openfga_api_url: str | None = Field(default=None)
    openfga_store_id: str | None = Field(default=None)
    openfga_model_id: str | None = Field(default=None)

    # Path to the `.fga` file used to bootstrap the in-memory backend.
    # Ignored when `openfga_api_url` is set.
    fga_model_path: Path | None = Field(default=None)


__all__ = ["Settings"]
