"""In-process HTTP trigger for on-demand ingestion (Playground control tower).

The ingestion worker is a Temporal worker with no HTTP surface, so the two
automatic paths (Temporal Schedules + the reconcile loop) are the only way a
corpus backfill/delta starts. This module adds a thin FastAPI app that runs
*inside the same process* — alongside the worker loop — so an operator can
start an ingest on demand.

Design notes
------------
- **Reuses the worker's live Temporal client + registry.** The corpus is
  validated against the in-process ``IngestionRegistry`` *before* a workflow
  is started, so a typo returns 404 instead of a stuck workflow.
- **Manual runs get a unique workflow-id suffix** so they never collide with
  the deterministic scheduled workflow id (``ingest.{tenant}.{connector}.
  {corpus}``), which may be mid-run.
- **No host port.** The app listens only on the compose network; the
  control-plane proxies to it (``CF_INGEST_HTTP_PORT``, default 8092). This
  keeps the "ingestion-worker must not expose a host port" invariant.
"""

from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel, Field


class TriggerIn(BaseModel):
    """Body for ``POST /v1/trigger`` — start one corpus backfill/delta."""

    tenant: str = Field(..., min_length=1)
    connector: str = Field(..., min_length=1)
    corpus: str = Field(..., min_length=1)
    #: ``backfill`` | ``delta`` | ``auto`` (auto = backfill first, then delta).
    mode: str = Field(default="auto")
    connector_version: str | None = None
    since: str | None = None
    run_suffix: str | None = None


class TriggerOut(BaseModel):
    workflow_id: str
    run_id: str
    corpus: str
    mode: str


def _version_for(
    registrations: list[Any], connector: str, corpus: str
) -> str | None:
    for reg in registrations:
        if reg.connector == connector and reg.corpus == corpus:
            return reg.connector_version
    return None


def create_trigger_app(client: Any, registry: Any, registrations: list[Any]) -> Any:
    """Build the FastAPI trigger app bound to a live worker's client/registry."""

    from fastapi import FastAPI, HTTPException, status

    from ingestion.durable import IngestRequest
    from ingestion.run_reporter import run_id_for
    from ingestion.temporal_worker import INGEST_TASK_QUEUE, IngestCorpusWorkflow

    app = FastAPI(title="ingestion-api", version="0.1.0")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "ingestion"}

    @app.get("/readyz")
    async def readyz() -> dict[str, Any]:
        return {"status": "ok", "corpora": len(registrations)}

    @app.get("/v1/corpora")
    async def corpora() -> list[dict[str, Any]]:
        """Corpora this worker actually has registered (has live connections)."""
        return [
            {
                "connector": r.connector,
                "connector_version": r.connector_version,
                "corpus": r.corpus,
                "capability": r.capability,
                "tenants": list(r.tenants),
            }
            for r in registrations
        ]

    @app.post("/v1/trigger", status_code=status.HTTP_202_ACCEPTED)
    async def trigger(body: TriggerIn) -> TriggerOut:
        # Validate the corpus is registered on this worker before starting.
        try:
            registry.resolve(body.connector, body.corpus)
        except KeyError as exc:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, detail=str(exc)
            ) from exc

        version = body.connector_version or _version_for(
            registrations, body.connector, body.corpus
        )
        if not version:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"could not resolve connector_version for "
                    f"{body.connector}/{body.corpus}"
                ),
            )

        try:
            request = IngestRequest(
                tenant=body.tenant,
                connector=body.connector,
                connector_version=version,
                corpus=body.corpus,
                mode=body.mode,  # type: ignore[arg-type]
                since=body.since,
            )
        except Exception as exc:  # pydantic validation (e.g. bad mode)
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, detail=f"invalid request: {exc}"
            ) from exc

        # Unique suffix so a manual "trigger now" never collides with the
        # deterministic scheduled workflow id.
        suffix = body.run_suffix or f"manual-{int(time.time() * 1000)}"
        wf_id = f"{request.temporal_id()}.{suffix}"

        try:
            await client.start_workflow(
                IngestCorpusWorkflow.run,
                request,
                id=wf_id,
                task_queue=INGEST_TASK_QUEUE,
            )
        except Exception as exc:  # Temporal transport / already-started
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                detail=f"could not start ingestion workflow: {exc}",
            ) from exc

        return TriggerOut(
            workflow_id=wf_id,
            run_id=run_id_for(wf_id),
            corpus=body.corpus,
            mode=body.mode,
        )

    return app
