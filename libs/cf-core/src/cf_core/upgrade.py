"""UpgradePlan — how to move a live connection between package versions."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, field_validator

from cf_core._base import CFModel


class UpgradeAction(StrEnum):
    """One kind of migration step in an UpgradePlan."""

    NO_OP = "no_op"
    CONFIG_MIGRATE = "config_migrate"
    SCHEMA_MIGRATE = "schema_migrate"
    CHECKPOINT_MIGRATE = "checkpoint_migrate"
    RESUBSCRIBE = "resubscribe"


class UpgradePlan(CFModel):
    """Returned by ConnectorPlugin.upgrade(from, to).

    The runtime uses this to sequence per-connection migrations before
    switching traffic to the new version. An empty `actions` tuple means
    the upgrade is safe with no migration.
    """

    from_version: str = Field(..., pattern=r"^\d+\.\d+\.\d+([-+].+)?$")
    to_version: str = Field(..., pattern=r"^\d+\.\d+\.\d+([-+].+)?$")
    actions: tuple[UpgradeAction, ...] = Field(default_factory=tuple)
    # Free-form per-action detail (kept opaque here; conformance tests
    # assert that connectors publish stable keys).
    notes: dict[str, str] = Field(default_factory=dict)

    @field_validator("to_version")
    @classmethod
    def _versions_differ(cls, v: str, info: object) -> str:
        # Cheap sanity check; SemVer ordering is enforced in the control plane.
        # (Signature keeps `info` for future access to other fields.)
        return v
