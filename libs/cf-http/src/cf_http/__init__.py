"""Shared HTTP primitives for connector-framework services.

This package is the single source of truth for:

* :class:`ProblemDetail` — the RFC 7807-ish error DTO every service
  advertises in its OpenAPI spec, and
* :func:`install_problem_detail_handler` — the FastAPI/Starlette exception
  handler that rewrites every raised ``HTTPException`` into that shape so
  the wire matches the schema.

Before this package existed, every service duplicated both, and drift
was inevitable. Any new service should import from here and never
re-declare either symbol.
"""

from cf_http.problem import (
    PROBLEM_MEDIA_TYPE,
    ProblemDetail,
    http_exception_to_problem_detail,
    install_problem_detail_handler,
)

__all__ = [
    "PROBLEM_MEDIA_TYPE",
    "ProblemDetail",
    "http_exception_to_problem_detail",
    "install_problem_detail_handler",
]
