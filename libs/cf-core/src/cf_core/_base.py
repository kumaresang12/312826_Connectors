"""Common base types and Pydantic configuration shared across models."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class CFModel(BaseModel):
    """Base model with strict, forward-compatible defaults.

    - `extra="forbid"` catches typos and stray fields at parse time; any
      genuinely optional evolution must add a real field.
    - `frozen=True` makes instances hashable and safe to pass across
      async boundaries.
    - `populate_by_name=True` lets callers use either field name or
      alias, which matters for wire formats that use snake_case.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
        str_strip_whitespace=True,
    )
