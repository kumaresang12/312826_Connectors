"""SQL persistence for northbound-webhooks.

Everything in this package assumes the ``[sql]`` extra is installed
(SQLAlchemy + a driver). The service falls back to the in-memory store
when ``CF_WEBHOOKS_DATABASE_URL`` is unset, so these imports are kept
lazy at the call sites in ``app.py``.
"""
