"""Parity + durability tests for ``SQLAlchemySubscriptionStore``.

Runs the store against a SQLite database whose schema was created by
this service's Alembic migration, mirroring
``control-plane-api/tests/test_sql_repository.py``. Skipped when the
``[sql]`` extra isn't installed.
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
from northbound_webhooks import Subscription

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("sqlalchemy") is None
    or importlib.util.find_spec("aiosqlite") is None
    or importlib.util.find_spec("alembic") is None,
    reason="northbound-webhooks[sql] extra not installed",
)


def _make(
    *,
    tenant: str = "acme",
    connector: str | None = "shopify",
    capability: str | None = None,
    secret: str = "s" * 40,
    active: bool = True,
) -> Subscription:
    return Subscription(
        tenant_id=tenant,
        url="https://example.test/hook",  # type: ignore[arg-type]
        connector=connector,
        capability=capability,
        secret=secret,
        active=active,
    )


def _upgrade_head(url: str) -> None:
    from alembic import command
    from alembic.config import Config

    alembic_ini = Path(__file__).resolve().parents[1] / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")


@pytest_asyncio.fixture
async def sql_store() -> AsyncIterator[Any]:
    """A ``SQLAlchemySubscriptionStore`` whose schema is created by Alembic.

    Uses a temp-file SQLite DB (Alembic + async engines don't share an
    in-memory ``:memory:`` connection cleanly). Deleted on teardown.
    """

    from northbound_webhooks.db.session import build_engine, build_sessionmaker
    from northbound_webhooks.db.store import SQLAlchemySubscriptionStore

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / f"wh-{uuid.uuid4().hex}.db"
        url = f"sqlite+aiosqlite:///{db_path}"
        _upgrade_head(url)

        engine = build_engine(url)
        sm = build_sessionmaker(engine)
        try:
            yield SQLAlchemySubscriptionStore(sm)
        finally:
            await engine.dispose()


class TestSQLSubscriptionStore:
    @pytest.mark.asyncio
    async def test_add_get_list_delete(self, sql_store: Any) -> None:
        sub = _make()
        await sql_store.add(sub)

        got = await sql_store.get(sub.id)
        assert got is not None
        assert got.id == sub.id
        # HMAC secret round-trips (this is the whole point of B.M2).
        assert got.secret == sub.secret
        assert got.url == sub.url

        all_ = await sql_store.list_all()
        assert len(all_) == 1

        assert await sql_store.delete(sub.id) is True
        assert await sql_store.get(sub.id) is None
        assert await sql_store.delete(sub.id) is False  # idempotent

    @pytest.mark.asyncio
    async def test_add_rejects_duplicate_id(self, sql_store: Any) -> None:
        sub = _make()
        await sql_store.add(sub)
        with pytest.raises(ValueError, match="already exists"):
            await sql_store.add(sub)

    @pytest.mark.asyncio
    async def test_matching_filters_by_tenant_and_connector(
        self, sql_store: Any
    ) -> None:
        a = _make(tenant="acme", connector="shopify")
        b = _make(tenant="acme", connector="stripe")
        c = _make(tenant="other", connector="shopify")
        for s in (a, b, c):
            await sql_store.add(s)

        matches = await sql_store.matching(
            tenant_id="acme", connector="shopify", capability="orders"
        )
        assert {m.id for m in matches} == {a.id}

    @pytest.mark.asyncio
    async def test_matching_wildcards(self, sql_store: Any) -> None:
        wild = _make(connector=None, capability=None)
        await sql_store.add(wild)
        matches = await sql_store.matching(
            tenant_id="acme", connector="anything", capability="whatever"
        )
        assert {m.id for m in matches} == {wild.id}

    @pytest.mark.asyncio
    async def test_matching_specific_capability(self, sql_store: Any) -> None:
        sub = _make(capability="orders.list")
        await sql_store.add(sub)
        assert await sql_store.matching(
            tenant_id="acme", connector="shopify", capability="orders.list"
        )
        assert not await sql_store.matching(
            tenant_id="acme", connector="shopify", capability="orders.get"
        )

    @pytest.mark.asyncio
    async def test_matching_excludes_inactive(self, sql_store: Any) -> None:
        sub = _make(active=False)
        await sql_store.add(sub)
        # list_all still surfaces it...
        assert len(await sql_store.list_all()) == 1
        # ...but matching never delivers to a disabled subscription.
        assert not await sql_store.matching(
            tenant_id="acme", connector="shopify", capability="orders"
        )


class TestDurability:
    @pytest.mark.asyncio
    async def test_subscription_survives_reopen(self) -> None:
        """A subscription (and its secret) persists across a fresh engine.

        This is the B.M2 acceptance criterion: dispose the engine
        (simulating a restart), rebuild against the same DB file, and
        confirm the subscription is still readable with its HMAC key.
        """

        from northbound_webhooks.db.session import (
            build_engine,
            build_sessionmaker,
        )
        from northbound_webhooks.db.store import SQLAlchemySubscriptionStore

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / f"wh-{uuid.uuid4().hex}.db"
            url = f"sqlite+aiosqlite:///{db_path}"
            _upgrade_head(url)

            sub = _make(secret="k" * 48)

            engine = build_engine(url)
            store = SQLAlchemySubscriptionStore(build_sessionmaker(engine))
            await store.add(sub)
            await engine.dispose()

            # Fresh engine == fresh process, same file.
            engine2 = build_engine(url)
            store2 = SQLAlchemySubscriptionStore(build_sessionmaker(engine2))
            try:
                got = await store2.get(sub.id)
                assert got is not None
                assert got.id == sub.id
                assert got.secret == sub.secret
            finally:
                await engine2.dispose()
