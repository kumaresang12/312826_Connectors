"""SQL persistence for dlq-replay.

Everything here assumes the ``[sql]`` extra is installed (SQLAlchemy +
a driver). The service falls back to the in-memory store when
``CF_DLQ_DATABASE_URL`` is unset, so these imports stay lazy at the
call site in ``app.py``.
"""
