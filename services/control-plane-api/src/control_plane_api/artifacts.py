"""Artifact storage for uploaded connector wheels.

The upload endpoint persists two blobs per version:

- the wheel file itself, and
- (optionally) a Sigstore `.sigstore` bundle attached to that wheel.

We keep the storage contract narrow (`put_wheel` / `put_signature`) so
the SQL row only ever references an opaque URI. A `LocalArtifactStore`
writes under a configurable directory and is the default; production
deployments plug in an S3-backed store without touching the router.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True, slots=True)
class StoredArtifact:
    """Result of persisting a wheel or signature bundle."""

    uri: str
    sha256: str
    size: int


class ArtifactStore(Protocol):
    """Persistence for uploaded package artifacts."""

    async def put_wheel(
        self, *, package: str, version: str, filename: str, data: bytes
    ) -> StoredArtifact: ...

    async def put_signature(
        self, *, package: str, version: str, filename: str, data: bytes
    ) -> StoredArtifact: ...

    async def open_wheel(self, uri: str) -> bytes: ...


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class LocalArtifactStore:
    """Filesystem-backed store rooted at a configurable directory.

    Layout::

        <root>/<package>/<version>/<filename>

    The returned `uri` is a `file://` URL so the SQL row keeps a
    self-describing pointer regardless of which backend is active.
    """

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def _path_for(self, package: str, version: str, filename: str) -> Path:
        # `Path.name` strips any client-supplied directory components.
        safe_name = Path(filename).name
        target_dir = self._root / package / version
        target_dir.mkdir(parents=True, exist_ok=True)
        return target_dir / safe_name

    async def _put(
        self, package: str, version: str, filename: str, data: bytes
    ) -> StoredArtifact:
        path = self._path_for(package, version, filename)
        path.write_bytes(data)
        return StoredArtifact(
            uri=path.as_uri(),
            sha256=_sha256_hex(data),
            size=len(data),
        )

    async def put_wheel(
        self, *, package: str, version: str, filename: str, data: bytes
    ) -> StoredArtifact:
        return await self._put(package, version, filename, data)

    async def put_signature(
        self, *, package: str, version: str, filename: str, data: bytes
    ) -> StoredArtifact:
        return await self._put(package, version, filename, data)

    async def open_wheel(self, uri: str) -> bytes:
        if not uri.startswith("file://"):
            raise ValueError(f"LocalArtifactStore cannot open non-file URI: {uri!r}")
        path = Path(uri.removeprefix("file://"))
        return path.read_bytes()
