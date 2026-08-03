"""Subject-model shapes exposed on the wire."""

from __future__ import annotations

from typing import Any

from cf_core._base import CFModel
from pydantic import Field

from schema_registry_proxy.compat import CompatibilityMode


class SubjectVersion(CFModel):
    """One immutable version of a subject's schema.

    ``schema`` is a JSON-Schema-like document (subset used by cf-schemas):
    ``{"type": "object", "required": [...], "properties": {name: {"type": ...}}}``.
    Keeping it as a dict rather than a nested model lets us round-trip
    exactly what the caller sent — including vendor extensions — while
    still typechecking the fields the compat engine cares about.
    """

    subject: str = Field(..., pattern=r"^[a-zA-Z0-9._\-/]{1,200}$")
    version: int = Field(..., ge=1)
    schema_type: str = Field(default="json", pattern=r"^(json|avro|protobuf)$")
    # NOTE: attribute is ``definition`` (not ``schema``) because pydantic v2
    # reserves ``BaseModel.schema`` on the class. On the wire we still expose
    # it as ``schema`` via the alias to match the Confluent registry shape.
    definition: dict[str, Any] = Field(..., alias="schema", serialization_alias="schema")


class SubjectConfig(CFModel):
    """Per-subject compatibility override."""

    subject: str = Field(..., pattern=r"^[a-zA-Z0-9._\-/]{1,200}$")
    compatibility: CompatibilityMode


__all__ = ["SubjectConfig", "SubjectVersion"]
