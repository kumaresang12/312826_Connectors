"""Parity + durability tests for ``SQLAlchemyConnectionResolver``.

Runs the resolver against a SQLite database whose schema was created by
this service's Alembic migration, mirroring the other services'
``test_sql_store.py``. Skipped when the ``[sql]`` extra isn't installed.
"""

from __future__ import annotations

import importlib.util
import tempfile
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from northbound_rest import ResolvedConnection

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("sqlalchemy") is None
    or importlib.util.find_spec("aiosqlite") is None
    or importlib.util.find_spec("alembic") is None,
    reason="northbound-rest[sql] extra not installed",
)


def _conn(
    *,
    tenant: str = "acme",
    connector: str = "shopify",
    version: str = "1.2.3",
) -> ResolvedConnection:
    return ResolvedConnection(
        tenant=tenant,
        connector=connector,
        connector_version=version,
        config_values={"shop": "acme.myshopify.com"},
        secret_refs={"api_key": "vault://kv/acme/shopify#api_key"},
    )


def _upgrade_head(url: str) -> None:
    from alembic import command
    from alembic.config import Config

    alembic_ini = Path(__file__).resolve().parents[1] / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")


@pytest_asyncio.fixture
async def sql_resolver() -> AsyncIterator[Any]:
    from northbound_rest.db.session import build_engine
    from northbound_rest.db.store import SQLAlchemyConnectionResolver

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / f"nr-{uuid.uuid4().hex}.db"
        url = f"sqlite+aiosqlite:///{db_path}"
        _upgrade_head(url)

        engine = build_engine(url)
        try:
            yield SQLAlchemyConnectionResolver(engine)
        finally:
            await engine.dispose()


class TestSQLConnectionResolver:
    @pytest.mark.asyncio
    async def test_create_and_resolve(self, sql_resolver: Any) -> None:
        assert await sql_resolver.is_empty() is True
        await sql_resolver.create("conn-1", _conn())
        got = await sql_resolver.resolve("conn-1")
        assert got is not None
        assert got.tenant == "acme"
        assert got.connector == "shopify"
        assert got.connector_version == "1.2.3"
        assert got.config_values == {"shop": "acme.myshopify.com"}
        assert got.secret_refs == {"api_key": "vault://kv/acme/shopify#api_key"}
        assert await sql_resolver.is_empty() is False

    @pytest.mark.asyncio
    async def test_resolve_unknown_returns_none(self, sql_resolver: Any) -> None:
        assert await sql_resolver.resolve("nope") is None

    @pytest.mark.asyncio
    async def test_create_is_upsert(self, sql_resolver: Any) -> None:
        await sql_resolver.create("conn-1", _conn(version="1.0.0"))
        await sql_resolver.create("conn-1", _conn(version="2.0.0"))
        got = await sql_resolver.resolve("conn-1")
        assert got is not None
        assert got.connector_version == "2.0.0"
        assert len(await sql_resolver.list_connections()) == 1

    @pytest.mark.asyncio
    async def test_delete(self, sql_resolver: Any) -> None:
        await sql_resolver.create("conn-1", _conn())
        assert await sql_resolver.delete("conn-1") is True
        assert await sql_resolver.resolve("conn-1") is None
        # Deleting an absent id is a no-op returning False.
        assert await sql_resolver.delete("conn-1") is False

    @pytest.mark.asyncio
    async def test_list_connections(self, sql_resolver: Any) -> None:
        await sql_resolver.create("conn-a", _conn(tenant="acme"))
        await sql_resolver.create("conn-b", _conn(tenant="other"))
        items = await sql_resolver.list_connections()
        assert {cid for cid, _ in items} == {"conn-a", "conn-b"}


class TestDurability:
    @pytest.mark.asyncio
    async def test_connection_survives_reopen(self) -> None:
        """B.M5 acceptance: register a connection, "restart", it resolves.

        Dispose the engine (simulating a northbound-rest restart), rebuild
        against the same DB file, and confirm the connection is still
        resolvable without any JSON-file edit.
        """

        from northbound_rest.db.session import build_engine
        from northbound_rest.db.store import SQLAlchemyConnectionResolver

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / f"nr-{uuid.uuid4().hex}.db"
            url = f"sqlite+aiosqlite:///{db_path}"
            _upgrade_head(url)

            engine = build_engine(url)
            resolver = SQLAlchemyConnectionResolver(engine)
            await resolver.create("conn-durable", _conn(version="4.5.6"))
            await engine.dispose()

            # Fresh engine == fresh process, same file.
            engine2 = build_engine(url)
            resolver2 = SQLAlchemyConnectionResolver(engine2)
            try:
                got = await resolver2.resolve("conn-durable")
                assert got is not None
                assert got.connector_version == "4.5.6"
                assert got.config_values == {"shop": "acme.myshopify.com"}
            finally:
                await engine2.dispose()
