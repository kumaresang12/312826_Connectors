"""Wire types + FGAClient Protocol.

Modelled after the OpenFGA v1 shapes but pared to the fields the
connector framework actually reads. The value objects are frozen
pydantic models so callers can hash and log them safely.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field


class Tuple(BaseModel):
    """A relationship tuple `user → relation → object`.

    OpenFGA writes these as `user:alice`, `viewer`, `document:readme`.
    We keep the same string shape so the in-memory backend and the HTTP
    backend read the same payload.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    user: str = Field(min_length=1, description="e.g. `caller:alice@acme` or `tenant:acme#member`")
    relation: str = Field(min_length=1, description="e.g. `member`, `can_invoke`")
    object: str = Field(min_length=1, description="e.g. `tool:salesforce_orders__create_order`")


class CheckRequest(BaseModel):
    """A single authorization check.

    `contextual_tuples` are per-request tuples that are NOT persisted
    (useful for JIT relationships surfaced by an approval token). They
    are evaluated in exactly the same way as stored tuples.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    tuple: Tuple
    contextual_tuples: tuple[Tuple, ...] = Field(default=())


class CheckResponse(BaseModel):
    """Result of a `check`.

    `allowed` is deny-by-default; `reason` is a short, human-readable
    explanation the runtime edge folds into its audit record.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed: bool = False
    reason: str = ""


@runtime_checkable
class FGAClient(Protocol):
    """Protocol every FGA backend implements.

    Kept intentionally minimal — the runtime edge only calls `check`;
    `write` / `read` / `list_objects` are here so the `cf policy sync`
    CLI and admin routes can round-trip.
    """

    async def check(self, request: CheckRequest) -> CheckResponse:
        """Return `allowed=True` iff the tuple is derivable from stored + contextual tuples."""
        ...

    async def write(self, tuples: tuple[Tuple, ...]) -> None:
        """Persist the given tuples. Idempotent: writing an existing tuple is a no-op."""
        ...

    async def delete(self, tuples: tuple[Tuple, ...]) -> None:
        """Remove the given tuples. Deleting a missing tuple is a no-op."""
        ...

    async def read(
        self,
        *,
        user: str | None = None,
        relation: str | None = None,
        object: str | None = None,
    ) -> tuple[Tuple, ...]:
        """Return stored tuples matching the filter (unset field = wildcard)."""
        ...

    async def list_objects(self, *, user: str, relation: str, type: str) -> tuple[str, ...]:
        """Return objects of `type` for which `user` has `relation`, derivable from the model."""
        ...


__all__ = ["CheckRequest", "CheckResponse", "FGAClient", "Tuple"]
