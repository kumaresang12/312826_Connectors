"""Request / response schemas for `/v1/authz/check` and `/v1/policy/evaluate`.

Kept separate from the FGAClient / PolicyEngine wire types so the HTTP
surface can evolve without dragging the internal libraries along.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# /v1/authz/check
# ---------------------------------------------------------------------------


class AuthzTuple(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    user: str = Field(min_length=1)
    relation: str = Field(min_length=1)
    object: str = Field(min_length=1)


class AuthzCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tuple: AuthzTuple
    contextual_tuples: list[AuthzTuple] = Field(default_factory=list)


class AuthzCheckResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed: bool
    reason: str = ""


# ---------------------------------------------------------------------------
# /v1/policy/evaluate
# ---------------------------------------------------------------------------


class PolicyEvaluateRequest(BaseModel):
    """Rule-based policy evaluation over a `cf-policy` bundle.

    `bundle` is the short name (e.g. `sod`). Tenant-scoped bundles are
    resolved first, with `_global/<bundle>` as fallback.
    `package` must match the bundle's Rego package (`cf.sod`, etc.).
    """

    model_config = ConfigDict(extra="forbid")

    tenant_id: str | None = None
    bundle: str = Field(min_length=1)
    package: str = Field(min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)


class PolicyEvaluateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    allow: bool
    reasons: tuple[str, ...] = ()


__all__ = [
    "AuthzCheckRequest",
    "AuthzCheckResponse",
    "AuthzTuple",
    "PolicyEvaluateRequest",
    "PolicyEvaluateResponse",
]
