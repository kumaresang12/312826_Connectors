"""FastAPI admin surface for the approvals service.

Endpoints
---------

* ``GET  /v1/approvals/health``               readiness + channel roll-call
* ``POST /v1/approvals``                      create a pending approval and
                                              try every configured channel
                                              in order until one delivers
* ``GET  /v1/approvals/{request_id}``         current state
* ``GET  /v1/approvals/{request_id}/decision`` recorded decision or 404
* ``POST /v1/approvals/{request_id}/decision`` record grant/deny; emits
                                              ``approval.granted`` or
                                              ``approval.denied`` on the bus
* ``POST /v1/approvals/_sweep``               sweep expired pending rows

The service holds:

- an :class:`ApprovalStore` (in-memory by default)
- a *chain* of :class:`ApprovalChannel` adapters (best-effort delivery
  in order; the first success wins, all-fail marks the request
  ``CHANNEL_FAILED`` which the worker treats as a deny)
- an :class:`ApprovalTokenSigner` used only on grant
- an :class:`ApprovalPublisher` for the bus events

Nothing in this module talks to a wire directly. All I/O happens
through the DI'd store / channels / bus, so tests substitute
:class:`InMemoryBus` and :class:`StdoutApprovalChannel` without
patches.
"""

from __future__ import annotations

import secrets as py_secrets
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from cf_approvals import (
    ApprovalAlreadyDecidedError,
    ApprovalAuditEvent,
    ApprovalChannel,
    ApprovalDecision,
    ApprovalNotFoundError,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
    ApprovalStore,
    ApprovalToken,
    ApprovalTokenSigner,
    AuditSink,
    InMemoryApprovalStore,
    NullAuditSink,
    StdoutApprovalChannel,
    generate_nonce,
)
from cf_bus import Bus, InMemoryBus
from cf_http import install_problem_detail_handler
from cf_telemetry import (
    configure as configure_telemetry,
    install_asgi_middleware,
    make_metrics_asgi_app,
)
from fastapi import Depends, FastAPI, HTTPException, Request, status

from approvals.auth import assert_may_decide, build_verifier, resolve_approver
from approvals.models import (
    ApprovalCreated,
    ApprovalView,
    CreateApprovalBody,
    DecisionBody,
    DecisionView,
    HealthResponse,
    SweepResponse,
)
from approvals.publisher import ApprovalPublisher
from approvals.settings import Settings


def _signer_from_settings(settings: Settings) -> ApprovalTokenSigner:
    """Build an :class:`ApprovalTokenSigner` from hex-encoded env keys."""
    keys: dict[str, bytes] = {}
    for kid, hex_secret in settings.signing_keys_hex.items():
        try:
            raw = bytes.fromhex(hex_secret)
        except ValueError as exc:
            raise ValueError(
                f"signing_keys_hex[{kid!r}] is not valid hex"
            ) from exc
        keys[kid] = raw
    return ApprovalTokenSigner(keys=keys, active_key_id=settings.signing_active_kid)


def _generate_request_id() -> str:
    """URL-safe 128-bit id; matches Phase 3 webhook subscription ids."""
    return py_secrets.token_urlsafe(16)


async def _decisions_for(
    store: ApprovalStore, request_ids: Sequence[str]
) -> Mapping[str, ApprovalDecision]:
    """Decisions for a page of requests, keyed by request id.

    Prefers the store's bulk ``get_decisions``; falls back to per-id reads for
    a backend predating it, since ``get_decisions`` is optional on the Protocol
    exactly like ``list``. The fallback is the N+1 the bulk method exists to
    avoid, so it is a compatibility shim and not a path to build on.
    """

    bulk = getattr(store, "get_decisions", None)
    if bulk is not None:
        return await bulk(request_ids)
    found: dict[str, ApprovalDecision] = {}
    for rid in request_ids:
        decision = await store.get_decision(rid)
        if decision is not None:
            found[rid] = decision
    return found


def create_app(
    *,
    settings: Settings | None = None,
    store: ApprovalStore | None = None,
    channels: tuple[ApprovalChannel, ...] | None = None,
    bus: Bus | None = None,
    signer: ApprovalTokenSigner | None = None,
    publisher: ApprovalPublisher | None = None,
    audit_sink: AuditSink | None = None,
    verifier: object | None = None,
) -> FastAPI:
    """Build the approvals ASGI app.

    Every collaborator is DI'd so a test can substitute fakes without
    reaching into module state. Defaults compose an entirely in-memory
    stack that runs standalone.
    """
    settings = settings if settings is not None else Settings()
    engine = None
    if store is None:
        if settings.database_url:
            # Lazy import: the SQL store (and its driver) is an optional
            # extra living in cf-approvals. Only reach for it when a URL
            # is configured so the in-memory path stays wire-free.
            from cf_approvals.db.store import build_sql_store

            store, engine = build_sql_store(settings.database_url)
        else:
            store = InMemoryApprovalStore()
    channels_chain: tuple[ApprovalChannel, ...] = (
        channels if channels is not None else (StdoutApprovalChannel(),)
    )
    bus = bus if bus is not None else InMemoryBus()
    signer = signer if signer is not None else _signer_from_settings(settings)
    publisher = (
        publisher
        if publisher is not None
        else ApprovalPublisher(bus=bus, subject_prefix=settings.bus_subject_prefix)
    )
    audit_sink = audit_sink if audit_sink is not None else NullAuditSink()
    # P4: who may record a decision. ``None`` in dev mode, where the endpoint
    # stays unauthenticated (and says so, loudly, at boot).
    verifier = verifier if verifier is not None else build_verifier(settings)

    configure_telemetry("approvals")

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:  # pragma: no cover
        """Dispose the SQL engine on shutdown (no-op for the in-memory store)."""
        try:
            yield
        finally:
            if engine is not None:
                await engine.dispose()

    app = FastAPI(
        title="approvals",
        version="0.1.0",
        description="Human approval + JIT gate for Gate.HUMAN / Gate.JIT runs.",
        lifespan=_lifespan,
    )
    app.state.settings = settings
    app.state.store = store
    app.state.engine = engine
    app.state.channels = channels_chain
    app.state.bus = bus
    app.state.signer = signer
    app.state.publisher = publisher
    app.state.audit_sink = audit_sink
    app.state.verifier = verifier

    # ------------------------------------------------------------------ DI
    def get_settings(request: Request) -> Settings:
        return request.app.state.settings  # type: ignore[no-any-return]

    def get_store(request: Request) -> ApprovalStore:
        return request.app.state.store  # type: ignore[no-any-return]

    def get_channels(request: Request) -> tuple[ApprovalChannel, ...]:
        return request.app.state.channels  # type: ignore[no-any-return]

    def get_signer(request: Request) -> ApprovalTokenSigner:
        return request.app.state.signer  # type: ignore[no-any-return]

    def get_publisher(request: Request) -> ApprovalPublisher:
        return request.app.state.publisher  # type: ignore[no-any-return]

    def get_audit_sink(request: Request) -> AuditSink:
        return request.app.state.audit_sink  # type: ignore[no-any-return]

    def get_verifier(request: Request) -> object | None:
        return request.app.state.verifier

    # ------------------------------------------------------------------ health
    @app.get("/v1/approvals/health", response_model=HealthResponse)
    async def health(
        settings: Settings = Depends(get_settings),  # noqa: B008
        store: ApprovalStore = Depends(get_store),  # noqa: B008
        channels: tuple[ApprovalChannel, ...] = Depends(get_channels),  # noqa: B008
    ) -> HealthResponse:
        return HealthResponse(
            store=type(store).__name__,
            channels=tuple(c.name for c in channels),
            # Surfaced so "are decisions authenticated in this environment?"
            # is answerable without reading the deployment's env.
            auth_mode=settings.auth_mode,
        )

    # ------------------------------------------------------------------ create
    @app.post(
        "/v1/approvals",
        response_model=ApprovalCreated,
        status_code=status.HTTP_201_CREATED,
    )
    async def create_approval(
        body: CreateApprovalBody,
        settings: Settings = Depends(get_settings),  # noqa: B008
        store: ApprovalStore = Depends(get_store),  # noqa: B008
        channels: tuple[ApprovalChannel, ...] = Depends(get_channels),  # noqa: B008
    ) -> ApprovalCreated:
        now = datetime.now(UTC)
        ttl = body.ttl_seconds if body.ttl_seconds is not None else settings.default_ttl_seconds
        req = ApprovalRequest(
            request_id=_generate_request_id(),
            tenant=body.tenant,
            run_id=body.run_id,
            connector=body.connector,
            capability=body.capability,
            gate=body.gate,
            requester_subject=body.requester_subject,
            sod_tags_evaluated=body.sod_tags_evaluated,
            payload_digest=body.payload_digest,
            created_at=now,
            expires_at=now + timedelta(seconds=ttl),
            context=body.context,
        )
        await store.create(req)

        # Best-effort chain: first success wins, but we always report
        # every channel's outcome so operators can see who is flaky.
        delivered: list[str] = []
        failed: list[str] = []
        for channel in channels:
            receipt = await channel.deliver(req)
            if receipt.delivered:
                delivered.append(receipt.channel)
                break
            failed.append(receipt.channel)
        if not delivered:
            # No channel accepted -- park the request in CHANNEL_FAILED
            # so the sweeper / worker can act on it. We still return
            # 201 (the request is persisted) but the fields make the
            # failure loud.
            req = await store.mark_channel_failed(req.request_id)

        return ApprovalCreated(
            **ApprovalView.from_model(req).model_dump(),
            delivered_channels=tuple(delivered),
            failed_channels=tuple(failed),
        )

    # ------------------------------------------------------------------ list (Phase B)
    @app.get(
        "/v1/approvals",
        response_model=list[ApprovalView],
    )
    async def list_approvals(
        state: ApprovalStatus | None = None,
        tenant: str | None = None,
        limit: int = 100,
        store: ApprovalStore = Depends(get_store),  # noqa: B008
    ) -> list[ApprovalView]:
        """Console-facing queue listing.

        Phase B of the web-console API plan: expose a filterable list
        so the operator can see every pending / decided / channel-failed
        approval without paging through per-id lookups.
        """

        list_fn = getattr(store, "list", None)
        if list_fn is None:
            # Legacy backend without ``list`` -- refuse politely so the
            # console shows a clear message rather than a 500.
            raise HTTPException(
                status_code=status.HTTP_501_NOT_IMPLEMENTED,
                detail="backend does not support listing approvals",
            )
        items = await list_fn(state=state, tenant=tenant, limit=limit)
        # Join the decisions in one bulk read so each row can report whether it
        # was granted or denied. Without this every settled request reports the
        # bare lifecycle value ``decided``, which a reader cannot tell apart
        # from an actionable one.
        decisions = await _decisions_for(store, [r.request_id for r in items])
        return [
            ApprovalView.from_model(r, decisions.get(r.request_id)) for r in items
        ]

    # ------------------------------------------------------------------ read
    @app.get("/v1/approvals/{request_id}", response_model=ApprovalView)
    async def get_approval(
        request_id: str,
        store: ApprovalStore = Depends(get_store),  # noqa: B008
    ) -> ApprovalView:
        try:
            req = await store.get(request_id)
        except ApprovalNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from exc
        # Same join as the list, so a single read and a page of reads never
        # disagree about a request's state.
        decision = (
            await store.get_decision(request_id)
            if req.status is not ApprovalStatus.PENDING
            else None
        )
        return ApprovalView.from_model(req, decision)

    @app.get(
        "/v1/approvals/{request_id}/decision",
        response_model=DecisionView,
    )
    async def get_decision(
        request_id: str,
        store: ApprovalStore = Depends(get_store),  # noqa: B008
    ) -> DecisionView:
        decision = await store.get_decision(request_id)
        if decision is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        return DecisionView(
            request_id=decision.request_id,
            outcome=decision.outcome,
            approver_subject=decision.approver_subject,
            decided_at=decision.decided_at,
            reason=decision.reason,
        )

    # ------------------------------------------------------------------ decide
    @app.post(
        "/v1/approvals/{request_id}/decision",
        response_model=DecisionView,
        status_code=status.HTTP_201_CREATED,
    )
    async def record_decision(
        request_id: str,
        body: DecisionBody,
        http_request: Request,
        settings: Settings = Depends(get_settings),  # noqa: B008
        store: ApprovalStore = Depends(get_store),  # noqa: B008
        signer: ApprovalTokenSigner = Depends(get_signer),  # noqa: B008
        publisher: ApprovalPublisher = Depends(get_publisher),  # noqa: B008
        audit_sink: AuditSink = Depends(get_audit_sink),  # noqa: B008
        verifier: object | None = Depends(get_verifier),
    ) -> DecisionView:
        if body.outcome is ApprovalOutcome.TIMED_OUT:
            # ``TIMED_OUT`` is emitted only by the sweeper; refuse the
            # value on the HTTP surface so a client cannot back-date a
            # timeout to sneak an audit trail past us.
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="outcome 'timed_out' is not accepted; use grant or deny",
            )
        # Authenticate before the store lookup so an unauthorised caller
        # cannot use this endpoint to probe which request ids exist.
        approver = await resolve_approver(
            http_request,
            settings=settings,
            verifier=verifier,
            claimed_subject=body.approver_subject,
        )

        try:
            req = await store.get(request_id)
        except ApprovalNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from exc
        if req.status is not ApprovalStatus.PENDING:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"approval is already {req.status.value}",
            )
        assert_may_decide(approver, tenant=req.tenant, settings=settings)

        now = datetime.now(UTC)
        decision = ApprovalDecision(
            request_id=request_id,
            outcome=body.outcome,
            # The verified subject, never the body's — see approvals.auth.
            approver_subject=approver.subject,
            decided_at=now,
            reason=body.reason,
        )
        try:
            req = await store.record_decision(decision)
        except ApprovalAlreadyDecidedError as exc:
            # Race with a concurrent grant/deny; surface as 409 so the
            # loser knows the winner won.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc

        if body.outcome is ApprovalOutcome.GRANTED:
            token = ApprovalToken(
                request_id=request_id,
                tenant=req.tenant,
                run_id=req.run_id,
                connector=req.connector,
                capability=req.capability,
                gate=req.gate,
                approver_subject=approver.subject,
                payload_digest=req.payload_digest,
                nonce=generate_nonce(),
                issued_at=now,
                expires_at=now + timedelta(seconds=settings.token_ttl_seconds),
            )
            wire = signer.mint(token)
            await publisher.publish_granted(request=req, decision=decision, token=wire)
        else:
            await publisher.publish_denied(
                request=req,
                decision=decision,
                reason=body.reason or "denied",
            )

        # Phase 11: audit the decision so the approver, SoD tags, and
        # outcome all land on the audit chain regardless of which
        # channel emitted the card.
        await audit_sink.record_approval(
            ApprovalAuditEvent(
                request_id=request_id,
                tenant=req.tenant,
                run_id=req.run_id,
                connector=req.connector,
                capability=req.capability,
                gate=req.gate,
                outcome=body.outcome.value,
                approver_subject=approver.subject,
                sod_tags_evaluated=req.sod_tags_evaluated,
                reason=body.reason,
                decided_at=now,
            )
        )

        return DecisionView(
            request_id=decision.request_id,
            outcome=decision.outcome,
            approver_subject=decision.approver_subject,
            decided_at=decision.decided_at,
            reason=decision.reason,
        )

    # ------------------------------------------------------------------ sweep
    @app.post("/v1/approvals/_sweep", response_model=SweepResponse)
    async def sweep(
        store: ApprovalStore = Depends(get_store),  # noqa: B008
        publisher: ApprovalPublisher = Depends(get_publisher),  # noqa: B008
        audit_sink: AuditSink = Depends(get_audit_sink),  # noqa: B008
    ) -> SweepResponse:
        expired = await store.sweep_expired()
        for decision in expired:
            try:
                req = await store.get(decision.request_id)
            except ApprovalNotFoundError:
                continue  # request vanished between sweep and lookup
            await publisher.publish_denied(
                request=req,
                decision=decision,
                reason="expired",
            )
            # Phase 11: audit the timed-out decision too. Same shape
            # as a deny with reason="expired" so downstream consumers
            # need only one query to reconcile.
            await audit_sink.record_approval(
                ApprovalAuditEvent(
                    request_id=decision.request_id,
                    tenant=req.tenant,
                    run_id=req.run_id,
                    connector=req.connector,
                    capability=req.capability,
                    gate=req.gate,
                    outcome=decision.outcome.value,
                    approver_subject=None,
                    sod_tags_evaluated=req.sod_tags_evaluated,
                    reason=decision.reason,
                    decided_at=decision.decided_at,
                )
            )

        return SweepResponse(swept=len(expired))

    # Every non-2xx response is rewritten into the shared
    # ``ProblemDetail`` shape so the wire matches what cf-http-based
    # clients (control-plane-api proxy, generated SDKs) expect.
    install_problem_detail_handler(app)

    install_asgi_middleware(app, service_name="approvals")
    metrics_app = make_metrics_asgi_app()
    if metrics_app is not None:  # pragma: no cover - only when prom is installed
        app.mount("/metrics", metrics_app)
    return app


__all__ = ["create_app"]
