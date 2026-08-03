"""Alembic environment for the approvals service.

Runs migrations either offline (emits SQL) or online (opens an async
engine and executes). The database URL is resolved in this order:

1. ``CF_APPROVALS_DATABASE_URL`` env var (matches the app's setting).
2. ``sqlalchemy.url`` from ``alembic.ini``.

Metadata is taken from the ORM ``Base`` in ``cf_approvals.db.models``
(the store lives in the shared cf-approvals lib; migrations are a
service/deploy concern and live here).
"""

from __future__ import annotations

import asyncio
import os
import threading
from logging.config import fileConfig

from alembic import context
from cf_approvals.db.models import Base
from cf_approvals.db.session import build_engine
from sqlalchemy.engine import Connection

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# The local harness points every service at the same Postgres database,
# so each service needs its own Alembic bookkeeping table or their
# independent migration histories collide on the default
# ``alembic_version`` (control-plane already owns that one). Data table
# names don't clash — only Alembic's version pointer would.
VERSION_TABLE = "alembic_version_approvals"


def _database_url() -> str:
    return (
        os.environ.get("CF_APPROVALS_DATABASE_URL")
        or config.get_main_option("sqlalchemy.url")
        or "sqlite+aiosqlite:///./approvals.db"
    )


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        version_table=VERSION_TABLE,
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        version_table=VERSION_TABLE,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = build_engine(_database_url())
    async with engine.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await engine.dispose()


def _run_online() -> None:
    """Run online migrations, tolerating an already-running event loop.

    Alembic's env.py is invoked synchronously by the CLI, but our tests
    call ``alembic.command.upgrade(...)`` from inside a pytest-asyncio
    fixture that already owns the running loop. Detect that case and
    hand execution to a fresh loop on a worker thread.
    """

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(run_migrations_online())
        return

    exc: list[BaseException] = []

    def _target() -> None:
        try:
            asyncio.run(run_migrations_online())
        except BaseException as e:  # noqa: BLE001
            exc.append(e)

    t = threading.Thread(target=_target, name="alembic-migrate", daemon=True)
    t.start()
    t.join()
    if exc:
        raise exc[0]


if context.is_offline_mode():
    run_migrations_offline()
else:
    _run_online()
