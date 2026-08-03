"""Environment-driven configuration for :mod:`services.dlp`."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for the DLP service.

    Deliberately narrow: everything about *what* to scan (rule table,
    per-tenant profile map) is DI'd at ``create_app`` time so ops can
    swap scanners without editing this file.
    """

    model_config = SettingsConfigDict(
        env_prefix="CF_DLP_",
        env_file=None,
        extra="ignore",
    )

    # Default profile applied when the request omits `profile` and the
    # tenant has no configured override. Must match one of the three
    # names shipped by cf-dlp (``strict``, ``permissive``, ``shadow``).
    default_profile: str = Field(default="strict", min_length=1)

    # If set, requests without a `tenant` field are rejected. Off in
    # dev to keep smoke-testing simple; on in prod (see Helm chart).
    require_tenant: bool = Field(default=False)


__all__ = ["Settings"]
