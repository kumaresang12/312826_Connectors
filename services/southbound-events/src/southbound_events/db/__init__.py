"""SQL persistence for the durable seen-store.

Importing this package requires the ``[sql]`` extra. The intake loop
itself does not import it — it takes any ``SeenStore`` — so the service
still runs (with in-memory dedup) without SQLAlchemy installed.
"""
