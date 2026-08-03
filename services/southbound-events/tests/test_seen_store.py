"""Tests for the durable seen-store, driven against in-memory SQLite.

The point of this store is the two things the LRU cannot do: survive a
restart, and refuse to evict under pressure. Both are asserted here
directly, because "durable" is otherwise just a word in a docstring.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("aiosqlite")

from southbound_events.db.session import build_engine, build_sessionmaker, normalize_url
from southbound_events.db.store import SqlSeenStore, build_sql_store, create_all
from southbound_events.dedup import InMemorySeenStore, SeenStore, dedup_key
from southbound_events.intake import EventIntake
from southbound_events.models import InboundMessage
from southbound_events.sinks import RecordingSink
from southbound_events.source import InMemoryEventSource

_URL = "sqlite+aiosqlite:///:memory:"


async def _store() -> tuple[SqlSeenStore, object]:
    """A store on a shared in-memory SQLite database.

    A plain ``:memory:`` URL gives every pooled connection its own empty
    database, so the table would vanish between calls. ``StaticPool`` via
    a single connection is what keeps one database for the test.
    """
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import StaticPool

    engine = create_async_engine(
        _URL, poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    await create_all(engine)
    return SqlSeenStore(build_sessionmaker(engine)), engine


class TestUrlNormalisation:
    def test_sqlite_gets_the_async_driver(self) -> None:
        assert normalize_url("sqlite:///./x.db") == "sqlite+aiosqlite:///./x.db"

    def test_postgres_gets_asyncpg(self) -> None:
        assert normalize_url("postgresql://u:p@h/db") == "postgresql+asyncpg://u:p@h/db"

    def test_async_urls_pass_through(self) -> None:
        assert normalize_url(_URL) == _URL

    def test_unknown_scheme_fails_fast(self) -> None:
        with pytest.raises(ValueError, match="unsupported database scheme"):
            normalize_url("mysql://u:p@h/db")

    def test_missing_scheme_fails_fast(self) -> None:
        with pytest.raises(ValueError, match="missing scheme"):
            normalize_url("just-a-path")


class TestSqlSeenStore:
    async def test_satisfies_the_seen_store_protocol(self) -> None:
        store, engine = await _store()
        try:
            assert isinstance(store, SeenStore)
        finally:
            await engine.dispose()  # type: ignore[attr-defined]

    async def test_matches_the_in_memory_store_protocol_from_northbound(self) -> None:
        """Both planes must speak one dedup vocabulary."""
        from northbound_events.consumer import SeenStore as NorthboundSeenStore

        store, engine = await _store()
        try:
            assert isinstance(store, NorthboundSeenStore)
            assert isinstance(InMemorySeenStore(), NorthboundSeenStore)
        finally:
            await engine.dispose()  # type: ignore[attr-defined]

    async def test_remembers_a_key(self) -> None:
        store, engine = await _store()
        try:
            key = dedup_key("acme", {"table": "incident", "sys_id": "1"})
            assert await store.seen(key) is False
            await store.remember(key)
            assert await store.seen(key) is True
        finally:
            await engine.dispose()  # type: ignore[attr-defined]

    async def test_remember_is_idempotent(self) -> None:
        """A concurrent second writer must not blow up or double-insert."""
        store, engine = await _store()
        try:
            await store.remember("acme:incident:1:t")
            await store.remember("acme:incident:1:t")
            assert await store.size() == 1
        finally:
            await engine.dispose()  # type: ignore[attr-defined]

    async def test_distinct_keys_are_tracked_separately(self) -> None:
        store, engine = await _store()
        try:
            await store.remember("acme:incident:1:t1")
            await store.remember("acme:incident:1:t2")
            await store.remember("beta:incident:1:t1")
            assert await store.size() == 3
            assert await store.seen("acme:incident:1:t1") is True
            assert await store.seen("acme:incident:9:t1") is False
        finally:
            await engine.dispose()  # type: ignore[attr-defined]

    async def test_does_not_evict_under_pressure(self) -> None:
        """Unlike the LRU, an old key stays honoured however many follow."""
        store, engine = await _store()
        try:
            await store.remember("acme:incident:first:t")
            for n in range(200):
                await store.remember(f"acme:incident:{n}:t")
            assert await store.seen("acme:incident:first:t") is True
        finally:
            await engine.dispose()  # type: ignore[attr-defined]

    async def test_prune_retires_only_keys_past_the_window(self) -> None:
        store, engine = await _store()
        try:
            await store.remember("acme:incident:old:t")
            await store.remember("acme:incident:new:t")
            # Nothing is old enough yet.
            assert await store.prune(older_than=datetime.now(UTC) - timedelta(days=1)) == 0
            assert await store.size() == 2
            # Everything is, once the cutoff moves past now.
            assert await store.prune(older_than=datetime.now(UTC) + timedelta(days=1)) == 2
            assert await store.size() == 0
        finally:
            await engine.dispose()  # type: ignore[attr-defined]

    async def test_a_pruned_key_is_no_longer_recognised(self) -> None:
        """Retention is a real window, not a soft delete."""
        store, engine = await _store()
        try:
            await store.remember("acme:incident:1:t")
            await store.prune(older_than=datetime.now(UTC) + timedelta(days=1))
            assert await store.seen("acme:incident:1:t") is False
        finally:
            await engine.dispose()  # type: ignore[attr-defined]


class TestDurabilityAcrossRestart:
    async def test_dedup_survives_a_new_store_on_the_same_database(
        self, tmp_path: object
    ) -> None:
        """The whole reason the SQL backend exists.

        A file-backed database stands in for the process restarting: the
        second store shares no memory with the first, only the table.
        """
        url = f"sqlite+aiosqlite:///{tmp_path}/seen.db"  # type: ignore[str-bytes-safe]
        engine = build_engine(url)
        await create_all(engine)
        first = SqlSeenStore(build_sessionmaker(engine))

        source = InMemoryEventSource(
            [InboundMessage(message_id="m1", body={"table": "incident", "sys_id": "1"})]
        )
        sink = RecordingSink()
        intake = EventIntake(
            source=source,
            seen=first,
            sink=sink,
            tenant="acme",
            connection_id="snow-prod",
        )
        assert (await intake.run_once()).delivered == 1
        await engine.dispose()

        # "Restart": brand-new engine, store, and intake over the same file.
        second_store, second_engine = build_sql_store(url)
        try:
            source2 = InMemoryEventSource(
                [
                    InboundMessage(
                        message_id="m2", body={"table": "incident", "sys_id": "1"}
                    )
                ]
            )
            sink2 = RecordingSink()
            intake2 = EventIntake(
                source=source2,
                seen=second_store,
                sink=sink2,
                tenant="acme",
                connection_id="snow-prod",
            )
            result = await intake2.run_once()

            assert result.duplicates == 1
            assert sink2.envelopes == []
        finally:
            await second_engine.dispose()
