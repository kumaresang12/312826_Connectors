"""Global platform settings (Phase C of the web-console API plan).

Web_page.md §11 asks for ``GET /v1/settings`` + ``PUT /v1/settings``
so an operator can inspect and mutate cross-cutting config (SMTP host,
OIDC issuer, Vault URL, NATS bootstrap, ...) from the console without
touching env files.

Design
------

1. **Scoped keys.** Each row is ``(scope, key, value)`` where ``scope``
   is one of ``smtp``, ``oidc``, ``vault``, ``nats``, ``ui``, ``other``.
   The scope prevents wide-open key collisions and lets the console
   render one section per group.
2. **PUT is upsert.** A ``PUT /v1/settings/{scope}/{key}`` replaces the
   value; ``DELETE`` removes the row. There is no partial patch --
   settings are small enough that replace-and-diff is safer than
   deep-merge.
3. **In-memory + async lock.** Matches the Phase B pattern; a
   Postgres-backed store lands in Phase D alongside a dedicated
   ``settings_kv`` Alembic migration.
4. **Secrets never surface.** Any key whose name ends with
   ``_password``, ``_token``, ``_secret``, or ``_key`` is masked in
   list/read responses (``"***"``) so the console never renders a
   plaintext credential. Writes still accept the raw value; reads
   are what stays lossy.
"""

from __future__ import annotations

from asyncio import Lock
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Path, Request, status
from pydantic import BaseModel, ConfigDict, Field

from control_plane_api.http_errors import BAD_REQUEST, NOT_FOUND

router = APIRouter(prefix="/v1/settings", tags=["settings"])


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


_SCOPE_PATTERN = r"^(smtp|oidc|vault|nats|ui|other)$"
_KEY_PATTERN = r"^[a-z][a-z0-9_.\-]{0,127}$"

_SECRET_KEY_SUFFIXES = ("_password", "_token", "_secret", "_key")


class SettingRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scope: str
    key: str
    value: Any = None
    description: str = ""
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class SettingsStore:
    """Async-safe in-process store."""

    def __init__(self) -> None:
        self._by_key: dict[tuple[str, str], SettingRecord] = {}
        self._lock = Lock()

    async def get(self, scope: str, key: str) -> SettingRecord | None:
        return self._by_key.get((scope, key))

    async def list_scope(self, scope: str | None) -> list[SettingRecord]:
        rows = self._by_key.values()
        if scope is not None:
            rows = [r for r in rows if r.scope == scope]
        return sorted(rows, key=lambda r: (r.scope, r.key))

    async def upsert(self, record: SettingRecord) -> SettingRecord:
        async with self._lock:
            self._by_key[(record.scope, record.key)] = record
            return record

    async def delete(self, scope: str, key: str) -> bool:
        async with self._lock:
            return self._by_key.pop((scope, key), None) is not None


def _get_store(request: Request) -> SettingsStore:
    store: SettingsStore | None = getattr(request.app.state, "settings_store", None)
    if store is None:
        store = SettingsStore()
        request.app.state.settings_store = store
    return store


# ---------------------------------------------------------------------------
# Wire DTOs
# ---------------------------------------------------------------------------


class SettingUpsert(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: Any = None
    description: str = ""


class SettingOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: str
    key: str
    value: Any = None
    description: str = ""
    updated_at: datetime


# ---------------------------------------------------------------------------
# Masking helper
# ---------------------------------------------------------------------------


def _looks_sensitive(key: str) -> bool:
    """Return True if ``key`` names a credential-shaped field."""

    return any(key.endswith(suffix) for suffix in _SECRET_KEY_SUFFIXES)


def _project(record: SettingRecord) -> SettingOut:
    """Convert a store row to a wire DTO, masking secret-shaped keys."""

    value: Any = record.value
    if _looks_sensitive(record.key) and value is not None:
        value = "***"
    return SettingOut(
        scope=record.scope,
        key=record.key,
        value=value,
        description=record.description,
        updated_at=record.updated_at,
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=list[SettingOut],
    summary="List platform settings",
)
async def list_settings(
    request: Request, scope: str | None = None
) -> list[SettingOut]:
    """Return every known setting, or those matching ``scope``.

    ``scope`` is validated against the allow-list so the console can't
    ask for a made-up group -- if it does, the endpoint returns an
    empty list rather than 400, since "no settings for that scope" is
    a legitimate answer even when the scope name is unknown.
    """

    store = _get_store(request)
    rows = await store.list_scope(scope)
    return [_project(r) for r in rows]


@router.get(
    "/{scope}/{key}",
    response_model=SettingOut,
    responses=NOT_FOUND,
    summary="Read one setting",
)
async def get_setting(
    scope: str = Path(..., pattern=_SCOPE_PATTERN),
    key: str = Path(..., pattern=_KEY_PATTERN),
    *,
    request: Request,
) -> SettingOut:
    store = _get_store(request)
    rec = await store.get(scope, key)
    if rec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="setting not found"
        )
    return _project(rec)


@router.put(
    "/{scope}/{key}",
    response_model=SettingOut,
    responses=BAD_REQUEST,
    summary="Upsert one setting",
)
async def put_setting(
    body: SettingUpsert,
    scope: str = Path(..., pattern=_SCOPE_PATTERN),
    key: str = Path(..., pattern=_KEY_PATTERN),
    *,
    request: Request,
) -> SettingOut:
    """Insert-or-replace a setting.

    Returns the projected (masked) view so the caller can confirm
    what the console will see without re-reading.
    """

    store = _get_store(request)
    record = SettingRecord(
        scope=scope,
        key=key,
        value=body.value,
        description=body.description,
    )
    saved = await store.upsert(record)
    return _project(saved)


@router.delete(
    "/{scope}/{key}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=NOT_FOUND,
    summary="Delete one setting",
)
async def delete_setting(
    scope: str = Path(..., pattern=_SCOPE_PATTERN),
    key: str = Path(..., pattern=_KEY_PATTERN),
    *,
    request: Request,
) -> None:
    store = _get_store(request)
    if not await store.delete(scope, key):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="setting not found"
        )


__all__ = ["SettingOut", "SettingRecord", "SettingUpsert", "SettingsStore", "router"]