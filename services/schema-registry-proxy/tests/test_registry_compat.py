"""Unit tests for the compat checker.

These don't touch FastAPI — they pin the policy so the HTTP surface
can safely delegate to ``check_compatibility``.
"""

from __future__ import annotations

from schema_registry_proxy.compat import (
    CompatibilityMode,
    check_compatibility,
)


ORDER_V1 = {
    "type": "object",
    "required": ["id", "amount"],
    "properties": {
        "id": {"type": "string"},
        "amount": {"type": "number"},
    },
}


class TestBackwardCompat:
    def test_identical_is_compatible(self) -> None:
        result = check_compatibility(
            previous=ORDER_V1,
            candidate=ORDER_V1,
            mode=CompatibilityMode.BACKWARD,
        )
        assert result.ok
        assert result.violations == []

    def test_added_optional_field_is_compatible(self) -> None:
        v2 = {
            **ORDER_V1,
            "properties": {
                **ORDER_V1["properties"],
                "note": {"type": "string"},
            },
        }
        result = check_compatibility(
            previous=ORDER_V1,
            candidate=v2,
            mode=CompatibilityMode.BACKWARD,
        )
        assert result.ok, result.violations

    def test_added_required_without_default_is_breaking(self) -> None:
        v2 = {
            "type": "object",
            "required": ["id", "amount", "currency"],
            "properties": {
                **ORDER_V1["properties"],
                "currency": {"type": "string"},
            },
        }
        result = check_compatibility(
            previous=ORDER_V1,
            candidate=v2,
            mode=CompatibilityMode.BACKWARD,
        )
        assert not result.ok
        kinds = {v.kind for v in result.violations}
        assert "required_field_added" in kinds

    def test_added_required_with_default_is_compatible(self) -> None:
        v2 = {
            "type": "object",
            "required": ["id", "amount", "currency"],
            "properties": {
                **ORDER_V1["properties"],
                "currency": {"type": "string", "default": "USD"},
            },
        }
        result = check_compatibility(
            previous=ORDER_V1,
            candidate=v2,
            mode=CompatibilityMode.BACKWARD,
        )
        assert result.ok, result.violations

    def test_removed_field_is_breaking(self) -> None:
        v2 = {
            "type": "object",
            "required": ["id"],
            "properties": {"id": {"type": "string"}},
        }
        result = check_compatibility(
            previous=ORDER_V1,
            candidate=v2,
            mode=CompatibilityMode.BACKWARD,
        )
        assert not result.ok
        kinds = {v.kind for v in result.violations}
        assert "field_removed" in kinds

    def test_narrowed_type_is_breaking(self) -> None:
        v2 = {
            "type": "object",
            "required": ["id", "amount"],
            "properties": {
                "id": {"type": "string"},
                "amount": {"type": "integer"},  # was number
            },
        }
        result = check_compatibility(
            previous=ORDER_V1,
            candidate=v2,
            mode=CompatibilityMode.BACKWARD,
        )
        assert not result.ok
        kinds = {v.kind for v in result.violations}
        assert "type_narrowed" in kinds


class TestForwardCompat:
    def test_added_field_is_breaking_forward(self) -> None:
        v2 = {
            **ORDER_V1,
            "properties": {
                **ORDER_V1["properties"],
                "note": {"type": "string"},
            },
        }
        result = check_compatibility(
            previous=ORDER_V1,
            candidate=v2,
            mode=CompatibilityMode.FORWARD,
        )
        assert not result.ok
        kinds = {v.kind for v in result.violations}
        assert "field_added" in kinds

    def test_type_change_is_breaking_forward(self) -> None:
        v2 = {
            "type": "object",
            "required": ["id", "amount"],
            "properties": {
                "id": {"type": "string"},
                "amount": {"type": "string"},  # was number
            },
        }
        result = check_compatibility(
            previous=ORDER_V1,
            candidate=v2,
            mode=CompatibilityMode.FORWARD,
        )
        assert not result.ok


class TestFullCompat:
    def test_added_field_breaks_full(self) -> None:
        v2 = {
            **ORDER_V1,
            "properties": {
                **ORDER_V1["properties"],
                "note": {"type": "string"},
            },
        }
        result = check_compatibility(
            previous=ORDER_V1,
            candidate=v2,
            mode=CompatibilityMode.FULL,
        )
        # Forward side says "no new fields allowed".
        assert not result.ok


class TestNoneCompat:
    def test_none_mode_accepts_anything(self) -> None:
        result = check_compatibility(
            previous=ORDER_V1,
            candidate={"type": "object"},
            mode=CompatibilityMode.NONE,
        )
        assert result.ok
