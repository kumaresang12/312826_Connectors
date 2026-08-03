"""Public data models for the policy engine.

`Decision` mirrors `control_plane_api.opa.Decision` in shape (allow,
reasons, raw) so the HTTP layer can treat the two evaluators
interchangeably.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Decision(BaseModel):
    """Result of a single policy evaluation.

    `allow=False` is the default when no rule fires. `reasons` is
    populated from `deny[msg]` rules that fired; it may be empty even
    on a deny (e.g. "no allow rule matched").
    """

    model_config = ConfigDict(frozen=True)

    allow: bool
    reasons: tuple[str, ...] = ()
    raw: dict[str, Any] | None = None


class PolicyBundle(BaseModel):
    """A named, compiled Rego bundle.

    The bundle's `package` line (parsed from `source`) determines which
    evaluation requests it can answer: `PolicyEngine.evaluate` only
    consults a bundle whose declared package equals the request's
    package.
    """

    model_config = ConfigDict(frozen=True)

    id: str = Field(..., pattern=r"^[_a-z0-9][a-z0-9._\-/]{0,127}$")
    tenant_id: str | None = None  # None => global bundle
    description: str = ""
    package: str = Field(..., pattern=r"^[a-z][a-z0-9_.]*$")
    source: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))