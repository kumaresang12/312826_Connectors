"""The value object returned by an ``execute`` call."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ExecResult:
    """Outcome of running one capability against one connection.

    Iterable and sized over its ``records`` so ``for rec in result`` and
    ``len(result)`` work directly.
    """

    status: str
    records: list[dict[str, Any]] = field(default_factory=list)
    #: The control-plane run id (remote mode). ``None`` for in-process runs.
    run_id: str | None = None
    error_type: str | None = None
    error_message: str | None = None

    @property
    def ok(self) -> bool:
        """True when the run reached the ``succeeded`` terminal state."""
        return self.status == "succeeded"

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return iter(self.records)

    def __len__(self) -> int:
        return len(self.records)


__all__ = ["ExecResult"]
