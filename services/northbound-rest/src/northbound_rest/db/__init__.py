"""SQL persistence for northbound-rest's connection registry.

Everything here assumes the ``[sql]`` extra is installed. The service
falls back to the in-memory resolver when ``CF_NR_DATABASE_URL`` is
unset, so these imports stay lazy at the call site in ``composition.py``.
"""
