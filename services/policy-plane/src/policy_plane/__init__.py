"""Policy plane FastAPI service.

Public surface:

- `create_app(...)` — the app factory. Callers can inject a preloaded
  `PolicyEngine` and `FGAClient`; tests use this to skip disk I/O.
- `Settings` — pydantic-settings model reading `POLICY_PLANE_*` env vars.

Everything else is an implementation detail.
"""

from policy_plane.app import create_app
from policy_plane.settings import Settings

__all__ = ["Settings", "create_app"]
