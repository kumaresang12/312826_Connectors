"""Workstream C: RunReporter tests (offline, fake httpx transport).

The reporter bridges the ingestion worker's Temporal runs to the control-plane
``/v1/runs`` store so they show in the CF console. These tests assert the wire
shape (POST upsert on start, PATCH finalize on finish) and — critically — that
reporting is *best-effort*: a failing control-plane must never raise into the
activity, or a transient console outage could abort a durable backfill.
"""

from __future__ import annotations

import httpx
import pytest
from ingestion import DocumentReportOut, IngestRequest, IngestResult
from ingestion.run_reporter import RunningRun, RunReporter, run_id_for


def _req(**over: object) -> IngestRequest:
    base: dict[str, object] = {
        "tenant": "dev",
        "connector": "demo",
        "connector_version": "0.0.0",
        "corpus": "docs",
        "mode": "backfill",
    }
    base.update(over)
    return IngestRequest(**base)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_start_posts_running_upsert_with_deterministic_id() -> None:
    seen: list[tuple[str, str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        seen.append((request.method, request.url.path, _json.loads(request.content)))
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        reporter = RunReporter("http://cp", client=client)
        await reporter.start(_req(), workflow_id="ingest.dev.demo.docs", attempt=2)

    method, path, body = seen[0]
    assert method == "POST"
    assert path == "/v1/runs"
    assert body["id"] == run_id_for("ingest.dev.demo.docs")
    assert body["status"] == "running"
    assert body["tenant_id"] == "dev"
    assert body["instance_id"] == "demo"
    assert body["capability"] == "ingest:docs"
    assert body["attempts"] == 2
    assert body["input"]["corpus"] == "docs"


@pytest.mark.asyncio
async def test_start_uses_connection_id_as_instance_when_provided() -> None:
    # When the activity resolves the bound connection id, the run reports it as
    # instance_id so the console links the run to its connection card.
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        seen.append(_json.loads(request.content))
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        reporter = RunReporter("http://cp", client=client)
        await reporter.start(
            _req(connector="aws-s3", corpus="objects"),
            workflow_id="ingest.dev.aws-s3.objects",
            attempt=1,
            connection="9f6df9af-6105-4cf6-a6bd-c3d949fad462",
        )

    assert seen[0]["instance_id"] == "9f6df9af-6105-4cf6-a6bd-c3d949fad462"
    assert seen[0]["capability"] == "ingest:objects"


@pytest.mark.asyncio
async def test_finish_patches_terminal_status_with_result_summary() -> None:
    seen: list[tuple[str, str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        seen.append((request.method, request.url.path, _json.loads(request.content)))
        return httpx.Response(200, json={})

    result = IngestResult(
        documents_seen=1,
        chunks_upserted=2,
        last_cursor="000999",
        documents_reported=1,
        documents=[
            DocumentReportOut(
                doc_id="report.pdf",
                body_mime="application/pdf",
                size_bytes=4096,
                chunks=2,
                status="chunked",
            )
        ],
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        reporter = RunReporter("http://cp", client=client)
        await reporter.finish(
            _req(),
            workflow_id="ingest.dev.demo.docs",
            status="succeeded",
            result=result,
        )

    method, path, body = seen[0]
    assert method == "PATCH"
    assert path == f"/v1/runs/{run_id_for('ingest.dev.demo.docs')}"
    assert body["status"] == "succeeded"
    assert body["records"][0]["documents_seen"] == 1
    assert body["records"][0]["last_cursor"] == "000999"
    # Per-document breakdown is surfaced so the console shows which files ran.
    docs = body["records"][0]["documents"]
    assert docs[0]["doc_id"] == "report.pdf"
    assert docs[0]["body_mime"] == "application/pdf"
    assert docs[0]["size_bytes"] == 4096
    assert docs[0]["chunks"] == 2
    assert docs[0]["status"] == "chunked"


@pytest.mark.asyncio
async def test_reporting_is_best_effort_and_swallows_transport_errors() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "control-plane down"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        reporter = RunReporter("http://cp", client=client)
        # Must not raise despite the 5xx — durability is Temporal's job.
        await reporter.start(_req(), workflow_id="wf-1", attempt=1)
        await reporter.finish(_req(), workflow_id="wf-1", status="failed", error="boom")


def test_run_id_is_deterministic_across_calls() -> None:
    assert run_id_for("ingest.dev.demo.docs") == run_id_for("ingest.dev.demo.docs")
    assert run_id_for("a") != run_id_for("b")


@pytest.mark.asyncio
async def test_latest_cursor_reads_newest_succeeded_run() -> None:
    # Two succeeded ingest:objects runs (+ a failed one + a different capability);
    # latest_cursor must return the NEWEST succeeded run's last_cursor.
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/runs":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "old",
                            "capability": "ingest:objects",
                            "status": "succeeded",
                            "started_at": "2026-07-18T00:00:00Z",
                        },
                        {
                            "id": "new",
                            "capability": "ingest:objects",
                            "status": "succeeded",
                            "started_at": "2026-07-19T00:00:00Z",
                        },
                        {
                            "id": "bad",
                            "capability": "ingest:objects",
                            "status": "failed",
                            "started_at": "2026-07-20T00:00:00Z",
                        },
                    ]
                },
            )
        cursors = {"new": "2026-07-19T00:00:00+00:00", "old": "2026-07-18"}
        run_id = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(
            200, json={"records": [{"last_cursor": cursors.get(run_id, "")}]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        reporter = RunReporter("http://cp", client=client)
        cursor = await reporter.latest_cursor(
            tenant="dev", instance_id="conn-uuid", corpus="objects"
        )
    assert cursor == "2026-07-19T00:00:00+00:00"


@pytest.mark.asyncio
async def test_latest_cursor_returns_none_when_no_prior_run() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        reporter = RunReporter("http://cp", client=client)
        cursor = await reporter.latest_cursor(
            tenant="dev", instance_id="conn-uuid", corpus="objects"
        )
    assert cursor is None


@pytest.mark.asyncio
async def test_latest_cursor_is_best_effort_on_error() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        reporter = RunReporter("http://cp", client=client)
        # A control-plane error must not raise (caller falls back to backfill).
        assert (
            await reporter.latest_cursor(
                tenant="dev", instance_id="c", corpus="objects"
            )
            is None
        )


@pytest.mark.asyncio
async def test_list_running_runs_filters_running_ingest_only() -> None:
    items = {
        "items": [
            {  # kept: running ingest run — workflow id is the idempotency_key
                "id": "run-1",
                "status": "running",
                "capability": "ingest:objects",
                "idempotency_key": "ingest.dev.aws-s3.objects.extract3",
            },
            {  # dropped: already terminal
                "id": "run-2",
                "status": "succeeded",
                "capability": "ingest:objects",
                "idempotency_key": "wf-2",
            },
            {  # dropped: not an ingest capability
                "id": "run-3",
                "status": "running",
                "capability": "readonly",
                "idempotency_key": "wf-3",
            },
            {  # dropped: running but no workflow id to reconcile against
                "id": "run-4",
                "status": "running",
                "capability": "ingest:docs",
                "idempotency_key": "",
            },
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/runs"
        return httpx.Response(200, json=items)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        reporter = RunReporter("http://cp", client=client)
        running = await reporter.list_running_runs(tenant="dev", instance_id="c1")

    assert running == [
        RunningRun(
            run_id="run-1",
            workflow_id="ingest.dev.aws-s3.objects.extract3",
            capability="ingest:objects",
        )
    ]


@pytest.mark.asyncio
async def test_list_running_runs_best_effort_on_error() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        reporter = RunReporter("http://cp", client=client)
        assert await reporter.list_running_runs(tenant="dev", instance_id="c1") == []


@pytest.mark.asyncio
async def test_close_run_patches_terminal_status_with_reconcile_error() -> None:
    seen: list[tuple[str, str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        seen.append((request.method, request.url.path, _json.loads(request.content)))
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        reporter = RunReporter("http://cp", client=client)
        await reporter.close_run("run-1", status="failed", error="Temporal workflow TERMINATED")

    method, path, body = seen[0]
    assert method == "PATCH"
    assert path == "/v1/runs/run-1"
    assert body["status"] == "failed"
    assert body["error_type"] == "Reconciled"
    assert "TERMINATED" in str(body["error_message"])
