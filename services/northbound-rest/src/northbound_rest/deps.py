"""FastAPI dependencies for northbound-rest."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, Request

from northbound_rest.dispatcher import Dispatcher, MutableConnectionResolver
from northbound_rest.registry import RunRegistry


def get_dispatcher(request: Request) -> Dispatcher:
    dispatcher: Dispatcher = request.app.state.dispatcher
    return dispatcher


def get_registry(request: Request) -> RunRegistry:
    registry: RunRegistry = request.app.state.registry
    return registry


def get_resolver(request: Request) -> MutableConnectionResolver:
    resolver: MutableConnectionResolver = request.app.state.resolver
    return resolver


def caller_identity(
    x_cf_principal: Annotated[str | None, Header(alias="X-CF-Principal")] = None,
) -> str:
    """Trust the upstream SPIFFE-terminating gateway (same as control-plane)."""
    return x_cf_principal or "anonymous"


def idempotency_key(
    idempotency_key_header: Annotated[
        str | None, Header(alias="Idempotency-Key", max_length=256)
    ] = None,
) -> str | None:
    """Return the ``Idempotency-Key`` header if present.

    We accept ``None`` here so the router can raise a well-shaped
    ``ProblemDetail`` when it's missing — FastAPI's default 422 body
    for a missing required header is not RFC 7807.
    """
    return idempotency_key_header


DispatcherDep = Annotated[Dispatcher, Depends(get_dispatcher)]
RegistryDep = Annotated[RunRegistry, Depends(get_registry)]
ResolverDep = Annotated[MutableConnectionResolver, Depends(get_resolver)]
IdentityDep = Annotated[str, Depends(caller_identity)]
IdempotencyDep = Annotated[str | None, Depends(idempotency_key)]
