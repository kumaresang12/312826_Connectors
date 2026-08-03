"""Unit tests for the SemVer + backward-compat checker.

These are pure-Python tests: no FastAPI, no repository, no I/O.
"""

from __future__ import annotations

import pytest
from cf_core import (
    Capability,
    CapabilityMode,
    CapabilityTrait,
    ConfigField,
    ConfigSchema,
    ConnectorPackage,
    DeliverySemantic,
)
from control_plane_api.compat import (
    IncompatibleVersionError,
    bump_kind,
    compare,
    enforce,
)


def _pkg(
    *,
    version: str,
    capabilities: tuple[Capability, ...] | None = None,
    fields: tuple[ConfigField, ...] | None = None,
) -> ConnectorPackage:
    caps = capabilities if capabilities is not None else (
        Capability(
            name="list_orders",
            display_name="List orders",
            description="Enumerate orders.",
            mode=CapabilityMode.BATCH,
            delivery_semantic=DeliverySemantic.AT_LEAST_ONCE,
        ),
    )
    cfg = fields if fields is not None else (
        ConfigField(name="base_url", type="string", required=True),
    )
    return ConnectorPackage(
        name="acme-crm",
        version=version,
        display_name="ACME",
        description="test",
        vendor="ACME",
        config_schema=ConfigSchema(fields=cfg),
        capabilities=caps,
        min_sdk_version="0.1.0",
    )


class TestBumpKind:
    def test_patch(self) -> None:
        assert bump_kind("1.2.3", "1.2.4") == "patch"

    def test_minor(self) -> None:
        assert bump_kind("1.2.3", "1.3.0") == "minor"

    def test_major(self) -> None:
        assert bump_kind("1.2.3", "2.0.0") == "major"

    def test_rejects_non_forward_bump(self) -> None:
        with pytest.raises(ValueError):
            bump_kind("1.2.3", "1.2.3")
        with pytest.raises(ValueError):
            bump_kind("1.2.3", "1.2.2")

    def test_rejects_malformed(self) -> None:
        with pytest.raises(ValueError):
            bump_kind("1.2", "1.2.3")


class TestCompare:
    def test_identical_is_patch(self, ) -> None:
        prev = _pkg(version="1.0.0")
        new = _pkg(version="1.0.1")
        report = compare(prev, new)
        assert report.breaking is False
        assert report.required_bump == "patch"

    def test_new_optional_field_is_minor(self) -> None:
        prev = _pkg(version="1.0.0")
        new = _pkg(
            version="1.1.0",
            fields=(
                ConfigField(name="base_url", type="string", required=True),
                ConfigField(name="timeout_s", type="integer", required=False),
            ),
        )
        report = compare(prev, new)
        assert report.breaking is False
        assert report.required_bump == "minor"

    def test_new_required_no_default_is_breaking(self) -> None:
        prev = _pkg(version="1.0.0")
        new = _pkg(
            version="2.0.0",
            fields=(
                ConfigField(name="base_url", type="string", required=True),
                ConfigField(name="region", type="string", required=True),
            ),
        )
        report = compare(prev, new)
        assert report.breaking is True
        assert any("region" in r for r in report.breaking_reasons)

    def test_removed_capability_is_breaking(self) -> None:
        prev = _pkg(version="1.0.0")
        new = _pkg(
            version="2.0.0",
            capabilities=(
                Capability(
                    name="list_customers",  # different name
                    display_name="List customers",
                    description="Enumerate customers.",
                    mode=CapabilityMode.BATCH,
                ),
            ),
        )
        report = compare(prev, new)
        assert report.breaking is True
        assert any("list_orders" in r and "removed" in r for r in report.breaking_reasons)

    def test_changed_mode_is_breaking(self) -> None:
        prev = _pkg(version="1.0.0")
        new = _pkg(
            version="2.0.0",
            capabilities=(
                Capability(
                    name="list_orders",
                    display_name="List orders",
                    description="Enumerate orders.",
                    mode=CapabilityMode.STREAM,  # changed
                ),
            ),
        )
        report = compare(prev, new)
        assert report.breaking is True

    def test_dropped_trait_is_breaking(self) -> None:
        prev = _pkg(
            version="1.0.0",
            capabilities=(
                Capability(
                    name="list_orders",
                    display_name="List orders",
                    description="Enumerate orders.",
                    mode=CapabilityMode.BATCH,
                    traits=frozenset({CapabilityTrait.PAGINATION}),
                ),
            ),
        )
        new = _pkg(
            version="2.0.0",
            capabilities=(
                Capability(
                    name="list_orders",
                    display_name="List orders",
                    description="Enumerate orders.",
                    mode=CapabilityMode.BATCH,
                    # pagination trait dropped
                ),
            ),
        )
        report = compare(prev, new)
        assert report.breaking is True


class TestEnforce:
    def test_ok_when_bump_matches_diff(self) -> None:
        prev = _pkg(version="1.0.0")
        new = _pkg(version="1.0.1")  # patch, compatible
        report = enforce(prev, new)
        assert report.required_bump == "patch"

    def test_rejects_breaking_change_with_minor_bump(self) -> None:
        prev = _pkg(version="1.0.0")
        new = _pkg(
            version="1.1.0",  # minor bump but breaking
            fields=(),  # dropped the required base_url
        )
        with pytest.raises(IncompatibleVersionError):
            enforce(prev, new)

    def test_rejects_additive_change_with_patch_bump(self) -> None:
        prev = _pkg(version="1.0.0")
        new = _pkg(
            version="1.0.1",  # patch bump but additive (new capability)
            capabilities=(
                Capability(
                    name="list_orders",
                    display_name="List orders",
                    description="Enumerate orders.",
                    mode=CapabilityMode.BATCH,
                ),
                Capability(
                    name="stream_orders",
                    display_name="Stream orders",
                    description="Live stream of orders.",
                    mode=CapabilityMode.STREAM,
                ),
            ),
        )
        with pytest.raises(IncompatibleVersionError):
            enforce(prev, new)
