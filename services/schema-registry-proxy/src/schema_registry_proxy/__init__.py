"""schema-registry-proxy — compat-policing wrapper over a schema registry.

Phase 5.5 slice 1. The public surface is intentionally small:

- ``create_app`` returns a FastAPI ASGI app.
- ``InMemorySubjectStore`` is the default backend; a Confluent HTTP
  backend can be dropped in as long as it satisfies ``SubjectStore``.
- ``check_compatibility`` is exported so the runtime plane (and tests)
  can run the same policy without going through HTTP.
"""

from schema_registry_proxy.app import create_app
from schema_registry_proxy.compat import (
    CompatibilityMode,
    CompatibilityResult,
    CompatibilityViolation,
    check_compatibility,
)
from schema_registry_proxy.models import (
    SubjectConfig,
    SubjectVersion,
)
from schema_registry_proxy.settings import Settings
from schema_registry_proxy.store import (
    InMemorySubjectStore,
    SubjectNotFound,
    SubjectStore,
    VersionNotFound,
)

__all__ = [
    "CompatibilityMode",
    "CompatibilityResult",
    "CompatibilityViolation",
    "InMemorySubjectStore",
    "Settings",
    "SubjectConfig",
    "SubjectNotFound",
    "SubjectStore",
    "SubjectVersion",
    "VersionNotFound",
    "check_compatibility",
    "create_app",
]
