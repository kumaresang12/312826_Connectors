"""ConnectorPackage — the static manifest returned by spec()."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, field_validator

from cf_core._base import CFModel
from cf_core.capability import Capability, Wave
from cf_core.config import ConfigSchema
from cf_core.ingestion import IngestionSpec
from cf_core.residency import ResidencyPolicy


class PackageLifecycle(StrEnum):
    """Catalog lifecycle state, owned by the control plane."""

    DRAFT = "draft"
    VERIFIED = "verified"
    PUBLISHED = "published"
    DEPRECATED = "deprecated"
    RETIRED = "retired"


class ConnectorPackage(CFModel):
    """Static manifest for one connector version.

    Serialised as `connector.yaml` inside the wheel (ADR-0005) and
    returned live by `ConnectorPlugin.spec()`. The two must be
    equivalent — conformance tests assert it.
    """

    name: str = Field(
        ...,
        pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$",
        description="Globally unique connector name.",
    )
    version: str = Field(
        ...,
        pattern=r"^\d+\.\d+\.\d+([-+].+)?$",
        description="SemVer 2.0.0 version string.",
    )
    display_name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(..., min_length=1, max_length=4000)
    vendor: str = Field(..., min_length=1, max_length=120)

    # Non-secret fields (secret fields declared as type='secret' in
    # ConfigSchema.fields); tenant-provided values are validated against
    # this by ConnectorPlugin.validate().
    config_schema: ConfigSchema = Field(default_factory=ConfigSchema)

    capabilities: tuple[Capability, ...] = Field(..., min_length=1)

    # Minimum SDK version this connector is built against; the runtime
    # refuses to load a wheel that requires a newer SDK than it ships.
    min_sdk_version: str = Field(..., pattern=r"^\d+\.\d+\.\d+([-+].+)?$")

    # Set by the control plane, not by the connector author.
    lifecycle: PackageLifecycle = PackageLifecycle.DRAFT

    # ------------------------------------------------------------------
    # Register-metadata fields (reconciliation with
    # docs/connectors-requirement/connector_build_requirements.md).
    # ------------------------------------------------------------------

    domain: str | None = Field(
        default=None,
        pattern=r"^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$",
        description=(
            "Register domain grouping this connector: e.g. 'itsm', "
            "'erp', 'identity', 'edm', 'crm'. Free-form snake/kebab-case."
        ),
    )
    residency: ResidencyPolicy | None = Field(
        default=None,
        description=(
            "Residency policy for this connector's data. None means "
            "'no classified data / any pool'; the DLP subsystem still "
            "applies its default rules."
        ),
    )
    wave_target: Wave | None = Field(
        default=None,
        description=(
            "Package-level rollout wave. Individual capabilities may "
            "override with their own wave_target; when unset the "
            "package-level value applies."
        ),
    )

    # ------------------------------------------------------------------
    # Phase 13: Enterprise Memory ingestion.
    # ------------------------------------------------------------------

    ingestion: tuple[IngestionSpec, ...] = Field(
        default_factory=tuple,
        description=(
            "Enterprise Memory ingestion corpora exposed by this "
            "connector. Empty means 'this connector does not feed "
            "Enterprise Memory'; the ingestion service will not "
            "schedule a workflow for it."
        ),
    )

    @field_validator("ingestion")
    @classmethod
    def _unique_corpus_names(
        cls, value: tuple[IngestionSpec, ...]
    ) -> tuple[IngestionSpec, ...]:
        corpora = [spec.corpus for spec in value]
        if len(corpora) != len(set(corpora)):
            raise ValueError(
                "ConnectorPackage.ingestion corpora must have unique names"
            )
        return value

    @field_validator("capabilities")
    @classmethod
    def _unique_capability_names(cls, value: tuple[Capability, ...]) -> tuple[Capability, ...]:
        names = [c.name for c in value]
        if len(names) != len(set(names)):
            raise ValueError("ConnectorPackage.capabilities must have unique names")
        return value
