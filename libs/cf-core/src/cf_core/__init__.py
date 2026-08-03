"""Shared Pydantic v2 contract models for the connector framework.

Every plane (control, runtime, schema, northbound) imports its cross-plane
types from here. Nothing in this package touches I/O, secrets, or
plane-specific infrastructure — it is pure data.
"""

from cf_core.capability import (
    BlastRadius,
    Capability,
    CapabilityMode,
    CapabilityTrait,
    Classification,
    DeliverySemantic,
    Gate,
    Wave,
)
from cf_core.checkpoint import Checkpoint
from cf_core.config import (
    AUTH_PROFILES,
    AuthProfile,
    ConfigField,
    ConfigSchema,
    ConnectionConfig,
    SecretRef,
)
from cf_core.events import EVENT_ENVELOPE_TYPE_V1, EventEnvelope
from cf_core.health import HealthReport, HealthStatus
from cf_core.ingestion import CitationSpec, IngestionSpec
from cf_core.package import ConnectorPackage, PackageLifecycle
from cf_core.plan import ExecutionPlan, PlanPartition
from cf_core.residency import DataClass, ResidencyPolicy
from cf_core.runtime_state import RuntimeState
from cf_core.upgrade import UpgradeAction, UpgradePlan

__all__ = [
    "AUTH_PROFILES",
    "EVENT_ENVELOPE_TYPE_V1",
    "AuthProfile",
    "BlastRadius",
    "Capability",
    "CapabilityMode",
    "CapabilityTrait",
    "Checkpoint",
    "CitationSpec",
    "Classification",
    "ConfigField",
    "ConfigSchema",
    "ConnectionConfig",
    "ConnectorPackage",
    "DataClass",
    "DeliverySemantic",
    "EventEnvelope",
    "ExecutionPlan",
    "Gate",
    "HealthReport",
    "HealthStatus",
    "IngestionSpec",
    "PackageLifecycle",
    "PlanPartition",
    "ResidencyPolicy",
    "RuntimeState",
    "SecretRef",
    "UpgradeAction",
    "UpgradePlan",
    "Wave",
]

__version__ = "0.1.0"
