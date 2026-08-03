"""Compatibility engine.

The checker operates on JSON-Schema-like documents:

    {
      "type": "object",
      "required": ["id", "amount"],
      "properties": {
        "id":     {"type": "string"},
        "amount": {"type": "number"}
      }
    }

Three modes:

- ``backward`` — new schema can read data written under the previous one.
  Violations: dropping a field that used to exist; narrowing a field type;
  adding a required field with no default.
- ``forward`` — data written under the new schema can be read by the previous.
  Violations: removing a field; changing a field's type.
- ``full`` — both.

This deliberately implements a small, well-understood subset of the
Confluent semantics — enough for JSON records emitted by connectors,
and easy to unit-test. The Avro adapter in Phase 6 will project to
the same shape before calling ``check_compatibility``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class CompatibilityMode(StrEnum):
    """Supported compat modes. ``NONE`` disables the check."""

    NONE = "none"
    BACKWARD = "backward"
    FORWARD = "forward"
    FULL = "full"


@dataclass(frozen=True, slots=True)
class CompatibilityViolation:
    """One reason a candidate schema failed the compat check."""

    kind: str  # e.g. "field_removed", "required_field_added"
    field: str  # dotted JSON-pointer-ish path, e.g. "amount"
    detail: str


@dataclass(slots=True)
class CompatibilityResult:
    """Result of a compat check. ``ok`` mirrors ``not violations``."""

    ok: bool
    mode: CompatibilityMode
    violations: list[CompatibilityViolation] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


def _props(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    props = schema.get("properties", {})
    if not isinstance(props, dict):
        return {}
    # Guard against non-dict entries — a malformed schema shouldn't crash us.
    return {k: v for k, v in props.items() if isinstance(v, dict)}


def _required(schema: dict[str, Any]) -> set[str]:
    req = schema.get("required", [])
    if not isinstance(req, list):
        return set()
    return {r for r in req if isinstance(r, str)}


def _type(prop: dict[str, Any]) -> str | None:
    t = prop.get("type")
    return t if isinstance(t, str) else None


# JSON-Schema numeric widening — narrowing from number to integer is a
# breaking change for readers of number-typed data.
_NUMERIC_WIDENINGS: dict[str, frozenset[str]] = {
    "number": frozenset({"integer"}),
    # boolean/string/array/object are exact-match only.
}


def _is_type_narrowing(old: str | None, new: str | None) -> bool:
    """True iff going from ``old`` to ``new`` narrows the accepted set.

    Unknown types (``None``) are treated as "don't narrow" so we don't
    fabricate violations from missing metadata.
    """
    if old is None or new is None or old == new:
        return False
    widened = _NUMERIC_WIDENINGS.get(old, frozenset())
    return new in widened


def _has_default(prop: dict[str, Any]) -> bool:
    return "default" in prop


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def _check_backward(
    old: dict[str, Any], new: dict[str, Any]
) -> list[CompatibilityViolation]:
    """Data written under ``old`` must still be readable under ``new``."""
    out: list[CompatibilityViolation] = []
    old_props = _props(old)
    new_props = _props(new)
    old_required = _required(old)
    new_required = _required(new)

    for name, old_prop in old_props.items():
        new_prop = new_props.get(name)
        if new_prop is None:
            # A reader on the new schema won't know what to do with this
            # field. That's a breaking change for backward compat.
            out.append(
                CompatibilityViolation(
                    kind="field_removed",
                    field=name,
                    detail=(
                        f"field {name!r} present in the previous version "
                        "was removed; readers of the new schema cannot "
                        "interpret existing data."
                    ),
                )
            )
            continue
        if _is_type_narrowing(_type(old_prop), _type(new_prop)):
            out.append(
                CompatibilityViolation(
                    kind="type_narrowed",
                    field=name,
                    detail=(
                        f"field {name!r} type narrowed from "
                        f"{_type(old_prop)!r} to {_type(new_prop)!r}."
                    ),
                )
            )

    for name in new_required - old_required:
        new_prop = new_props.get(name, {})
        if name not in old_props and not _has_default(new_prop):
            # Old data won't carry this field and there's no default to
            # fill in — a reader would blow up.
            out.append(
                CompatibilityViolation(
                    kind="required_field_added",
                    field=name,
                    detail=(
                        f"field {name!r} is newly required and has no "
                        "default; existing records lack it."
                    ),
                )
            )
    return out


def _check_forward(
    old: dict[str, Any], new: dict[str, Any]
) -> list[CompatibilityViolation]:
    """Data written under ``new`` must still be readable under ``old``."""
    out: list[CompatibilityViolation] = []
    old_props = _props(old)
    new_props = _props(new)

    for name, new_prop in new_props.items():
        old_prop = old_props.get(name)
        if old_prop is None:
            # An old reader won't know about this new field. For strict
            # forward compat we treat that as breaking, matching Confluent's
            # semantics for the ``FORWARD`` mode.
            out.append(
                CompatibilityViolation(
                    kind="field_added",
                    field=name,
                    detail=(
                        f"field {name!r} did not exist in the previous "
                        "version; forward-compat readers cannot interpret it."
                    ),
                )
            )
            continue
        # Type changes in either direction break forward compat because
        # the old reader was written against the old type.
        if _type(old_prop) != _type(new_prop) and _type(new_prop) is not None:
            out.append(
                CompatibilityViolation(
                    kind="type_changed",
                    field=name,
                    detail=(
                        f"field {name!r} type changed from "
                        f"{_type(old_prop)!r} to {_type(new_prop)!r}."
                    ),
                )
            )
    return out


def check_compatibility(
    *,
    previous: dict[str, Any],
    candidate: dict[str, Any],
    mode: CompatibilityMode,
) -> CompatibilityResult:
    """Return whether ``candidate`` is compatible with ``previous``.

    ``previous`` is the currently-registered latest version; ``candidate``
    is the one the caller wants to register next. ``mode`` is the effective
    policy — normally the subject's config, falling back to the global
    default.
    """
    if mode is CompatibilityMode.NONE:
        return CompatibilityResult(ok=True, mode=mode)

    violations: list[CompatibilityViolation] = []
    if mode in (CompatibilityMode.BACKWARD, CompatibilityMode.FULL):
        violations.extend(_check_backward(previous, candidate))
    if mode in (CompatibilityMode.FORWARD, CompatibilityMode.FULL):
        violations.extend(_check_forward(previous, candidate))

    return CompatibilityResult(
        ok=not violations,
        mode=mode,
        violations=violations,
    )


__all__ = [
    "CompatibilityMode",
    "CompatibilityResult",
    "CompatibilityViolation",
    "check_compatibility",
]
