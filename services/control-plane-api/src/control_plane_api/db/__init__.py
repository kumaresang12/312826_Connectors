"""SQLAlchemy 2 async backend for the control-plane repository.

Everything in this subpackage is optional: the `sqlalchemy` import is
deferred to module load, so callers that stick with `InMemoryRepository`
never pay the import cost and don't need the `[sql]` extra installed.

Public surface:

- `Base` — declarative base whose `metadata` drives Alembic autogeneration.
- `models` — ORM classes mirroring `records.py` one-for-one.
- `session.build_engine`, `session.build_sessionmaker`, `session.normalize_url`.
- `repository.SQLAlchemyRepository` — implements the `Repository` protocol.
"""

from __future__ import annotations

from control_plane_api.db.models import Base

__all__ = ["Base"]
