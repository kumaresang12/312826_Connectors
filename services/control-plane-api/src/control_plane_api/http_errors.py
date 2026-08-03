"""Shared OpenAPI ``responses=`` maps for error branches.

Every route that raises `HTTPException` should attach the appropriate
subset of these so the OpenAPI document actually publishes our
`ProblemDetail` error DTO. Without this, FastAPI happily strips
unused schemas from ``components.schemas`` and client SDKs generated
off the OpenAPI can't spell our error body.

Usage
-----
    @router.get("/foo/{id}", response_model=Foo, responses=NOT_FOUND)
    async def get_foo(id: str) -> Foo: ...

    @router.post("/foo", response_model=Foo, status_code=201,
                 responses=CREATED_OR_CONFLICT)
    async def create_foo(body: FooCreate) -> Foo: ...

Design
------
FastAPI merges these dicts with the auto-derived responses (200/422/…),
so we only list the *extra* status codes each route can produce, and
always point them at `ProblemDetail` for schema stability.

The actual ``HTTPException`` → ``ProblemDetail`` handler lives in the
``cf-http`` shared library so every service uses the same implementation;
this module keeps the response-fragment helpers used by control-plane
routers and re-exports :func:`install_problem_detail_handler` for
back-compat with callers importing from here.
"""

from __future__ import annotations

from typing import Any

from cf_http import (
    ProblemDetail,
    http_exception_to_problem_detail,
    install_problem_detail_handler,
)


def _pd(description: str) -> dict[str, Any]:
    return {
        "description": description,
        "model": ProblemDetail,
    }


# Individual response fragments. Compose them per-route.
NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: _pd("Resource not found."),
}

CONFLICT: dict[int | str, dict[str, Any]] = {
    409: _pd("Resource already exists or violates a compat/uniqueness rule."),
}

BAD_REQUEST: dict[int | str, dict[str, Any]] = {
    400: _pd("Malformed request body or invalid multipart payload."),
}

UNAUTHORIZED: dict[int | str, dict[str, Any]] = {
    401: _pd("Missing or invalid authentication (e.g. X-Vault-Token)."),
}

FORBIDDEN: dict[int | str, dict[str, Any]] = {
    403: _pd("Caller lacks the required permission on the resource."),
}

# Phase C: upstream-proxy error branches. Applied to every gateway
# router that fans out to an external system (Alertmanager, Tempo,
# Vault). Documenting them keeps the contract fuzzer happy when the
# router legitimately answers 503 in a stripped test deployment.
SERVICE_UNAVAILABLE: dict[int | str, dict[str, Any]] = {
    503: _pd("Upstream service is not configured on this gateway."),
}

BAD_GATEWAY: dict[int | str, dict[str, Any]] = {
    502: _pd("Upstream service returned an error or is unreachable."),
}

GATEWAY_TIMEOUT: dict[int | str, dict[str, Any]] = {
    504: _pd("Upstream service did not respond in time."),
}


def merge(*fragments: dict[int | str, dict[str, Any]]) -> dict[int | str, dict[str, Any]]:
    """Merge several response fragments into a single ``responses=`` dict."""

    out: dict[int | str, dict[str, Any]] = {}
    for frag in fragments:
        out.update(frag)
    return out


# Convenient composites for the two dominant route shapes on the
# control plane. Every mutating route can 400 on a body FastAPI can't
# parse (raised as `HTTPException(400, "There was an error parsing the
# body")` from `fastapi.routing`), so `BAD_REQUEST` is folded in here
# rather than duplicated per-route.
CREATE_RESPONSES = merge(BAD_REQUEST, CONFLICT)
CREATE_WITH_FK_RESPONSES = merge(BAD_REQUEST, NOT_FOUND, CONFLICT)  # e.g. bindings, secret refs
UPLOAD_RESPONSES = merge(BAD_REQUEST, CONFLICT)

# Phase C composite: any router that talks to an external system.
UPSTREAM_RESPONSES = merge(SERVICE_UNAVAILABLE, BAD_GATEWAY, GATEWAY_TIMEOUT)


# The concrete handler + registration helper live in ``cf_http`` and
# are re-exported above so ``from control_plane_api.http_errors import
# install_problem_detail_handler`` (used throughout the service) keeps
# working without touching every callsite.


__all__ = [
    "BAD_GATEWAY",
    "BAD_REQUEST",
    "CONFLICT",
    "CREATE_RESPONSES",
    "CREATE_WITH_FK_RESPONSES",
    "FORBIDDEN",
    "GATEWAY_TIMEOUT",
    "NOT_FOUND",
    "ProblemDetail",
    "SERVICE_UNAVAILABLE",
    "UNAUTHORIZED",
    "UPLOAD_RESPONSES",
    "UPSTREAM_RESPONSES",
    "http_exception_to_problem_detail",
    "install_problem_detail_handler",
    "merge",
]