"""Connection configuration and its schema definition."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, field_validator

from cf_core._base import CFModel

ConfigFieldType = Literal["string", "integer", "number", "boolean", "secret", "object", "array"]

# Phase 10 — the four auth engines the auth-broker supports. A manifest
# declares which engine a `secret` field expects at *publish time*; the
# runtime broker then knows which credential shape to mint per run.
#
# - `oauth2_client_credentials`: broker mints an OAuth2 access token
#   from a Vault-stored client_id / client_secret; connectors receive
#   the bearer token as the resolved value.
# - `aws_iam_sts`: broker assume-roles via Vault's AWS engine and
#   returns temporary STS credentials.
# - `vault_dynamic`: broker leases dynamic DB or PKI credentials with
#   short TTLs; the credential carries a revocable lease id.
# - `api_key`: last-resort static KV read (matches the Phase 2 path).
#
# `None` on a `SecretRef` means "legacy behaviour": the runtime treats
# it as `api_key` so every ref written before Phase 10 still resolves.
AuthProfile = Literal[
    "oauth2_client_credentials",
    "aws_iam_sts",
    "vault_dynamic",
    "api_key",
]

AUTH_PROFILES: frozenset[str] = frozenset(
    (
        "oauth2_client_credentials",
        "aws_iam_sts",
        "vault_dynamic",
        "api_key",
    )
)


class ConfigField(CFModel):
    """One field in a connector's connection-config schema."""

    name: str = Field(..., pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    type: ConfigFieldType
    required: bool = True
    description: str = Field(default="", max_length=1000)
    default: Any = None
    # `secret` fields must be supplied as a SecretRef, not a literal value.
    # Phase 10: for `type == "secret"` fields, declare which auth engine
    # the broker should use. Omitted ⇒ legacy `api_key` behaviour.
    auth_profile: AuthProfile | None = None

    @field_validator("auth_profile")
    @classmethod
    def _profile_only_on_secret(cls, value: AuthProfile | None, info: Any) -> AuthProfile | None:
        # Enforced only when the field type is `secret`. Non-secret
        # fields carrying an `auth_profile` are nonsense and refused at
        # publish time so we catch manifest mistakes early.
        if value is not None:
            declared_type = info.data.get("type")
            if declared_type != "secret":
                raise ValueError(
                    "auth_profile is only valid on ConfigField(type='secret')"
                )
        return value


class ConfigSchema(CFModel):
    """The declarative shape of a connector's connection config."""

    fields: tuple[ConfigField, ...] = Field(default_factory=tuple)

    @field_validator("fields")
    @classmethod
    def _unique_names(cls, value: tuple[ConfigField, ...]) -> tuple[ConfigField, ...]:
        names = [f.name for f in value]
        if len(names) != len(set(names)):
            raise ValueError("ConfigSchema.fields must have unique names")
        return value


class SecretRef(CFModel):
    """A pointer to a secret. Never carries the secret value itself.

    The control plane stores only these refs (ADR-0002); the runtime
    resolves them per-run via Vault using the worker's SPIFFE identity.

    Phase 10 adds `auth_profile`: the engine the broker should mint
    from. Refs written before Phase 10 have `auth_profile is None` and
    the runtime falls back to `api_key` (a straight KV read), so
    upgrades are transparent for existing tenants.
    """

    uri: str = Field(
        ...,
        pattern=r"^vault://[A-Za-z0-9._\-/]+(#[A-Za-z0-9._\-]+)?$",
        description="Vault URI, e.g. 'vault://kv/data/tenants/acme/salesforce#token'.",
    )
    auth_profile: AuthProfile | None = Field(
        default=None,
        description=(
            "Which auth-broker engine mints this credential per run. "
            "When omitted the runtime treats the ref as `api_key` "
            "(a straight KV read), matching Phase 2 behaviour."
        ),
    )

    @property
    def effective_profile(self) -> AuthProfile:
        """Return the profile the broker should use for this ref.

        Callers should prefer this over reading `auth_profile` directly
        so the `None`→`api_key` fallback is applied in exactly one
        place.
        """
        return self.auth_profile or "api_key"


class ConnectionConfig(CFModel):
    """A tenant-scoped, validated configuration for a specific connector.

    `values` holds non-secret fields; `secret_refs` maps secret field
    names to their `SecretRef`. The runtime merges them at execution
    time.
    """

    connector: str = Field(..., pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$")
    connector_version: str = Field(..., pattern=r"^\d+\.\d+\.\d+([-+].+)?$")
    tenant: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$")

    values: dict[str, Any] = Field(default_factory=dict)
    secret_refs: dict[str, SecretRef] = Field(default_factory=dict)

    @field_validator("values")
    @classmethod
    def _values_have_no_secrets(cls, value: dict[str, Any]) -> dict[str, Any]:
        # Trivial guard: literal 'vault://' strings should be in secret_refs, not values.
        for k, v in value.items():
            if isinstance(v, str) and v.startswith("vault://"):
                raise ValueError(
                    f"Field {k!r} looks like a secret; put it in `secret_refs`, not `values`."
                )
        return value
