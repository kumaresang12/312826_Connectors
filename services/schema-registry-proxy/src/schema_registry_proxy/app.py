"""FastAPI surface for schema-registry-proxy.

The endpoint shapes deliberately mirror the Confluent Schema Registry
REST API so existing tooling (kafka-console, ksql, etc.) can point at
the proxy with only a base-URL change. The one behavioural addition:
``POST /v1/subjects/{subject}/versions`` runs the compat policy BEFORE
persisting, and returns ``409`` with a detailed violation list when
the candidate would break readers or writers.
"""

from __future__ import annotations

from typing import Any

from cf_http import install_problem_detail_handler
from cf_telemetry import (
    configure as configure_telemetry,
    install_asgi_middleware,
    make_metrics_asgi_app,
)
from fastapi import Depends, FastAPI, HTTPException, Request, status
from pydantic import BaseModel, Field

from schema_registry_proxy.compat import (
    CompatibilityMode,
    CompatibilityResult,
    check_compatibility,
)
from schema_registry_proxy.models import SubjectConfig, SubjectVersion
from schema_registry_proxy.settings import Settings
from schema_registry_proxy.store import (
    InMemorySubjectStore,
    SubjectNotFound,
    SubjectStore,
    VersionNotFound,
)


# ---------------------------------------------------------------------------
# Request / response bodies
# ---------------------------------------------------------------------------


class RegisterRequest(BaseModel):
    """Body for ``POST /v1/subjects/{subject}/versions``."""

    schema_type: str = Field(default="json", pattern=r"^(json|avro|protobuf)$")
    # Named ``schema_`` on the class to sidestep pydantic's reserved
    # attribute; ``populate_by_name`` + alias keeps the wire name ``schema``.
    schema_: dict[str, Any] = Field(..., alias="schema", serialization_alias="schema")

    model_config = {"populate_by_name": True}


class RegisterResponse(BaseModel):
    subject: str
    version: int
    schema_type: str


class CompatibilityCheckResponse(BaseModel):
    is_compatible: bool
    mode: CompatibilityMode
    violations: list[dict[str, str]]


class ConfigUpdate(BaseModel):
    compatibility: CompatibilityMode


class HealthResponse(BaseModel):
    status: str
    backend: str
    subjects: int


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def _serialise_result(result: CompatibilityResult) -> CompatibilityCheckResponse:
    return CompatibilityCheckResponse(
        is_compatible=result.ok,
        mode=result.mode,
        violations=[
            {"kind": v.kind, "field": v.field, "detail": v.detail}
            for v in result.violations
        ],
    )


def create_app(
    *,
    settings: Settings | None = None,
    store: SubjectStore | None = None,
) -> FastAPI:
    settings = settings if settings is not None else Settings()
    store = store if store is not None else InMemorySubjectStore()

    configure_telemetry("schema-registry-proxy")

    app = FastAPI(
        title="schema-registry-proxy",
        version="0.1.0",
        description="Compat-policing proxy over a schema registry.",
    )
    app.state.store = store
    app.state.settings = settings

    def get_store(request: Request) -> SubjectStore:
        return request.app.state.store  # type: ignore[no-any-return]

    def get_settings(request: Request) -> Settings:
        return request.app.state.settings  # type: ignore[no-any-return]

    # -------------------------------------------------------------- health

    @app.get("/v1/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/readyz", response_model=HealthResponse)
    async def readyz(
        store: SubjectStore = Depends(get_store),  # noqa: B008
    ) -> HealthResponse:
        subjects = await store.list_subjects()
        return HealthResponse(
            status="ok",
            backend=type(store).__name__,
            subjects=len(subjects),
        )

    # -------------------------------------------------------------- reads

    @app.get("/v1/subjects", response_model=list[str])
    async def list_subjects(
        store: SubjectStore = Depends(get_store),  # noqa: B008
    ) -> list[str]:
        return await store.list_subjects()

    @app.get(
        "/v1/subjects/{subject}/versions",
        response_model=list[int],
    )
    async def list_versions(
        subject: str,
        store: SubjectStore = Depends(get_store),  # noqa: B008
    ) -> list[int]:
        try:
            return await store.list_versions(subject)
        except SubjectNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from exc

    @app.get(
        "/v1/subjects/{subject}/versions/{version}",
        response_model=SubjectVersion,
    )
    async def get_version(
        subject: str,
        version: str,
        store: SubjectStore = Depends(get_store),  # noqa: B008
    ) -> SubjectVersion:
        try:
            return await store.get_version(subject, version)
        except SubjectNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from exc
        except VersionNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from exc

    # -------------------------------------------------------------- config

    @app.get(
        "/v1/subjects/{subject}/config",
        response_model=SubjectConfig,
    )
    async def get_config(
        subject: str,
        store: SubjectStore = Depends(get_store),  # noqa: B008
        cfg: Settings = Depends(get_settings),  # noqa: B008
    ) -> SubjectConfig:
        current = await store.get_config(subject)
        if current is not None:
            return current
        # Fall back to the global default — clients that expect an
        # explicit answer never get a 404 for missing config.
        return SubjectConfig(subject=subject, compatibility=cfg.default_compatibility)

    @app.put(
        "/v1/subjects/{subject}/config",
        response_model=SubjectConfig,
    )
    async def put_config(
        subject: str,
        body: ConfigUpdate,
        store: SubjectStore = Depends(get_store),  # noqa: B008
    ) -> SubjectConfig:
        cfg = SubjectConfig(subject=subject, compatibility=body.compatibility)
        await store.set_config(cfg)
        return cfg

    # -------------------------------------------------------------- writes

    async def _effective_mode(subject: str) -> CompatibilityMode:
        override = await store.get_config(subject)
        if override is not None:
            return override.compatibility
        return settings.default_compatibility

    @app.post(
        "/v1/subjects/{subject}/compatibility/{version}",
        response_model=CompatibilityCheckResponse,
    )
    async def check_only(
        subject: str,
        version: str,
        body: RegisterRequest,
        store: SubjectStore = Depends(get_store),  # noqa: B008
    ) -> CompatibilityCheckResponse:
        """Dry-run a compat check against a specific version.

        A subject with zero versions is trivially compatible — a schema
        registry doesn't have anything to break yet.
        """
        try:
            previous = await store.get_version(subject, version)
        except SubjectNotFound:
            # Confluent semantics: unknown subject means "no prior schema"
            # -> the candidate is trivially compatible.
            return CompatibilityCheckResponse(
                is_compatible=True,
                mode=await _effective_mode(subject),
                violations=[],
            )
        except VersionNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from exc

        mode = await _effective_mode(subject)
        result = check_compatibility(
            previous=previous.definition,
            candidate=body.schema_,
            mode=mode,
        )
        return _serialise_result(result)

    @app.post(
        "/v1/subjects/{subject}/versions",
        response_model=RegisterResponse,
        status_code=status.HTTP_201_CREATED,
    )
    async def register_version(
        subject: str,
        body: RegisterRequest,
        store: SubjectStore = Depends(get_store),  # noqa: B008
    ) -> RegisterResponse:
        mode = await _effective_mode(subject)
        latest = await store.get_latest(subject)
        if latest is not None:
            result = check_compatibility(
                previous=latest.definition,
                candidate=body.schema_,
                mode=mode,
            )
            if not result.ok:
                # 409 mirrors Confluent's "incompatible schema" response;
                # the body carries every violation so CI can surface them.
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "error_code": 409,
                        "message": "incompatible schema",
                        "mode": mode.value,
                        "violations": [
                            {"kind": v.kind, "field": v.field, "detail": v.detail}
                            for v in result.violations
                        ],
                    },
                )
        record = await store.append_version(subject, body.schema_, body.schema_type)
        return RegisterResponse(
            subject=record.subject,
            version=record.version,
            schema_type=record.schema_type,
        )

    # Uniform ProblemDetail on 4xx/5xx so incompat-schema 409s look
    # the same to the console as a control-plane 409.
    install_problem_detail_handler(app)

    install_asgi_middleware(app, service_name="schema-registry-proxy")
    metrics_app = make_metrics_asgi_app()
    if metrics_app is not None:  # pragma: no cover - only when prom is installed
        app.mount("/metrics", metrics_app)

    return app


__all__ = [
    "CompatibilityCheckResponse",
    "ConfigUpdate",
    "HealthResponse",
    "RegisterRequest",
    "RegisterResponse",
    "create_app",
]
