"""Subject / version storage protocol + in-memory implementation.

The proxy is agnostic to the physical backend — the ``SubjectStore``
Protocol is the seam a real Confluent HTTP client (Phase 6) will slot
into. Phase 5.5 ships only the in-memory backend, which is enough to
run the proxy standalone in dev and to drive the tests.
"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol, runtime_checkable

from schema_registry_proxy.compat import CompatibilityMode
from schema_registry_proxy.models import SubjectConfig, SubjectVersion


class SubjectNotFound(KeyError):
    """Raised by ``SubjectStore.get_versions`` etc. for unknown subjects."""


class VersionNotFound(KeyError):
    """Raised by ``SubjectStore.get_version`` for unknown version ids."""


@runtime_checkable
class SubjectStore(Protocol):
    """Backend surface. All methods are async so an HTTP-backed impl
    can drop in without breaking the app.
    """

    async def list_subjects(self) -> list[str]: ...

    async def list_versions(self, subject: str) -> list[int]: ...

    async def get_version(
        self, subject: str, version: int | str
    ) -> SubjectVersion: ...

    async def get_latest(self, subject: str) -> SubjectVersion | None: ...

    async def append_version(
        self, subject: str, schema: dict[str, Any], schema_type: str = "json"
    ) -> SubjectVersion: ...

    async def get_config(self, subject: str) -> SubjectConfig | None: ...

    async def set_config(self, config: SubjectConfig) -> None: ...


class InMemorySubjectStore:
    """Non-persistent backend, safe for tests and single-process dev.

    A single ``asyncio.Lock`` guards writes so concurrent registrations
    against the same subject produce a monotonic version stream. Reads
    are lock-free and use snapshots to stay non-blocking.
    """

    __slots__ = ("_configs", "_lock", "_subjects")

    def __init__(self) -> None:
        self._subjects: dict[str, list[SubjectVersion]] = {}
        self._configs: dict[str, CompatibilityMode] = {}
        self._lock = asyncio.Lock()

    async def list_subjects(self) -> list[str]:
        return sorted(self._subjects)

    async def list_versions(self, subject: str) -> list[int]:
        versions = self._subjects.get(subject)
        if versions is None:
            raise SubjectNotFound(subject)
        return [v.version for v in versions]

    async def get_version(
        self, subject: str, version: int | str
    ) -> SubjectVersion:
        versions = self._subjects.get(subject)
        if versions is None:
            raise SubjectNotFound(subject)
        if version == "latest" or version == -1:
            return versions[-1]
        try:
            wanted = int(version)
        except (TypeError, ValueError) as exc:
            raise VersionNotFound(version) from exc
        for v in versions:
            if v.version == wanted:
                return v
        raise VersionNotFound(version)

    async def get_latest(self, subject: str) -> SubjectVersion | None:
        versions = self._subjects.get(subject)
        if not versions:
            return None
        return versions[-1]

    async def append_version(
        self, subject: str, schema: dict[str, Any], schema_type: str = "json"
    ) -> SubjectVersion:
        async with self._lock:
            versions = self._subjects.setdefault(subject, [])
            next_id = (versions[-1].version + 1) if versions else 1
            # ``definition`` is the internal attr name; pydantic accepts either
            # ``definition=...`` or ``schema=...`` because of the alias.
            record = SubjectVersion.model_validate(
                {
                    "subject": subject,
                    "version": next_id,
                    "schema_type": schema_type,
                    "schema": schema,
                }
            )
            versions.append(record)
            return record

    async def get_config(self, subject: str) -> SubjectConfig | None:
        mode = self._configs.get(subject)
        if mode is None:
            return None
        return SubjectConfig(subject=subject, compatibility=mode)

    async def set_config(self, config: SubjectConfig) -> None:
        self._configs[config.subject] = config.compatibility


__all__ = [
    "InMemorySubjectStore",
    "SubjectNotFound",
    "SubjectStore",
    "VersionNotFound",
]
