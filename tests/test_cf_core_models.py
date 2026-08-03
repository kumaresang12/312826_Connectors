"""Round-trip and validation tests for cf-core Pydantic models."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from cf_core import (
    Capability,
    CapabilityMode,
    CapabilityTrait,
    Checkpoint,
    ConfigField,
    ConfigSchema,
    ConnectionConfig,
    ConnectorPackage,
    DeliverySemantic,
    ExecutionPlan,
    HealthReport,
    HealthStatus,
    PackageLifecycle,
    PlanPartition,
    RuntimeState,
    SecretRef,
    UpgradeAction,
    UpgradePlan,
)
from pydantic import ValidationError


def _sample_capability() -> Capability:
    return Capability(
        name="list_orders",
        display_name="List Orders",
        description="List orders modified since a cursor.",
        mode=CapabilityMode.BATCH,
        delivery_semantic=DeliverySemantic.AT_LEAST_ONCE,
        traits=frozenset({CapabilityTrait.PAGINATION, CapabilityTrait.BATCHING}),
    )


def _sample_package() -> ConnectorPackage:
    return ConnectorPackage(
        name="acme-crm",
        version="1.2.3",
        display_name="Acme CRM",
        description="Reads orders and accounts from Acme CRM.",
        vendor="Acme",
        min_sdk_version="0.1.0",
        config_schema=ConfigSchema(
            fields=(
                ConfigField(name="base_url", type="string", required=True),
                ConfigField(name="api_token", type="secret", required=True),
            )
        ),
        capabilities=(_sample_capability(),),
    )


# -------------------- ConnectorPackage --------------------


def test_package_round_trips_through_json() -> None:
    pkg = _sample_package()
    dumped = pkg.model_dump_json()
    restored = ConnectorPackage.model_validate_json(dumped)
    assert restored == pkg


def test_package_rejects_duplicate_capability_names() -> None:
    cap = _sample_capability()
    with pytest.raises(ValidationError):
        ConnectorPackage(
            name="acme-crm",
            version="1.0.0",
            display_name="Acme",
            description="dup caps",
            vendor="Acme",
            min_sdk_version="0.1.0",
            capabilities=(cap, cap),
        )


def test_package_rejects_bad_semver() -> None:
    with pytest.raises(ValidationError):
        ConnectorPackage(
            name="acme-crm",
            version="not-a-version",
            display_name="Acme",
            description="bad version",
            vendor="Acme",
            min_sdk_version="0.1.0",
            capabilities=(_sample_capability(),),
        )


def test_package_lifecycle_defaults_to_draft() -> None:
    assert _sample_package().lifecycle is PackageLifecycle.DRAFT


# -------------------- Capability --------------------


def test_capability_default_delivery_is_at_least_once() -> None:
    cap = Capability(
        name="ping",
        display_name="Ping",
        description="Ping the target.",
        mode=CapabilityMode.REQUEST_RESPONSE,
    )
    assert cap.delivery_semantic is DeliverySemantic.AT_LEAST_ONCE


def test_capability_name_pattern_is_enforced() -> None:
    with pytest.raises(ValidationError):
        Capability(
            name="BadName",  # uppercase disallowed
            display_name="Bad",
            description="bad",
            mode=CapabilityMode.REQUEST_RESPONSE,
        )


# -------------------- ConfigSchema --------------------


def test_config_schema_rejects_duplicate_field_names() -> None:
    with pytest.raises(ValidationError):
        ConfigSchema(
            fields=(
                ConfigField(name="x", type="string"),
                ConfigField(name="x", type="integer"),
            )
        )


# -------------------- ConnectionConfig --------------------


def test_connection_config_rejects_secret_in_values() -> None:
    with pytest.raises(ValidationError):
        ConnectionConfig(
            connector="acme-crm",
            connector_version="1.2.3",
            tenant="acme",
            values={"api_token": "vault://kv/data/acme/token#value"},
        )


def test_connection_config_accepts_secret_ref() -> None:
    cfg = ConnectionConfig(
        connector="acme-crm",
        connector_version="1.2.3",
        tenant="acme",
        values={"base_url": "https://api.acme.example"},
        secret_refs={
            "api_token": SecretRef(uri="vault://kv/data/tenants/acme/token#value"),
        },
    )
    assert cfg.secret_refs["api_token"].uri.startswith("vault://")


def test_secret_ref_rejects_non_vault_uri() -> None:
    with pytest.raises(ValidationError):
        SecretRef(uri="https://example.com/secret")


def test_secret_ref_accepts_vault_field_selector() -> None:
    # The '#field' fragment picks a specific field inside the Vault secret;
    # it is part of the documented convention (see docs/architecture/security-model.md).
    ref = SecretRef(uri="vault://kv/data/tenants/acme/connectors/salesforce/prod#token")
    assert ref.uri.endswith("#token")


def test_secret_ref_rejects_malformed_fragment() -> None:
    with pytest.raises(ValidationError):
        SecretRef(uri="vault://kv/data/tenants/acme/token#has spaces")


# -------------------- ExecutionPlan / Checkpoint --------------------


def test_execution_plan_round_trips() -> None:
    plan = ExecutionPlan(
        plan_id="run-42",
        capability="list_orders",
        partitions=(
            PlanPartition(key="p0", bounds={"from": 0, "to": 1000}, estimated_records=1000),
            PlanPartition(key="p1", bounds={"from": 1000, "to": 2000}),
        ),
        batch_size=250,
        rate_limit_per_second=10.0,
    )
    assert ExecutionPlan.model_validate_json(plan.model_dump_json()) == plan


def test_checkpoint_requires_non_negative_sequence() -> None:
    with pytest.raises(ValidationError):
        Checkpoint(
            plan_id="run-42",
            partition_key="p0",
            token="cursor-abc",
            records_emitted=10,
            created_at=datetime.now(UTC),
            sequence=-1,
        )


# -------------------- Health / Runtime / Upgrade --------------------


def test_health_report_defaults() -> None:
    hr = HealthReport(status=HealthStatus.HEALTHY)
    assert hr.message == ""
    assert hr.probe_latency_ms is None


def test_runtime_state_enum_values_stable() -> None:
    # Guardrail: these string values are wire-visible; renaming is a break.
    assert RuntimeState.PENDING.value == "pending"
    assert RuntimeState.DLQ.value == "dlq"


def test_upgrade_plan_default_no_op() -> None:
    up = UpgradePlan(from_version="1.0.0", to_version="1.0.1", actions=(UpgradeAction.NO_OP,))
    assert up.actions == (UpgradeAction.NO_OP,)


# -------------------- Frozen / hashable --------------------


def test_models_are_frozen() -> None:
    cap = _sample_capability()
    with pytest.raises(ValidationError):
        cap.name = "changed"  # type: ignore[misc]
