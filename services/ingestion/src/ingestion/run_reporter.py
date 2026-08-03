"""Report ingestion runs to the control-plane so they land on the console.

Workstream C (see ``docs/planning/production_implementation.md``): the ingestion worker
owns its own orchestration on Temporal, so its runs never flow through the
control-plane ``:execute`` path and would otherwise be invisible in the CF web
console (only Temporal's own UI shows them). This bridges that gap: the Temporal
activity calls :meth:`RunReporter.start` on each attempt and
:meth:`RunReporter.finish` on completion, upserting a row on the same
``/v1/runs`` store the console renders.

Design posture
--------------
- **Best-effort, never fatal.** A backfill's durability is Temporal's job, not
  the console's. Every call swallows and logs transport errors so an
  unreachable / slow control-plane can never stall or fail an ingest.
- **One row per workflow.** The run id is a deterministic ``uuid5`` of the
  Temporal workflow id, so a crash-and-resume backfill (which re-runs the
  activity under the *same* workflow id) upserts ONE row that transitions
  ``running`` → ``succeeded`` rather than spawning a row per attempt.
- **Wire-only.** This is the sole module in the durable path that imports
  ``httpx``; :mod:`ingestion.durable` stays dependency-light. The worker builds
  a reporter and hands it to the activity; unit tests and no-console
  deployments simply pass ``None``.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from ingestion.durable import IngestRequest, IngestResult

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RunningRun:
    """A console run still marked ``running`` (candidate for reconciliation).

    ``workflow_id`` is the run's ``idempotency_key`` — :meth:`RunReporter.start`
    sets that to the Temporal workflow id, so the orphan reconciler can look the
    workflow up in Temporal without a per-run detail fetch.
    """

    run_id: str
    workflow_id: str
    capability: str

#: Stable namespace so ``uuid5`` maps a Temporal workflow id to the same run id
#: across processes/attempts. Fixed constant — do not regenerate.
_RUN_ID_NAMESPACE = uuid.UUID("6f9619ff-8b86-d011-b42d-00cf4fc964ff")


def run_id_for(workflow_id: str) -> str:
    """Deterministic control-plane run id for a Temporal workflow id."""
    return str(uuid.uuid5(_RUN_ID_NAMESPACE, workflow_id))


class RunReporter:
    """Best-effort bridge from a Temporal ingest activity to ``/v1/runs``.

    ``instance_id`` is the control-plane connection id the run actually used
    (resolved from the worker registry for the request's tenant) so the console
    links the run to its connection card, exactly like a connector ``:execute``
    run. It falls back to the connector name only when no connection id is known
    (e.g. the credential-free demo corpus, which has no connection). ``capability``
    carries ``ingest:{corpus}``.
    """

    def __init__(
        self,
        base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 5.0,
        token: str | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = client
        self._timeout = timeout
        # Service bearer for a Keycloak-mode control plane (platform-admin PAT).
        # None in dev/header-trust mode → requests go out unauthenticated as before.
        self._headers = {"Authorization": f"Bearer {token}"} if token else {}

    async def start(
        self,
        request: IngestRequest,
        *,
        workflow_id: str,
        attempt: int,
        connection: str | None = None,
    ) -> None:
        """Upsert the run as ``running`` at the top of each activity attempt."""
        payload = {
            "id": run_id_for(workflow_id),
            "tenant_id": request.tenant,
            "instance_id": connection or request.connector,
            "capability": f"ingest:{request.corpus}",
            "status": "running",
            "idempotency_key": workflow_id,
            "external_run_id": workflow_id,
            "attempts": attempt,
            "input": {
                "connector": request.connector,
                "connector_version": request.connector_version,
                "corpus": request.corpus,
                "mode": request.mode,
                "since": request.since,
                "workflow_id": workflow_id,
            },
        }
        await self._send("POST", "/v1/runs", payload)

    async def finish(
        self,
        request: IngestRequest,
        *,
        workflow_id: str,
        status: str,
        result: IngestResult | None = None,
        error: str | None = None,
    ) -> None:
        """Finalize the run (``succeeded`` / ``failed``) with a result summary."""
        records: list[dict[str, object]] = []
        if result is not None:
            records = [
                {
                    "documents_seen": result.documents_seen,
                    "documents_skipped": result.documents_skipped,
                    "documents_reported": result.documents_reported,
                    "chunks_upserted": result.chunks_upserted,
                    "chunks_refused": result.chunks_refused,
                    "last_cursor": result.last_cursor,
                    "data_class_counts": dict(result.data_class_counts),
                    # Per-document breakdown (name/type/size/chunks/status) so the
                    # console shows *which* files were ingested, not just totals.
                    "documents": [d.model_dump() for d in result.documents],
                }
            ]
        payload: dict[str, object] = {"status": status, "records": records}
        if error is not None:
            payload["error_type"] = "IngestionError"
            payload["error_message"] = error[:2000]
        await self._send("PATCH", f"/v1/runs/{run_id_for(workflow_id)}", payload)

    async def latest_cursor(
        self, *, tenant: str, instance_id: str, corpus: str
    ) -> str | None:
        """Return the ``last_cursor`` of the most recent *succeeded* run.

        Sources the delta resume point for ``auto`` mode from the existing run
        store (no extra table): list this connection's runs, keep the succeeded
        ``ingest:{corpus}`` ones, and read the newest one's ``last_cursor`` from
        its detail record. Best-effort — any error (or no prior run) returns
        ``None``, which the caller lowers to a fresh backfill (idempotent, so a
        missed cursor only costs a re-scan, never correctness).
        """
        capability = f"ingest:{corpus}"
        try:
            page = await self._get_json(
                "/v1/runs",
                params={
                    "tenant_id": tenant,
                    "instance_id": instance_id,
                    "limit": "50",
                },
            )
            items = page.get("items", []) if isinstance(page, dict) else []
            succeeded = [
                r
                for r in items
                if isinstance(r, dict)
                and r.get("capability") == capability
                and r.get("status") == "succeeded"
            ]
            # Newest first by started_at (don't rely on server ordering).
            succeeded.sort(key=lambda r: str(r.get("started_at", "")), reverse=True)
            for run in succeeded:
                run_id = run.get("id")
                if not run_id:
                    continue
                detail = await self._get_json(f"/v1/runs/{run_id}", params=None)
                records = detail.get("records") or [] if isinstance(detail, dict) else []
                if records and isinstance(records[0], dict):
                    cursor = records[0].get("last_cursor")
                    if cursor:
                        return str(cursor)
            return None
        except Exception as exc:  # never let cursor lookup break a run
            log.warning("run-reporter latest_cursor failed (ignored): %s", exc)
            return None

    async def list_running_runs(
        self, *, tenant: str, instance_id: str
    ) -> list[RunningRun]:
        """List this connection's ingest runs still marked ``running``.

        Feeds the orphan reconciler: a run left ``running`` after its Temporal
        workflow closed (e.g. a hard terminate that skipped :meth:`finish`)
        surfaces here. The run's ``idempotency_key`` is the workflow id, so no
        detail fetch is needed. Best-effort — any error returns ``[]``.
        """
        try:
            page = await self._get_json(
                "/v1/runs",
                params={
                    "tenant_id": tenant,
                    "instance_id": instance_id,
                    "limit": "100",
                },
            )
        except Exception as exc:  # never let reconciliation break the worker
            log.warning("run-reporter list_running_runs failed (ignored): %s", exc)
            return []
        items = page.get("items", []) if isinstance(page, dict) else []
        out: list[RunningRun] = []
        for r in items:
            if not isinstance(r, dict) or r.get("status") != "running":
                continue
            capability = str(r.get("capability", ""))
            if not capability.startswith("ingest:"):
                continue
            run_id = r.get("id")
            workflow_id = r.get("idempotency_key")
            if run_id and workflow_id:
                out.append(
                    RunningRun(
                        run_id=str(run_id),
                        workflow_id=str(workflow_id),
                        capability=capability,
                    )
                )
        return out

    async def close_run(
        self, run_id: str, *, status: str, error: str | None = None
    ) -> None:
        """PATCH a run to a terminal ``status`` (reconciler path, no summary).

        Unlike :meth:`finish` this takes a run id directly (the reconciler reads
        it from the list) and attaches no result records — it only converges a
        stranded row to the terminal state Temporal already reached.
        """
        payload: dict[str, object] = {"status": status}
        if error is not None:
            payload["error_type"] = "Reconciled"
            payload["error_message"] = error[:2000]
        await self._send("PATCH", f"/v1/runs/{run_id}", payload)

    async def _get_json(
        self, path: str, *, params: dict[str, str] | None
    ) -> dict[str, object]:
        url = f"{self._base_url}{path}"
        if self._client is not None:
            resp = await self._client.get(url, params=params, headers=self._headers)
        else:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(url, params=params, headers=self._headers)
        resp.raise_for_status()
        data: dict[str, object] = resp.json()
        return data

    async def _send(self, method: str, path: str, json: dict[str, object]) -> None:
        url = f"{self._base_url}{path}"
        try:
            if self._client is not None:
                resp = await self._client.request(
                    method, url, json=json, headers=self._headers
                )
            else:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    resp = await client.request(
                        method, url, json=json, headers=self._headers
                    )
            resp.raise_for_status()
        except Exception as exc:  # never let run-reporting break an ingest
            log.warning("run-reporter %s %s failed (ignored): %s", method, path, exc)


__all__ = ["RunReporter", "RunningRun", "run_id_for"]
