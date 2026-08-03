"""The migration must produce the schema the ORM expects.

A hand-written migration and a hand-written model can drift silently:
everything passes against ``create_all`` in tests while production, which
is built by Alembic, is missing a column. This compares the two directly.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("alembic")
pytest.importorskip("aiosqlite")

from alembic import command
from alembic.config import Config
from southbound_events.db.models import Base
from sqlalchemy import create_engine, inspect

_SERVICE_ROOT = Path(__file__).resolve().parents[1]


def _alembic_config(database_url: str) -> Config:
    config = Config(str(_SERVICE_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(_SERVICE_ROOT / "alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_migration_creates_the_expected_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "migrated.db"
    url = f"sqlite+aiosqlite:///{db_path}"
    monkeypatch.setenv("CF_SOUTHBOUND_DATABASE_URL", url)

    command.upgrade(_alembic_config(url), "head")

    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert "inbound_seen_events" in inspector.get_table_names()

        migrated = {c["name"] for c in inspector.get_columns("inbound_seen_events")}
        expected = {c.name for c in Base.metadata.tables["inbound_seen_events"].columns}
        assert migrated == expected

        indexes = {i["name"] for i in inspector.get_indexes("inbound_seen_events")}
        assert "ix_inbound_seen_events_first_seen_at" in indexes
    finally:
        engine.dispose()


def test_downgrade_removes_the_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "reverted.db"
    url = f"sqlite+aiosqlite:///{db_path}"
    monkeypatch.setenv("CF_SOUTHBOUND_DATABASE_URL", url)
    config = _alembic_config(url)

    command.upgrade(config, "head")
    command.downgrade(config, "base")

    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert "inbound_seen_events" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()
