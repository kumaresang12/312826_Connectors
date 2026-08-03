"""Relationship-based authorization (OpenFGA-compatible).

Public surface:

- `FGAClient` — protocol every backend implements.
- `InMemoryFGAClient` — deny-by-default tuple store with a minimal
  relationship walker; used by tests and local dev.
- `HTTPOpenFGAClient` — wire client for a real OpenFGA server (lazily
  imported so the `[http]` extra stays optional).
- `Tuple`, `CheckRequest`, `CheckResponse` — value objects on the wire.
- `AuthorizationModel`, `parse_fga_model` — minimal `.fga` DSL loader.
- `AuthorizationError`, `AuthorizationModelError` — narrow error types.
"""

from cf_authz.errors import AuthorizationError, AuthorizationModelError
from cf_authz.memory import InMemoryFGAClient
from cf_authz.model import AuthorizationModel, RelationDefinition, parse_fga_model
from cf_authz.protocol import CheckRequest, CheckResponse, FGAClient, Tuple

__all__ = [
    "AuthorizationError",
    "AuthorizationModel",
    "AuthorizationModelError",
    "CheckRequest",
    "CheckResponse",
    "FGAClient",
    "InMemoryFGAClient",
    "RelationDefinition",
    "Tuple",
    "parse_fga_model",
]


def build_http_client(api_url: str, store_id: str, *, model_id: str | None = None):
    """Convenience factory for the optional HTTP backend.

    Deferred import so `import cf_authz` never requires httpx.
    """
    from cf_authz.http import HTTPOpenFGAClient  # noqa: PLC0415

    return HTTPOpenFGAClient(api_url=api_url, store_id=store_id, model_id=model_id)
