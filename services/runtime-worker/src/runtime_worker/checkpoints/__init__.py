"""SQL-backed checkpoint store (Slice 2.5).

Everything here is optional \u2014 installing ``runtime-worker[sql]`` (or
``[postgres]``) wires in SQLAlchemy 2 async + Alembic. Callers who
stick with ``cf_sdk.InMemoryCheckpointHandle`` don't need the extra.

Public surface:

- ``Base`` \u2014 declarative base for the ``checkpoints`` table (Alembic
  autogen target).
- ``CheckpointRow`` \u2014 ORM model.
- ``SQLCheckpointHandle`` \u2014 implements ``cf_sdk.CheckpointHandle``.
- ``build_engine``, ``build_sessionmaker``, ``normalize_url`` \u2014 same
  factory shape as the control-plane DB layer.
"""

from runtime_worker.checkpoints.session import (
    build_engine,
    build_sessionmaker,
    normalize_url,
)
from runtime_worker.checkpoints.store import Base, CheckpointRow, SQLCheckpointHandle

__all__ = [
    "Base",
    "CheckpointRow",
    "SQLCheckpointHandle",
    "build_engine",
    "build_sessionmaker",
    "normalize_url",
]
