"""Async engine + sessionmaker factory and URL helpers.

Only the driver-normalization helper is safe to import when SQLAlchemy
isn't installed; everything else assumes the `[sql]` (or `[postgres]`)
extra is present.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

# ---------------------------------------------------------------------------
# URL normalization
# ---------------------------------------------------------------------------


_DRIVER_MAP: dict[str, str] = {
    # Users commonly hand us the sync driver names or bare schemes; snap
    # them to the async drivers that ship with our extras.
    "sqlite": "sqlite+aiosqlite",
    "sqlite+pysqlite": "sqlite+aiosqlite",
    "postgres": "postgresql+asyncpg",
    "postgresql": "postgresql+asyncpg",
    "postgresql+psycopg": "postgresql+asyncpg",
    "postgresql+psycopg2": "postgresql+asyncpg",
}

# Async driver schemes we accept as-is (must match what the [sql]/[postgres]
# extras actually install).
_SUPPORTED_ASYNC_SCHEMES: frozenset[str] = frozenset(
    {
        "sqlite+aiosqlite",
        "postgresql+asyncpg",
    }
)


def normalize_url(url: str) -> str:
    """Map a database URL to its async-driver equivalent.

    - `sqlite:///./x.db`               -> `sqlite+aiosqlite:///./x.db`
    - `postgresql://u:p@h/db`          -> `postgresql+asyncpg://u:p@h/db`
    - Already-async URLs pass through unchanged.

    Raises `ValueError` for schemes we don't understand — better to fail
    fast than to try a driver the process can't load.
    """

    scheme, sep, rest = url.partition("://")
    if not sep:
        raise ValueError(f"database url missing scheme: {url!r}")
    if scheme in _DRIVER_MAP:
        return f"{_DRIVER_MAP[scheme]}://{rest}"
    if scheme in _SUPPORTED_ASYNC_SCHEMES:
        return url
    raise ValueError(f"unsupported database scheme: {scheme!r}")


# ---------------------------------------------------------------------------
# Engine + session helpers
# ---------------------------------------------------------------------------


def build_engine(url: str, *, echo: bool = False) -> AsyncEngine:
    """Create an async engine from a (possibly non-normalized) URL."""

    return create_async_engine(normalize_url(url), echo=echo, future=True)


def build_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Build the async sessionmaker used by `SQLAlchemyRepository`."""

    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


@asynccontextmanager
async def session_scope(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Yield a session, committing on success and rolling back on error."""

    async with sessionmaker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
