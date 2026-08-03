"""FastAPI dependencies (identity, repository, OPA client).

The `Repository` is bound once per-app in `app.state` and injected into
every request; tests build the app with a fresh `InMemoryRepository`
per test.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

from cf_auth import VerifiedPrincipal
from fastapi import Depends, Header, Request

if TYPE_CHECKING:  # pragma: no cover - typing only
    from cf_policy import PolicyEngine

from control_plane_api.artifacts import ArtifactStore
from control_plane_api.graduation import GraduationStore
from control_plane_api.opa import OPAClient
from control_plane_api.repository import Repository
from control_plane_api.signing import SignatureVerifier


def get_repository(request: Request) -> Repository:
    repo: Repository = request.app.state.repository
    return repo


def get_opa_client(request: Request) -> OPAClient:
    client: OPAClient = request.app.state.opa_client
    return client


def get_policy_engine(request: Request) -> "PolicyEngine":
    """Return the app-scoped `PolicyEngine`.

    The engine and its `BundleStore` are owned by `create_app`; we
    import `cf_policy` here (module top under `TYPE_CHECKING`) so a
    caller that never uses this dep doesn't pay the import cost.
    """

    engine: "PolicyEngine" = request.app.state.policy_engine
    return engine


def get_artifact_store(request: Request) -> ArtifactStore:
    store: ArtifactStore = request.app.state.artifact_store
    return store


def get_quota_registry(request: Request) -> Any:
    """Return the app-scoped ``QuotaRegistry``.

    Kept as ``Any`` at runtime so the control-plane package doesn't
    import ``scheduler`` transitively (the import happens once inside
    ``create_app``). The router below narrows the type in-scope.
    """

    registry: Any = request.app.state.quota_registry
    return registry


def get_signature_verifier(request: Request) -> SignatureVerifier:
    verifier: SignatureVerifier = request.app.state.signature_verifier
    return verifier


def get_graduation_store(request: Request) -> GraduationStore:
    store: GraduationStore = request.app.state.graduation_store
    return store


def get_principal(request: Request) -> VerifiedPrincipal | None:
    """Return the verified principal stashed by the auth middleware.

    ``None`` only on paths the middleware skips (public probes); every
    ``/v1/*`` route runs behind the middleware, so handlers that require
    a principal can treat ``None`` as an internal error.
    """

    return getattr(request.state, "principal", None)


def get_tenant(request: Request) -> str | None:
    """Return the caller's tenant from the verified principal, if any."""

    principal = get_principal(request)
    return principal.tenant if principal is not None else None


def caller_identity(
    request: Request,
    x_cf_principal: Annotated[str | None, Header(alias="X-CF-Principal")] = None,
) -> str:
    """Extract the caller's identity for audit/actor fields.

    Prefers the *verified* principal resolved by the auth middleware
    (`request.state.principal`, Phase 1) over the raw ``X-CF-Principal``
    header, so the recorded actor cannot be spoofed once ``auth_mode`` is
    ``keycloak``. Falls back to the header (then ``anonymous``) on the
    rare paths the middleware skips.
    """

    principal = get_principal(request)
    if principal is not None:
        return principal.subject
    return x_cf_principal or "anonymous"


RepoDep = Annotated[Repository, Depends(get_repository)]
IdentityDep = Annotated[str, Depends(caller_identity)]
PrincipalDep = Annotated[VerifiedPrincipal | None, Depends(get_principal)]
TenantDep = Annotated[str | None, Depends(get_tenant)]
OPADep = Annotated[OPAClient, Depends(get_opa_client)]
ArtifactDep = Annotated[ArtifactStore, Depends(get_artifact_store)]
QuotaRegistryDep = Annotated[Any, Depends(get_quota_registry)]
VerifierDep = Annotated[SignatureVerifier, Depends(get_signature_verifier)]
GraduationStoreDep = Annotated[GraduationStore, Depends(get_graduation_store)]

# Kept as `Any` at runtime so this module has no runtime dep on
# `cf_policy`; the `TYPE_CHECKING` import above still gives mypy the
# real type via the forward-ref in `get_policy_engine`.
PolicyEngineDep = Annotated[Any, Depends(get_policy_engine)]
