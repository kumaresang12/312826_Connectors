"""``Source`` protocol -- the connector-side contract for ingestion.

A connector that wants Enterprise Memory to ingest one of its corpora
exposes a factory that returns a :class:`Source`. The workflow paginates
through the source, forwards each :class:`IngestedRecord` down the
pipeline, and checkpoints the cursor at page boundaries.

The protocol is intentionally minimal so real connectors -- ServiceNow,
SharePoint, Confluence -- can implement it against their existing
``discover()`` / ``execute()`` capabilities without a new plane.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from ingestion.record import IngestedRecord


class Page(BaseModel):
    """One page of records from a :class:`Source`.

    ``next_cursor`` is what the workflow persists as the delta
    checkpoint after successfully processing every record. ``None``
    means "no more pages"; the workflow flips from backfill to delta
    once it sees a ``None`` cursor.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    records: tuple[IngestedRecord, ...] = Field(default_factory=tuple)
    next_cursor: str | None = None


@runtime_checkable
class Source(Protocol):
    """A pageable corpus feed the ingestion workflow drives."""

    # Declared as a plain ``def`` returning an ``AsyncIterator`` (not
    # ``async def``): implementations are async *generators*, whose type is
    # ``AsyncIterator[Page]`` directly. Typing the protocol method ``async
    # def`` would make it a coroutine-returning signature that no async
    # generator satisfies (and would break ``async for`` type-checking on the
    # driver + the ConnectorSourceProvider).
    def pages(self, *, since: str | None) -> AsyncIterator[Page]:
        """Yield successive :class:`Page` batches starting at *since*.

        * ``since=None`` triggers a full backfill.
        * ``since={cursor}`` yields only records with a cursor value
          strictly greater than *since*.

        The iterator terminates when the source has no more records
        matching the ``since`` filter -- the workflow then persists
        the last page's ``next_cursor`` and exits the backfill stage.
        """


__all__ = ["Page", "Source"]
