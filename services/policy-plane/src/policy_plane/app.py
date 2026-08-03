"""Policy plane FastAPI app factory."""

from __future__ import annotations

from cf_authz import (
    AuthorizationModel,
    FGAClient,
    InMemoryFGAClient,
    parse_fga_model,
)
from cf_policy import (
    InMemoryBundleStore,
    PolicyEngine,
    load_bundles_from_dir,
)
from cf_http import install_problem_detail_handler
from cf_telemetry import configure, install_asgi_middleware
from fastapi import FastAPI

from policy_plane.routers import router
from policy_plane.settings import Settings


async def _build_default_engine(settings: Settings) -> PolicyEngine:
    """Assemble a `PolicyEngine` and seed it from `settings.opa_bundles_dir`.

    When the setting isn't set we still return a working engine — it
    will just deny by default until a bundle is uploaded via
    `cf policy sync` or the (future) admin route.
    """
    store = InMemoryBundleStore()
    engine = PolicyEngine(store)
    if settings.opa_bundles_dir is not None:
        for bundle in load_bundles_from_dir(settings.opa_bundles_dir):
            await store.put(bundle)
            await engine.compile_bundle(bundle)
    return engine


def _build_default_fga_client(settings: Settings) -> FGAClient:
    """Return an in-memory client seeded from the reference `.fga` model.

    Live OpenFGA is opt-in via `POLICY_PLANE_OPENFGA_API_URL`; when it's
    set we delegate to `cf_authz.build_http_client` (which lazily imports
    httpx). In-memory is used for tests and local dev.
    """
    if settings.openfga_api_url is not None:
        from cf_authz import build_http_client  # noqa: PLC0415 — deferred httpx import

        if not settings.openfga_store_id:
            raise ValueError(
                "POLICY_PLANE_OPENFGA_STORE_ID is required when OPENFGA_API_URL is set"
            )
        return build_http_client(
            api_url=settings.openfga_api_url,
            store_id=settings.openfga_store_id,
            model_id=settings.openfga_model_id,
        )

    model: AuthorizationModel
    if settings.fga_model_path is not None:
        model = parse_fga_model(settings.fga_model_path.read_text(encoding="utf-8"))
    else:
        model = _default_model()
    return InMemoryFGAClient(model)


def _default_model() -> AuthorizationModel:
    """The reference model, used when no `.fga` file is configured."""
    return parse_fga_model(
        """
model
  schema 1.1

type caller

type tenant
  relations
    define member: [caller]

type connector
  relations
    define tenant: [tenant]
    define can_read: member from tenant

type tool
  relations
    define connector: [connector]
    define can_invoke: [caller, tenant#member] or can_read from connector
"""
    )


def create_app(
    settings: Settings | None = None,
    *,
    engine: PolicyEngine | None = None,
    fga_client: FGAClient | None = None,
) -> FastAPI:
    """Build the policy plane app.

    Callers (tests, embedding runtimes) may pass a prebuilt `engine`
    and/or `fga_client` — when both are supplied, `settings` is only
    used for observability configuration.
    """
    resolved_settings = settings or Settings()

    configure(service_name="policy-plane")
    app = FastAPI(
        title="policy-plane",
        description=(
            "Phase 9 policy plane: OpenFGA-compatible /v1/authz/check + "
            "cf-policy /v1/policy/evaluate."
        ),
        version="0.1.0",
    )
    install_asgi_middleware(app, service_name="policy-plane")

    # When the caller supplied both dependencies we can install them
    # right now; otherwise we defer to a startup handler so the disk
    # I/O for bundle loading happens once per process, not per import.
    if engine is not None and fga_client is not None:
        app.state.policy_engine = engine
        app.state.fga_client = fga_client
    else:
        @app.on_event("startup")
        async def _startup() -> None:  # pragma: no cover - trivial glue
            app.state.policy_engine = engine or await _build_default_engine(
                resolved_settings
            )
            app.state.fga_client = fga_client or _build_default_fga_client(
                resolved_settings
            )

    app.include_router(router)

    # Uniform ProblemDetail on every 4xx/5xx.
    install_problem_detail_handler(app)

    return app


__all__ = ["create_app"]