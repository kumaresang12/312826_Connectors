"""Publish-time validation for the Phase 10 `auth_profile` discriminator.

The control plane parses every uploaded `connector.yaml` through
`ConnectorPackage.model_validate`, which recursively validates every
`ConfigField`. Two invariants matter for Phase 10:

1. `auth_profile` must be one of the four supported literals; a typo
   like ``"aws_sts"`` (missing the ``iam_`` prefix) is rejected at
   publish, not at first run.
2. `auth_profile` may only be set when `type == "secret"`; setting it
   on a plain string / number field is a manifest bug and refused.

Both are pydantic checks driven by the model definitions in
`cf_core.config`, so we assert them directly to keep the contract
explicit.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from cf_core import ConfigField, ConfigSchema, SecretRef


class TestConfigFieldAuthProfile:
    def test_secret_field_accepts_all_four_profiles(self) -> None:
        for profile in (
            "oauth2_client_credentials",
            "aws_iam_sts",
            "vault_dynamic",
            "api_key",
        ):
            f = ConfigField(name="token", type="secret", auth_profile=profile)  # type: ignore[arg-type]
            assert f.auth_profile == profile

    def test_secret_field_defaults_to_none(self) -> None:
        f = ConfigField(name="token", type="secret")
        assert f.auth_profile is None

    def test_unknown_profile_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ConfigField(name="token", type="secret", auth_profile="aws_sts")  # type: ignore[arg-type]

    def test_profile_on_non_secret_field_rejected(self) -> None:
        with pytest.raises(ValidationError, match="only valid on ConfigField"):
            ConfigField(name="host", type="string", auth_profile="api_key")  # type: ignore[arg-type]


class TestSecretRefAuthProfile:
    def test_ref_defaults_to_none_profile(self) -> None:
        r = SecretRef(uri="vault://kv/data/x#t")
        assert r.auth_profile is None
        # Legacy refs fall back to api_key so old tenants keep working.
        assert r.effective_profile == "api_key"

    def test_ref_with_declared_profile(self) -> None:
        r = SecretRef(
            uri="vault://kv/data/x#t",
            auth_profile="oauth2_client_credentials",
        )
        assert r.effective_profile == "oauth2_client_credentials"

    def test_ref_rejects_unknown_profile(self) -> None:
        with pytest.raises(ValidationError):
            SecretRef(uri="vault://kv/data/x#t", auth_profile="totally_made_up")  # type: ignore[arg-type]


class TestConfigSchemaWithProfiles:
    def test_mixed_schema_round_trips(self) -> None:
        schema = ConfigSchema(
            fields=(
                ConfigField(name="host", type="string"),
                ConfigField(
                    name="token",
                    type="secret",
                    auth_profile="oauth2_client_credentials",
                ),
                ConfigField(name="password", type="secret", auth_profile="vault_dynamic"),
            )
        )
        # Pydantic serialisation preserves the field. This is what the
        # control plane stores in the packages table.
        dumped = schema.model_dump()
        profiles = {
            f["name"]: f.get("auth_profile") for f in dumped["fields"]
        }
        assert profiles == {
            "host": None,
            "token": "oauth2_client_credentials",
            "password": "vault_dynamic",
        }
