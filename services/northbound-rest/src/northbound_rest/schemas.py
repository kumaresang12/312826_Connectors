"""Pydantic request/response DTOs for the northbound REST surface."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ProblemDetail(BaseModel):
    """RFC 7807-ish error body — matches control-plane-api on purpose."""

    title: str
    detail: str
    code: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class ActionRequest(BaseModel):
    """Body of ``POST /v1/connections/{cid}/actions/{cap}``.

    ``input`` is capability-specific; the northbound layer does not
    validate it beyond "must be a JSON object" — the runtime worker
    calls the connector's ``validate`` hook which owns the schema.
    """

    model_config = ConfigDict(extra="forbid")

    input: dict[str, Any] = Field(default_factory=dict)
    # Optional deadline override (ISO-8601). Defaults are set by the
    # dispatcher when omitted.
    deadline: datetime | None = None


class RunHandle(BaseModel):
    """Returned from action dispatch. ``run_id`` is opaque to callers."""

    run_id: str
    status: str = Field(..., pattern=r"^(pending|running|succeeded|failed)$")
    tenant: str
    connection_id: str
    capability: str
    idempotency_key: str
    created_at: datetime


class RunView(RunHandle):
    """Full run projection returned from ``GET /v1/runs/{runId}``."""

    records: list[dict[str, Any]] = Field(default_factory=list)
    error_type: str | None = None
    error_message: str | None = None
    attempts: int = 1
    finished_at: datetime | None = None


_CONNECTION_ID_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9_\-]{0,126}[a-zA-Z0-9]$"


class ConnectionCreate(BaseModel):
    """Body of ``POST /v1/connections`` (register-on-create hook).

    The control plane calls this as part of ``POST /v1/connectors`` so a
    freshly-created instance is reachable by the runtime plane without a
    JSON-file edit + restart. Idempotent: re-posting the same
    ``connection_id`` overwrites the stored spec.
    """

    model_config = ConfigDict(extra="forbid")

    connection_id: str = Field(..., pattern=_CONNECTION_ID_PATTERN)
    tenant: str = Field(..., min_length=1, max_length=64)
    connector: str = Field(..., min_length=1, max_length=128)
    connector_version: str = Field(..., min_length=1, max_length=64)
    config_values: dict[str, Any] = Field(default_factory=dict)
    secret_refs: dict[str, str] = Field(default_factory=dict)


class ConnectionOut(BaseModel):
    """Registry view of a connection.

    ``config_values`` is intentionally omitted — it can hold secret
    aliases — so this stays safe to log and to return to the console.
    """

    connection_id: str
    tenant: str
    connector: str
    connector_version: str
    secret_refs: list[str] = Field(default_factory=list)


__all__ = [
    "ActionRequest",
    "ConnectionCreate",
    "ConnectionOut",
    "ProblemDetail",
    "RunHandle",
    "RunView",
]
