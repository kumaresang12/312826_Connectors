"""Environment-driven selection of the Enterprise Memory backend.

The corpus lane writes through :class:`~ingestion.memory.EnterpriseMemoryPort`,
so *which* store sits behind it is a deployment decision, not a code one.
This module is the single place that decision is made::

    CF_INGEST_MEMORY_BACKEND=inmemory   # default — hermetic, no network
    CF_INGEST_MEMORY_BACKEND=cognee     # Cognee knowledge graph

``inmemory`` stays the default on purpose: the test suites and a
credential-free boot must not require a running external service or an
LLM key, the same convention the control plane uses for
``CF_CONTROL_DATABASE_URL``.

Adding a backend tomorrow is a new module plus one entry in
:data:`_BUILDERS` — no change to the workflow, the worker, or compose's
base file (the per-backend service block lives in its own override under
``deploy/local/memory/``).
"""

from __future__ import annotations

import os
from collections.abc import Callable

from ingestion.memory import EnterpriseMemoryPort, InMemoryEnterpriseMemory

DEFAULT_BACKEND = "inmemory"

#: Cognee call budget. Generous because ``add`` on a large document does
#: real parsing work server-side before it answers.
DEFAULT_COGNEE_TIMEOUT_S = 120.0

_TRUTHY = {"1", "true", "yes", "on"}
_FALSEY = {"0", "false", "no", "off"}


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _flag(name: str, *, default: bool) -> bool:
    raw = _env(name).lower()
    if raw in _TRUTHY:
        return True
    if raw in _FALSEY:
        return False
    return default


def backend_name() -> str:
    """Selected backend name, lowercased (:data:`DEFAULT_BACKEND` if unset)."""
    return _env("CF_INGEST_MEMORY_BACKEND", DEFAULT_BACKEND).lower() or DEFAULT_BACKEND


def _build_inmemory() -> EnterpriseMemoryPort:
    return InMemoryEnterpriseMemory()


def _build_cognee() -> EnterpriseMemoryPort:
    from ingestion.cognee_memory import (  # noqa: PLC0415
        DEFAULT_BASE_URL,
        DEFAULT_EMAIL,
        DEFAULT_PASSWORD,
        CogneeEnterpriseMemory,
    )

    api_key = _env("CF_INGEST_COGNEE_API_KEY")
    # Cognee requires auth unless ENABLE_BACKEND_ACCESS_CONTROL=false. We
    # default to its documented single-user credentials so the local stack
    # works either way; an API key wins when one is configured.
    email = _env("CF_INGEST_COGNEE_EMAIL", DEFAULT_EMAIL)
    password = _env("CF_INGEST_COGNEE_PASSWORD", DEFAULT_PASSWORD)
    try:
        timeout = float(_env("CF_INGEST_COGNEE_TIMEOUT_S") or DEFAULT_COGNEE_TIMEOUT_S)
    except ValueError:
        timeout = DEFAULT_COGNEE_TIMEOUT_S
    return CogneeEnterpriseMemory(
        _env("CF_INGEST_COGNEE_URL", DEFAULT_BASE_URL),
        api_key=api_key or None,
        email=None if api_key else email,
        password=None if api_key else password,
        # Graph building costs LLM tokens; leaving it on is right for a
        # demo but an operator ingesting a large corpus may want to add
        # first and cognify once, by hand.
        cognify=_flag("CF_INGEST_COGNEE_COGNIFY", default=True),
        timeout=timeout,
    )


_BUILDERS: dict[str, Callable[[], EnterpriseMemoryPort]] = {
    "inmemory": _build_inmemory,
    "cognee": _build_cognee,
}


def build_memory() -> EnterpriseMemoryPort:
    """Construct the configured backend.

    Raises :class:`ValueError` on an unknown name rather than falling back
    to the in-memory fake. A typo that silently degrades to a store nobody
    can query looks exactly like "the external service isn't receiving
    anything", which is an expensive thing to debug.
    """
    name = backend_name()
    builder = _BUILDERS.get(name)
    if builder is None:
        supported = ", ".join(sorted(_BUILDERS))
        raise ValueError(f"unknown CF_INGEST_MEMORY_BACKEND {name!r} (supported: {supported})")
    return builder()


def describe_backend() -> str:
    """One-line, secret-free description for the worker's boot log."""
    name = backend_name()
    if name == "cognee":
        from ingestion.cognee_memory import DEFAULT_BASE_URL  # noqa: PLC0415

        url = _env("CF_INGEST_COGNEE_URL", DEFAULT_BASE_URL)
        auth = "api-key" if _env("CF_INGEST_COGNEE_API_KEY") else "login"
        cognify = _flag("CF_INGEST_COGNEE_COGNIFY", default=True)
        return f"cognee ({url}, auth={auth}, cognify={cognify})"
    return name


__all__ = [
    "DEFAULT_BACKEND",
    "backend_name",
    "build_memory",
    "describe_backend",
]
