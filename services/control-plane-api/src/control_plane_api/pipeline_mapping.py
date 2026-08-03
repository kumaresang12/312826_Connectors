"""Mapping a source record onto a target capability's input (P4).

``docs/connectors/pipelines.md`` §9.4 left open how a record becomes the
input of a ``connection.write`` sink's capability. The answer this module
implements is the one the doc's own example implies::

    "map": { "channel": "#incidents", "text": "{{short_description}}" }

A ``{{path}}`` placeholder reads a field **of one record**, which settles a
second question at the same time: mapping is inherently *per record*, so one
write happens per record rather than one write for the batch.

Two properties matter more than expressiveness here, because the output is
fed to a side-effecting call:

**Types survive.** A template that is *exactly* one placeholder yields the
field's raw value, so ``{"count": "{{size}}"}`` sends the integer ``17320``
rather than the string ``"17320"``. Mixed text (``"size: {{size}}b"``)
interpolates, because that can only be a string. Without this, every mapped
input would arrive at the vendor API stringified and numeric/boolean fields
would be rejected or silently coerced.

**A missing field is an error, not an empty string.** Rendering
``{{short_description}}`` to ``""`` would post an empty Slack message or
open a blank incident — a corrupt write is worse than no write, and unlike a
read it cannot be retried away. So :class:`MappingError` is raised and the
delivery fails loudly.

Deliberately *not* a general expression language. JMESPath or JSONata would
add a dependency and an evaluation surface to a component whose whole job is
to build side-effecting payloads; field references and literals cover the
cases in §6's examples, and anything richer belongs in a governed step (P5)
where it can be reviewed.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = [
    "MappingError",
    "field_paths",
    "render_mapping",
    "render_value",
]


class MappingError(ValueError):
    """A template referenced a field the record does not have."""


#: ``{{ path.to.field }}`` — whitespace tolerated, path is dotted.
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_.\-]+)\s*\}\}")

#: A template that is *only* a placeholder, so the raw typed value is used.
_SOLE_PLACEHOLDER = re.compile(r"^\s*\{\{\s*([A-Za-z0-9_.\-]+)\s*\}\}\s*$")

#: Guard against a pathological mapping. Deep nesting in a *hand-written*
#: sink config is a mistake rather than a use case, and unbounded recursion
#: on operator-supplied JSON is a denial-of-service shape.
MAX_DEPTH = 8


def _lookup(record: dict[str, Any], path: str) -> Any:
    """Resolve a dotted *path* against *record*.

    Numeric segments index into lists, so ``items.0.id`` works on the nested
    shapes vendor payloads actually have. Raises :class:`MappingError` rather
    than returning a default — see the module docstring.
    """

    current: Any = record
    for segment in path.split("."):
        if isinstance(current, dict):
            if segment not in current:
                raise MappingError(f"record has no field {path!r}")
            current = current[segment]
        elif isinstance(current, list):
            try:
                index = int(segment)
            except ValueError:
                raise MappingError(
                    f"{path!r}: {segment!r} is not a list index"
                ) from None
            if not -len(current) <= index < len(current):
                raise MappingError(f"{path!r}: index {index} out of range")
            current = current[index]
        else:
            raise MappingError(
                f"{path!r}: cannot read {segment!r} from {type(current).__name__}"
            )
    return current


def render_value(template: Any, record: dict[str, Any], *, _depth: int = 0) -> Any:
    """Render one template value against *record*.

    Strings are interpolated; dicts and lists are rendered element-wise so a
    nested target input can be built; everything else (numbers, booleans,
    ``None``) passes through, which is what makes a literal config value like
    ``{"channel": "#incidents"}`` work without escaping.
    """

    if _depth > MAX_DEPTH:
        raise MappingError(f"mapping nested deeper than {MAX_DEPTH} levels")

    if isinstance(template, str):
        sole = _SOLE_PLACEHOLDER.match(template)
        if sole is not None:
            # Preserve the field's type: the placeholder *is* the value.
            return _lookup(record, sole.group(1))
        return _PLACEHOLDER.sub(
            lambda m: _stringify(_lookup(record, m.group(1))), template
        )
    if isinstance(template, dict):
        return {
            key: render_value(value, record, _depth=_depth + 1)
            for key, value in template.items()
        }
    if isinstance(template, list):
        return [render_value(item, record, _depth=_depth + 1) for item in template]
    return template


def _stringify(value: Any) -> str:
    """Interpolated form of a field value.

    ``None`` becomes empty rather than the literal ``"None"``, which would be
    a confusing thing to post into a Slack message or an incident note.
    """

    return "" if value is None else str(value)


def render_mapping(
    mapping: dict[str, Any], record: dict[str, Any]
) -> dict[str, Any]:
    """Build a capability ``input`` from a sink's ``map`` and one record.

    An empty mapping means "send the record as-is", which is the sensible
    default for a target capability whose input shape already matches the
    source records and saves restating every field.
    """

    if not mapping:
        return dict(record)
    return {
        key: render_value(value, record) for key, value in mapping.items()
    }


def field_paths(mapping: dict[str, Any]) -> set[str]:
    """Every record field a mapping references.

    Used at pipeline-create time to report a typo in a template while the
    operator is still looking at the form, rather than at 3am when a
    triggered write fails.
    """

    found: set[str] = set()

    def walk(node: Any, depth: int = 0) -> None:
        if depth > MAX_DEPTH:
            return
        if isinstance(node, str):
            found.update(_PLACEHOLDER.findall(node))
        elif isinstance(node, dict):
            for value in node.values():
                walk(value, depth + 1)
        elif isinstance(node, list):
            for item in node:
                walk(item, depth + 1)

    walk(mapping)
    return found
