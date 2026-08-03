"""Session/engine helpers for the runtime-worker checkpoint store.

Mirrors ``control_plane_api.db.session`` \u2014 same driver map, same
factory shape \u2014 so operators can reason about both planes with the
same mental model.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

# Same driver aliases as ``control_plane_api.db.session`` so the ops
# story is uniform: users hand us a bare scheme, we snap to the async
# driver our extras install.
_DRIVER_MAP: dict[str, str] = {
    "sqlite": "sqlite+aiosqlite",
    "sqlite+pysqlite": "sqlite+aiosqlite",
    "postgres": "postgresql+asyncpg",
    "postgresql": "postgresql+asyncpg",
    "postgresql+psycopg": "postgresql+asyncpg",
    "postgresql+psycopg2": "postgresql+asyncpg",
}

_SUPPORTED_ASYNC_SCHEMES: frozenset[str] = frozenset(
    {
        "sqlite+aiosqlite",
        "postgresql+asyncpg",
    }
)


def normalize_url(url: str) -> str:
    """Map a database URL to its async-driver equivalent.

    Behaviour matches ``control_plane_api.db.session.normalize_url`` \u2014
    same rules, same error message shape.
    """
    scheme, sep, rest = url.partition("://")
    if not sep:
        raise ValueError(f"database url missing scheme: {url!r}")
    if scheme in _DRIVER_MAP:
        return f"{_DRIVER_MAP[scheme]}://{rest}"
    if scheme in _SUPPORTED_ASYNC_SCHEMES:
        return url
    raise ValueError(f"unsupported database scheme: {scheme!r}")


def build_engine(url: str, *, echo: bool = False) -> AsyncEngine:
    return create_async_engine(normalize_url(url), echo=echo, future=True)


def build_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


__all__ = ["build_engine", "build_sessionmaker", "normalize_url"]
