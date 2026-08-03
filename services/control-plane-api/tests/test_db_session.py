"""Pure tests for the URL normalizer (no SQLAlchemy import required)."""

from __future__ import annotations

import importlib.util

import pytest

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("sqlalchemy") is None,
    reason="sqlalchemy not installed (control-plane-api[sql] extra)",
)


def test_normalize_sqlite_bare_scheme() -> None:
    from control_plane_api.db.session import normalize_url

    assert normalize_url("sqlite:///./x.db") == "sqlite+aiosqlite:///./x.db"


def test_normalize_postgres_bare_scheme() -> None:
    from control_plane_api.db.session import normalize_url

    assert (
        normalize_url("postgresql://u:p@host:5432/db")
        == "postgresql+asyncpg://u:p@host:5432/db"
    )


def test_normalize_maps_psycopg_to_asyncpg() -> None:
    from control_plane_api.db.session import normalize_url

    assert (
        normalize_url("postgresql+psycopg2://u@h/db")
        == "postgresql+asyncpg://u@h/db"
    )


def test_normalize_leaves_async_urls_unchanged() -> None:
    from control_plane_api.db.session import normalize_url

    assert (
        normalize_url("postgresql+asyncpg://u@h/db")
        == "postgresql+asyncpg://u@h/db"
    )


def test_normalize_rejects_unknown_scheme() -> None:
    from control_plane_api.db.session import normalize_url

    with pytest.raises(ValueError, match="unsupported"):
        normalize_url("mysql+aiomysql://u@h/db")


def test_normalize_rejects_missing_scheme() -> None:
    from control_plane_api.db.session import normalize_url

    with pytest.raises(ValueError, match="missing scheme"):
        normalize_url("not-a-url")
