# control-plane-api

FastAPI service that implements the **control plane** of the connector
framework (Phase 1 of `docs/planning/phased_implementation.md`).

Responsibilities:

- Register / version / lifecycle-manage connector packages
  (`ConnectorPackage` from `cf-core`).
- Tenant + RBAC management.
- Policy evaluation via OPA (a stub evaluator is used in tests).
- Store **references** to secrets (`vault://...`) — never the secret
  value itself (ADR-0002).
- Write an append-only audit log of all mutations.

## Architecture

The service is built around a small `Repository` protocol
(`control_plane_api.repository`). Two backends ship today:

| backend | how to enable | notes |
|---|---|---|
| `InMemoryRepository` | default (no config) | pure Python; used for tests, local dev, single-instance smoke |
| `SQLAlchemyRepository` (SQLite) | `pip install control-plane-api[sql]` + set `CF_CONTROL_DATABASE_URL=sqlite:///./cp.db` | async via `aiosqlite`; Alembic-managed schema |
| `SQLAlchemyRepository` (Postgres) | `pip install control-plane-api[postgres]` + set `CF_CONTROL_DATABASE_URL=postgresql://…` | async via `asyncpg` |

Routers depend on the protocol, never on a specific backend, so the SQL
implementation was added without touching HTTP-layer code. Sync-style
URLs (`postgresql://`, `sqlite://`) are auto-mapped to their async
drivers by `db.session.normalize_url`.

## Migrations

Alembic is configured in `alembic.ini` and its `env.py` reads the same
`CF_CONTROL_DATABASE_URL` the app uses. The initial migration
(`20250708_0001_initial_schema`) creates every table.

```bash
# apply migrations
CF_CONTROL_DATABASE_URL=sqlite:///./cp.db \
    uv run alembic -c services/control-plane-api/alembic.ini upgrade head

# roll back one step
CF_CONTROL_DATABASE_URL=sqlite:///./cp.db \
    uv run alembic -c services/control-plane-api/alembic.ini downgrade -1
```

An upgrade→downgrade→upgrade round-trip is exercised by
`tests/test_alembic_migrations.py`.

## Run locally

```bash
uv sync --extra dev                     # installs SQL extras too
uv run uvicorn control_plane_api.app:create_app --factory --reload
```

- OpenAPI: <http://127.0.0.1:8000/docs>
- Health:  <http://127.0.0.1:8000/healthz>
- Ready:   <http://127.0.0.1:8000/readyz>  (probes the repository)

## Tests

```bash
.venv/bin/pytest services/control-plane-api -ra
```

- The InMemory suite always runs.
- The SQL suite (`test_db_session.py`, `test_sql_repository.py`,
  `test_alembic_migrations.py`) auto-skips when the `[sql]` extra isn't
  installed, and auto-runs when it is.
