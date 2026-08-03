"""FastAPI app factory."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import Any

from cf_auth import TokenVerifier
from cf_telemetry import (
    configure as configure_telemetry,
)
from cf_telemetry import (
    install_asgi_middleware,
    make_metrics_asgi_app,
)
from fastapi import FastAPI

from control_plane_api.artifacts import ArtifactStore, LocalArtifactStore
from control_plane_api.auth import build_verifier as build_token_verifier
from control_plane_api.auth import install_auth_middleware
from control_plane_api.graduation import GraduationStore, InMemoryGraduationStore
from control_plane_api.http_errors import install_problem_detail_handler
from control_plane_api.opa import OPAClient, build_default_client
from control_plane_api.repository import InMemoryRepository, Repository
from control_plane_api.routers import (
    alerts as alerts_router,
)
from control_plane_api.routers import (
    aliases as aliases_router,
)
from control_plane_api.routers import audit as audit_router
from control_plane_api.routers import (
    auth as auth_router,
)
from control_plane_api.routers import (
    connectors as connectors_router,
)
from control_plane_api.routers import (
    dlp_admin as dlp_admin_router,
)
from control_plane_api.routers import (
    graduation as graduation_router,
)
from control_plane_api.routers import (
    ingestion as ingestion_router,
)
from control_plane_api.routers import (
    lineage as lineage_router,
)
from control_plane_api.routers import (
    mcp_admin as mcp_admin_router,
)
from control_plane_api.routers import packages, policies, quotas, rbac, secrets, tenants
from control_plane_api.routers import (
    pat as pat_router,
)
from control_plane_api.routers import (
    pipeline_templates as pipeline_templates_router,
)
from control_plane_api.routers import (
    pipelines as pipelines_router,
)
from control_plane_api.routers import (
    quarantine as quarantine_router,
)
from control_plane_api.routers import (
    residency as residency_router,
)
from control_plane_api.routers import (
    runs as runs_router,
)
from control_plane_api.routers import (
    search as search_router,
)
from control_plane_api.routers import (
    secret_material as secret_material_router,
)
from control_plane_api.routers import (
    secret_rotation as secret_rotation_router,
)
from control_plane_api.routers import (
    settings as settings_router,
)
from control_plane_api.routers import (
    sinks as sinks_router,
)
from control_plane_api.routers import (
    system as system_router,
)
from control_plane_api.routers import (
    templates as templates_router,
)
from control_plane_api.routers import (
    traces as traces_router,
)
from control_plane_api.routers import (
    waves as waves_router,
)
from control_plane_api.routers.alerts import close_alertmanager_client
from control_plane_api.routers.ingestion import close_ingestion_client
from control_plane_api.routers.proxy import (
    build_proxy_clients,
    build_proxy_router,
    close_proxy_clients,
)
from control_plane_api.routers.secret_rotation import close_vault_client
from control_plane_api.routers.traces import close_tempo_client
from control_plane_api.settings import get_settings
from control_plane_api.signing import SignatureMode, SignatureVerifier, build_verifier


def _build_default_repository(database_url: str | None) -> Repository:
    """Choose the repository backend from settings.

    - `database_url is None`  -> `InMemoryRepository` (default; offline-safe).
    - Otherwise               -> `SQLAlchemyRepository` (imports lazily so
      the `[sql]`/`[postgres]` extras are only required when actually used).
    """

    if database_url is None:
        return InMemoryRepository()

    # Imported lazily so the ImportError surfaces at boot with a clear
    # message rather than at module import in the pure in-memory path.
    from control_plane_api.db.repository import SQLAlchemyRepository
    from control_plane_api.db.session import build_engine, build_sessionmaker

    engine = build_engine(database_url)
    sessionmaker = build_sessionmaker(engine)
    return SQLAlchemyRepository(sessionmaker)


# ---------------------------------------------------------------------------
# Phase 15 — durable governance stores
# ---------------------------------------------------------------------------

# The graduation store and ring roster read from the same
# ``CF_CONTROL_DATABASE_URL`` as the repository; there is deliberately
# no separate DSN so operators cannot accidentally point the audit log
# at one database and the graduation state at another.


def _build_default_graduation_store(
    database_url: str | None,
) -> GraduationStore:
    if database_url is None:
        return InMemoryGraduationStore()
    from control_plane_api.db.graduation import SQLAlchemyGraduationStore
    from control_plane_api.db.session import build_engine, build_sessionmaker

    engine = build_engine(database_url)
    sessionmaker = build_sessionmaker(engine)
    return SQLAlchemyGraduationStore(sessionmaker)


def _build_default_ring_roster(database_url: str | None) -> Any:
    """Return the ring roster backend for `database_url`.

    Stored on ``app.state.ring_roster``. The runtime plane reads it at
    dispatch time (Phase 14 wired the model; Phase 15 makes it
    durable). Kept in-memory when no DB is configured so unit tests
    remain hermetic.
    """

    # Local import so the module remains importable in slim deployments
    # that don't consult ring semantics.
    from control_plane_api.rings import InMemoryRingRoster

    if database_url is None:
        return InMemoryRingRoster()
    from control_plane_api.db.graduation import SQLAlchemyRingRoster
    from control_plane_api.db.session import build_engine, build_sessionmaker

    engine = build_engine(database_url)
    sessionmaker = build_sessionmaker(engine)
    return SQLAlchemyRingRoster(sessionmaker)


def _build_runtime_dispatchers(app: FastAPI, settings: Any) -> tuple[Any, Any]:
    """``(scheduled-run dispatcher, write dispatcher)``, or ``(None, None)``.

    Both reach the runtime plane the same way — ``POST
    /v1/connections/{name}/actions/{capability}`` on northbound-rest — and
    differ only in what supplies the arguments, so they share one client and
    one credential rather than opening two connection pools to the same host.

    The ``:run`` route reaches that endpoint by forwarding the caller's own
    ``Authorization`` header. A *scheduled* run and a *pipeline write* have no
    caller, so they need their own credential — the same problem the ingestion
    worker solves with a long-lived platform-admin PAT
    (``CF_INGEST_CONTROL_TOKEN``), and solved the same way here so there is
    one story for machine callers. Unset means the call goes out
    unauthenticated, which is what the permissive local stack expects.

    ``(None, None)`` when no runtime URL is configured, in which case a
    scheduled run is still recorded — it simply never completes, exactly as a
    manual run does with northbound-rest absent — and a write sink reports a
    clean failure instead of pretending to have written.
    """

    app.state.pipeline_dispatch_client = None
    if not settings.northbound_rest_url:
        return None, None

    import httpx

    client = httpx.AsyncClient(
        base_url=settings.northbound_rest_url.rstrip("/"),
        timeout=httpx.Timeout(10.0, connect=3.0),
    )
    app.state.pipeline_dispatch_client = client
    token = settings.pipeline_runtime_token

    async def _post_action(
        connection: str, capability: str, payload: dict[str, Any], key: str
    ) -> str | None:
        headers = {
            "x-cf-forwarded-by": "control-plane-api",
            # The runtime plane keys idempotency off this, so a retried tick
            # or a re-delivered run cannot double-dispatch the same work.
            "Idempotency-Key": key,
        }
        if token:
            headers["authorization"] = f"Bearer {token}"
        resp = await client.post(
            f"/v1/connections/{connection}/actions/{capability}",
            json={"input": payload},
            headers=headers,
        )
        if resp.status_code >= HTTPStatus.BAD_REQUEST:
            raise RuntimeError(
                f"northbound-rest returned {resp.status_code}: {resp.text[:200]}"
            )
        body = resp.json() if resp.content else {}
        return body.get("run_id") if isinstance(body, dict) else None

    async def _dispatch_run(pipeline: Any, instance: Any, run: Any) -> str | None:
        return await _post_action(instance.name, run.capability, run.input, run.id)

    return _dispatch_run, _post_action


def _build_write_deliverer(app: FastAPI, settings: Any, write_dispatch: Any) -> Any:
    """The ``connection.write`` sink runtime (P4), or ``None``.

    ``None`` when the runtime plane is unreachable, which leaves the sink type
    resolving to a ``skipped`` outcome — the same honest report the registry's
    still-unwired types give — rather than a pipeline that looks armed but
    cannot write.
    """

    if write_dispatch is None:
        return None

    from control_plane_api.pipeline_approvals import build_approval_gateway
    from control_plane_api.pipeline_write import ConnectionWriteDeliverer

    gate = build_approval_gateway(app, settings)
    # Kept on app state so the reconciler shares this gateway (one client, one
    # credential) instead of opening a second connection to the same service.
    app.state.pipeline_approval_gate = gate
    deliverer = ConnectionWriteDeliverer(
        repository=app.state.repository,
        dispatch=write_dispatch,
        max_writes=settings.pipeline_max_writes,
        poll_timeout=settings.pipeline_write_timeout_seconds,
        approvals=gate,
        always_require_approval=settings.pipeline_require_approval_for_writes,
    )
    logging.getLogger(__name__).info(
        "connection.write sink enabled (max_writes=%d, approvals=%s)",
        settings.pipeline_max_writes,
        "on" if gate is not None else "off",
    )
    return deliverer


async def _start_approval_reconciler(app: FastAPI, settings: Any) -> None:
    """Start the P4 loop that resumes writes parked on a human approval.

    Only when the gate exists: with no approvals service nothing can ever be
    parked, so there would be nothing to reconcile. Best-effort — a pipeline
    that cannot resume must not stop the API from serving.
    """

    app.state.pipeline_approval_reconciler = None
    gate = getattr(app.state, "pipeline_approval_gate", None)
    if gate is None or app.state.sink_resolver is None:
        return

    from control_plane_api.pipeline_approvals import PipelineApprovalReconciler

    reconciler = PipelineApprovalReconciler(
        repository=app.state.repository,
        gateway=gate.gateway,
        sink_resolver=app.state.sink_resolver,
        tick_seconds=settings.pipeline_approval_tick_seconds,
    )
    app.state.pipeline_approval_reconciler = reconciler
    try:
        await reconciler.start()
    except Exception:  # pragma: no cover - never block boot
        logging.getLogger(__name__).exception(
            "failed to start pipeline approval reconciler; approved writes "
            "will not resume until restart"
        )


async def _start_stall_reconciler(app: FastAPI, settings: Any) -> None:
    """Start the loop that recovers pipeline runs stranded at ``running``.

    Needs only a sink resolver: the whole point is to finish a fan-out that
    something interrupted, so if no sink can be resolved there is nothing to
    finish. Opt-out via ``CF_CONTROL_PIPELINE_STALL_RECONCILE_ENABLED=false``
    for the case where an operator wants stalled runs left exactly as they are
    for inspection. Best-effort: a reconciler that will not start must not stop
    the API from serving.
    """

    app.state.pipeline_stall_reconciler = None
    if app.state.sink_resolver is None:
        return
    if not getattr(settings, "pipeline_stall_reconcile_enabled", True):
        logging.getLogger(__name__).warning(
            "pipeline stall reconciler disabled; runs interrupted mid-fan-out "
            "will stay at 'running' until re-driven by hand"
        )
        return

    from control_plane_api.pipeline_stalls import PipelineStallReconciler

    reconciler = PipelineStallReconciler(
        repository=app.state.repository,
        sink_resolver=app.state.sink_resolver,
        tick_seconds=settings.pipeline_stall_tick_seconds,
        grace_seconds=settings.pipeline_stall_grace_seconds,
        dispatch_deadline_seconds=settings.pipeline_stall_dispatch_deadline_seconds,
        max_attempts=settings.pipeline_stall_max_attempts,
    )
    app.state.pipeline_stall_reconciler = reconciler
    try:
        await reconciler.start()
    except Exception:  # pragma: no cover - never block boot
        logging.getLogger(__name__).exception(
            "failed to start pipeline stall reconciler; interrupted fan-outs "
            "will not be recovered until restart"
        )


async def _seed_mcp_server(app: FastAPI, settings: Any) -> None:
    """Register the configured platform MCP server at startup (idempotent).

    Reads ``CF_CONTROL_MCP_SEED_SERVER_*``. When a name is configured it
    ensures a single :class:`McpServerRecord` exists in the app-scoped
    in-memory registry so the console's MCP page (and live ``tools/list``
    discovery via ``base_url``) survive a restart. A no-op when the name
    is empty. Never raises — a seed failure must not block boot.
    """

    name = getattr(settings, "mcp_seed_server_name", "") or ""
    if not name:
        return
    try:
        from control_plane_api.routers.mcp_admin import (
            McpServerRecord,
            McpServerStore,
        )

        store = getattr(app.state, "mcp_server_store", None)
        if store is None:
            store = McpServerStore()
            app.state.mcp_server_store = store
        if await store.get_by_name(name) is not None:
            return
        await store.register(
            McpServerRecord(
                name=name,
                display_name=settings.mcp_seed_server_display_name or name,
                description=settings.mcp_seed_server_description,
                base_url=settings.mcp_seed_server_url,
                tools=tuple(settings.mcp_seed_server_tools_list),
            )
        )
    except Exception:  # pragma: no cover - defensive; boot must not fail
        logging.getLogger(__name__).exception(
            "failed to auto-seed MCP server %r", name
        )


def create_app(
    *,
    repository: Repository | None = None,
    opa_client: OPAClient | None = None,
    artifact_store: ArtifactStore | None = None,
    signature_verifier: SignatureVerifier | None = None,
    policy_engine: Any = None,
    event_bus: Any = None,
    quota_registry: Any = None,
    graduation_store: GraduationStore | None = None,
    ring_roster: Any = None,
    token_verifier: TokenVerifier | None = None,
    ) -> FastAPI:
    """Build a fresh FastAPI app.

    Both dependencies default to offline-friendly implementations
    (`InMemoryRepository` + `AllowAllOPAClient`) unless
    `CF_CONTROL_DATABASE_URL` is set, in which case a SQLAlchemy-backed
    repository is used. Tests and production code override them by
    passing concrete instances.
    """

    settings = get_settings()

    configure_telemetry(settings.service_name)

    # Phase 1 auth: build the token verifier once. Dev mode yields an
    # ``AllowAllVerifier`` (permissive; today's header-less callers keep
    # working); keycloak mode yields a JWKS-backed OIDC verifier. Tests
    # inject a fake via ``token_verifier=``.
    verifier = token_verifier or build_token_verifier(settings)

    @asynccontextmanager
    async def _lifespan(app: FastAPI):  # pragma: no cover - shutdown hook
        """Own the long-lived per-satellite ``httpx.AsyncClient``s.

        Startup wires them from settings (see below); shutdown closes
        them cleanly so httpx doesn't emit "unclosed client" warnings
        under pytest.

        Also owns the optional run-results Kafka consumer (#1b): when a
        broker + connectors are configured it bridges ``cf.results.*``
        completions back into the runs table so console-triggered runs
        leave ``pending``. Best-effort — a broker outage never blocks
        startup (the consumer self-retries) or shutdown.
        """
        from control_plane_api.run_results_consumer import RunResultsConsumer

        # Pipeline plane P2: resolve the sink types whose runtime exists, so
        # a completed pipeline source run can be fanned out to them. Owns
        # its own client (the satellite clients are per-proxy-route and are
        # not addressable by a sink), closed below. Left as the ``None``
        # declared in ``create_app`` when no receiver is configured, which
        # makes the fan-out a no-op rather than a hard failure.
        #
        # P4 adds the ``connection.write`` lane, which needs the runtime
        # dispatcher — so the dispatchers are built first and the scheduled-run
        # one is handed to the P3 trigger below, keeping a single client for
        # both.
        run_dispatch, write_dispatch = _build_runtime_dispatchers(app, settings)

        import httpx

        from control_plane_api.pipeline_deliverers import build_resolver

        app.state.sink_client = httpx.AsyncClient()
        app.state.sink_resolver = build_resolver(
            memory_sink_url=settings.memory_sink_url,
            memory_sink_secret=settings.memory_sink_secret,
            client=app.state.sink_client,
            write_deliverer=_build_write_deliverer(app, settings, write_dispatch),
        )

        results_consumer = RunResultsConsumer(
            repository=app.state.repository,
            bootstrap_servers=settings.kafka_bootstrap_servers,
            group_id=settings.kafka_group_id,
            connectors=settings.kafka_connectors_list,
            lineage_collector=app.state.lineage_collector,
            sink_resolver=app.state.sink_resolver,
        )
        app.state.run_results_consumer = results_consumer
        try:
            await results_consumer.start()
        except Exception:  # pragma: no cover - never block boot on the bus
            logging.getLogger(__name__).exception(
                "failed to start run-results consumer; runs will stay pending"
            )

        # Pipeline plane P3: the two automatic triggers. Both are best-effort —
        # a pipeline that cannot fire must not stop the API from serving.
        app.state.pipeline_schedule_trigger = None
        app.state.pipeline_event_trigger = None
        if settings.pipeline_triggers_enabled:
            from control_plane_api.pipeline_triggers import (
                PipelineEventTrigger,
                PipelineScheduleTrigger,
            )

            schedule_trigger = PipelineScheduleTrigger(
                repository=app.state.repository,
                dispatcher=run_dispatch,
                sink_resolver=app.state.sink_resolver,
                tick_seconds=settings.pipeline_tick_seconds,
            )
            event_trigger = PipelineEventTrigger(
                repository=app.state.repository,
                bootstrap_servers=settings.kafka_bootstrap_servers,
                group_id=settings.pipeline_events_group_id,
                sink_resolver=app.state.sink_resolver,
            )
            app.state.pipeline_schedule_trigger = schedule_trigger
            app.state.pipeline_event_trigger = event_trigger
            for trigger, label in (
                (schedule_trigger, "schedule"),
                (event_trigger, "event"),
            ):
                try:
                    await trigger.start()
                except Exception:  # pragma: no cover - never block boot
                    logging.getLogger(__name__).exception(
                        "failed to start pipeline %s trigger", label
                    )

        await _start_approval_reconciler(app, settings)
        await _start_stall_reconciler(app, settings)

        # Auto-seed the platform's own MCP server so it survives restarts.
        # The console MCP registry is in-process (routers/mcp_admin.py), so
        # without this the ``northbound-mcp`` gateway (and its tools) would
        # vanish on every restart until a manual re-registration. Idempotent
        # and best-effort — never blocks boot.
        await _seed_mcp_server(app, settings)
        # Phase 2 RBAC: ensure the default role set exists so keycloak-mode
        # deployments can bind principals to roles out of the box. No-op in
        # dev mode (see authz.seed_default_roles). Best-effort — never
        # blocks boot.
        try:
            from control_plane_api.authz import seed_default_roles

            await seed_default_roles(app.state.repository)
        except Exception:  # pragma: no cover - defensive; boot must not fail
            logging.getLogger(__name__).exception("failed to seed default roles")
        try:
            yield
        finally:
            await results_consumer.stop()
            for trigger in (
                app.state.pipeline_schedule_trigger,
                app.state.pipeline_event_trigger,
            ):
                if trigger is not None:
                    await trigger.stop()
            for reconciler in (
                app.state.pipeline_approval_reconciler,
                app.state.pipeline_stall_reconciler,
            ):
                if reconciler is not None:
                    await reconciler.stop()
            if app.state.pipeline_dispatch_client is not None:
                await app.state.pipeline_dispatch_client.aclose()
            if app.state.approvals_gate_client is not None:
                await app.state.approvals_gate_client.aclose()
            if app.state.sink_client is not None:
                await app.state.sink_client.aclose()
            await close_proxy_clients(app)
            # Phase C: close lazily-built upstream clients (Alertmanager,
            # Tempo, Vault) so httpx doesn't emit "unclosed client"
            # warnings under pytest.
            await close_alertmanager_client(app)
            await close_tempo_client(app)
            await close_ingestion_client(app)
            await close_vault_client(app)

    app = FastAPI(
        title="Connector Framework — Control Plane API",
        version="0.1.0",
        summary=(
            "Governance backbone: package registry, RBAC, secrets-refs, "
            "and policy evaluation."
        ),
        lifespan=_lifespan,
    )

    # Phase 1 auth: verify the inbound token and stash the resolved
    # principal on ``request.state`` for every ``/v1/*`` request. Added
    # BEFORE the CORS middleware so CORS wraps it (CORS stays outermost),
    # keeping preflight + error responses browser-friendly. Public paths
    # and OPTIONS preflight are skipped inside the middleware.
    app.state.verifier = verifier
    install_auth_middleware(app, settings=settings, verifier=verifier)

    # Install CORS middleware BEFORE any router or ASGI middleware so
    # the browser preflight (OPTIONS) short-circuits with the right
    # ``Access-Control-Allow-*`` headers. Only mounted when the operator
    # actually configured a list of allowed origins — same-origin
    # deployments (SPA served from the API host:port) opt out by
    # leaving ``CF_CONTROL_CORS_ALLOW_ORIGINS`` empty.
    origins = settings.cors_allow_origins_list
    if origins:
        from fastapi.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["X-Request-Id"],
        )

    app.state.repository = repository or _build_default_repository(settings.database_url)
    app.state.opa_client = opa_client or build_default_client(settings.opa_url)
    app.state.artifact_store = artifact_store or LocalArtifactStore(settings.artifact_dir)

    # cf-policy engine (deny-by-default). Kept process-local; a
    # persistent BundleStore can be swapped in via a `policy_engine`
    # kwarg once we add one.
    from cf_policy import InMemoryBundleStore, PolicyEngine

    app.state.policy_engine = policy_engine or PolicyEngine(InMemoryBundleStore())
    # Per-tenant quota registry (Phase 5.2). Shared with the scheduler in
    # single-process deployments; multi-node fleets swap in a persistent
    # implementation. Import lazily so a tree without the scheduler on the
    # PYTHONPATH keeps working (only endpoints that need it will fail).
    from scheduler import InMemoryQuotaRegistry

    app.state.quota_registry = quota_registry or InMemoryQuotaRegistry()
    # Optional audit fan-out bus. When left as `None` the audit helper
    # simply skips the fan-out step — offline tests don't need a bus.
    app.state.event_bus = event_bus
    # Narrow the untyped `str` from settings to the Literal the verifier expects,
    # falling back to "permissive" if the env value is unknown.
    mode: SignatureMode = (
        settings.signature_mode  # type: ignore[assignment]
        if settings.signature_mode in ("permissive", "strict", "verify")
        else "permissive"
    )
    app.state.signature_verifier = signature_verifier or build_verifier(mode)
    # Phase 14: wave-graduation store. Records live in-memory by
    # default; Phase 15 swaps in a Postgres-backed store when the
    # control plane is booted with ``CF_CONTROL_DATABASE_URL`` set,
    # so graduation state survives a pod restart.
    app.state.graduation_store = graduation_store or _build_default_graduation_store(
        settings.database_url
    )
    # Phase 15: ring roster. Same DSN as the graduation store; same
    # in-memory fallback pattern for offline tests.
    app.state.ring_roster = ring_roster or _build_default_ring_roster(
        settings.database_url
    )
    # Shared in-process lineage collector. The lineage router reads it, the
    # ``:execute`` path emits START events into it, and the run-results
    # consumer emits COMPLETE events — all keyed by the *console* run id so
    # ``GET /v1/lineage/run/{id}`` resolves for console-triggered runs.
    # (The runtime plane emits no OpenLineage events yet; this gives the
    # console's per-run lineage tab real, if coarse, data.)
    app.state.lineage_collector = lineage_router.LineageCollector()
    # Pipeline-plane sink resolver (P2). Replaced in the lifespan when a
    # memory-sink receiver is configured; declared here so the attribute
    # always exists for the ``PATCH /v1/runs/{id}`` fan-out hook, including
    # under a test client that never runs the lifespan.
    app.state.sink_resolver = None
    app.state.sink_client = None
    # P4 attributes, declared here for the same reason: a test client that
    # never runs the lifespan must still be able to read them on shutdown.
    app.state.pipeline_approval_gate = None
    app.state.pipeline_approval_reconciler = None
    app.state.pipeline_stall_reconciler = None
    app.state.approvals_gate_client = None

    @app.get("/healthz", tags=["meta"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": settings.service_name}

    @app.get("/readyz", tags=["meta"])
    async def readyz() -> dict[str, Any]:
        """Readiness probe.

        Cheap smoke-checks against dependencies the app needs to serve
        traffic. Currently: repository responds to `list_tenants` (which
        forces a real query on the SQL backend).
        """

        checks: dict[str, str] = {}
        try:
            await app.state.repository.list_tenants()
            checks["repository"] = "ok"
        except Exception as e:  # pragma: no cover - surfaced in production
            checks["repository"] = f"error: {e!r}"
        overall = "ok" if all(v == "ok" for v in checks.values()) else "degraded"
        return {"status": overall, "checks": checks}

    app.include_router(tenants.router)
    app.include_router(rbac.router)
    app.include_router(packages.router)
    app.include_router(secrets.router)
    app.include_router(policies.router)
    app.include_router(quotas.router)
    app.include_router(audit_router.router)
    app.include_router(graduation_router.router)

    # Phase A of the console-gateway plan (docs/web-console/web-console-api-plan.md):
    # console-friendly path aliases + template catalogue live locally,
    # everything else fans out to satellites through the proxy router.
    # Local routers register FIRST so a local path always wins over a
    # proxy catch-all on collision.
    app.include_router(aliases_router.router)
    app.include_router(templates_router.router)
    app.include_router(sinks_router.router)
    app.include_router(pipeline_templates_router.router)
    app.include_router(pipelines_router.router)
    # Phase B: connector instances + runs + waves + system + PATs.
    # Registered BEFORE the proxy so ``/v1/connectors/*`` etc. never
    # get shadowed by a satellite catch-all.
    app.include_router(connectors_router.router)
    app.include_router(runs_router.router)
    app.include_router(waves_router.router)
    app.include_router(system_router.router)
    app.include_router(pat_router.router)
    # Phase 4: OIDC token-exchange broker. Public (runs before a session
    # exists); see control_plane_api.auth._PUBLIC_PATHS.
    app.include_router(auth_router.router)
    # Phase C: alerts / traces / secret rotation view. Registered
    # BEFORE the proxy so the local, projected shapes win over any
    # future catch-all mounted at these prefixes.
    app.include_router(alerts_router.router)
    app.include_router(ingestion_router.router)
    app.include_router(traces_router.router)
    app.include_router(secret_rotation_router.router)
    # Write-through credential storage for the create-connection wizard.
    # Shares the Vault client (and its shutdown path) with the rotation
    # router above; values are never persisted by the control plane.
    app.include_router(secret_material_router.router)
    # Phase C slice 2: MCP admin, platform settings, cross-index search.
    app.include_router(mcp_admin_router.router)
    app.include_router(settings_router.router)
    app.include_router(search_router.router)
    # Phase C slice 3: DLP profile CRUD + findings feed. Registered
    # before the proxy so ``/v1/dlp/policies`` / ``/v1/dlp/findings``
    # win over any ``/v1/dlp/*`` proxy row (only ``/v1/dlp/scan`` is
    # proxied today, but leaving the ordering explicit is safer).
    app.include_router(dlp_admin_router.router)
    # Phase D: residency overrides, dataset lineage, and quarantine
    # bucket. All three own console-editable state that the runtime
    # plane reads back at dispatch/scan time via a Phase-D dispatch
    # hook. Registered before the proxy so ``/v1/residency/*``,
    # ``/v1/lineage/*``, and ``/v1/quarantine/*`` are never shadowed.
    app.include_router(residency_router.router)
    app.include_router(lineage_router.router)
    app.include_router(quarantine_router.router)
    app.include_router(build_proxy_router())

    # Long-lived per-satellite ``httpx.AsyncClient``s. Created on demand
    # from settings so a test that boots ``create_app()`` without any
    # proxy URL sees an empty dict and every proxy route serves 503.
    app.state.proxy_clients = build_proxy_clients(settings)

    # Convert HTTPException -> ProblemDetail on the wire so every non-2xx
    # response matches the schema we publish in OpenAPI. Installed after
    # routers for parity with typical FastAPI wiring order.
    install_problem_detail_handler(app)

    install_asgi_middleware(app, service_name=settings.service_name)
    metrics_app = make_metrics_asgi_app()
    if metrics_app is not None:  # pragma: no cover - only when prom is installed
        app.mount("/metrics", metrics_app)

    return app