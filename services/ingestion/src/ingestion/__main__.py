"""Ingestion worker entrypoint (A-P1 + Workstream C).

Usage
-----
``python -m ingestion --check``
    Import the Temporal adapter and validate the workflow/activity definitions
    load (requires the ``temporal`` extra). Exits non-zero if ``temporalio`` is
    missing — used by CI and the compose healthcheck to fail fast.

``python -m ingestion --list``
    Discover installed connector plugins, fetch active connections from the
    control-plane, and print the ingestion corpora that WOULD be served — a
    zero-Temporal diagnostic for verifying the live wiring (slice C-1b).

``python -m ingestion``
    Build the live registry (as ``--list``) and run a Temporal worker on the
    ``cf-ingestion`` task queue (``TEMPORAL_TARGET``, default ``localhost:7233``).

``python -m ingestion --trigger [--connector demo --corpus docs --tenant dev …]``
    Start (and await) one ingestion workflow against the running Temporal
    server — used to kick off a backfill/delta and, with a synthetic demo
    corpus, to watch durability (kill the worker mid-run; Temporal resumes it
    from the last heartbeated cursor). Defaults target the ``demo/docs`` corpus.

Environment
-----------
``CF_CONTROL_PLANE_URL``  control-plane base URL (default the compose service).
``TEMPORAL_TARGET`` / ``TEMPORAL_NAMESPACE``  Temporal endpoint + namespace.
``CF_INGEST_DEMO``  when truthy, also register the synthetic ``demo/docs`` corpus
    (no credentials needed) so the durable path can be exercised end-to-end.
    Tuned by ``CF_INGEST_DEMO_DOCS`` / ``CF_INGEST_DEMO_PAGE_SIZE`` /
    ``CF_INGEST_DEMO_DELAY_S``.
``CF_INGEST_MAX_CONCURRENCY`` / ``CF_INGEST_UPSERT_BATCH_SIZE``  (A-P4) per-page
    prepare/upsert fan-out ceiling and embed/upsert batch size. Raising them
    never changes the outcome (merge is deterministic) — only throughput.
``CF_INGEST_MEMORY_BACKEND``  which Enterprise Memory store the lane writes to
    (``inmemory`` default, ``cognee`` for the knowledge graph). See
    ``ingestion.memory_backend`` and ``docs/connectors/sink_webhook.md``.

Secret resolution defaults to in-memory here (a boot without Vault still lists
corpora); production injects a broker/Vault-backed resolver into
``bootstrap.build_registry`` — the resolver is invoked lazily at execute time.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from typing import Any


def _check() -> int:
    # Lazy + guarded: importing the adapter requires the `temporal` extra;
    # this probe is exactly how CI/compose confirm the extra is installed.
    try:
        from ingestion import temporal_worker  # noqa: F401, PLC0415
    except ImportError as exc:  # pragma: no cover - exercised via CLI
        print(f"ingestion: temporal extra not installed: {exc}", file=sys.stderr)
        return 1
    print("ingestion: temporal adapter OK (workflow + activity defined)")
    return 0


async def _load_registry(  # pragma: no cover - network
    memory: object,
) -> tuple[Any, list[Any], dict[str, Any], list[Any], Any, str]:
    # bootstrap has no `temporalio` dependency, so --list works without the extra.
    from ingestion.bootstrap import (  # noqa: PLC0415
        build_registry,
        control_plane_url,
        discover_plugins,
        fetch_connections,
    )
    from ingestion.vault_secrets import resolver_from_env  # noqa: PLC0415

    plugins = discover_plugins()
    base = control_plane_url()
    try:
        connections = await fetch_connections(base)
    except Exception as exc:  # degrade gracefully if the control-plane is down
        print(
            f"ingestion: could not reach control-plane at {base}: {exc}",
            file=sys.stderr,
        )
        connections = []

    # Resolve vault:// refs against Vault when configured; otherwise fall back
    # to the in-memory resolver (a credential-free dev boot still registers
    # corpora — a real backfill needs Vault so the connector gets live creds).
    secret_resolver = resolver_from_env()
    print(
        "ingestion: secret resolver = "
        + ("vault" if secret_resolver is not None else "in-memory (no vault:// refs)")
    )

    registry, registrations = await build_registry(
        memory=memory,  # type: ignore[arg-type]
        connections=connections,
        plugins=plugins,
        secret_resolver=secret_resolver,
    )
    _maybe_register_demo(registry, registrations)
    return registry, registrations, plugins, connections, secret_resolver, base


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _tuning_from_env() -> Any:
    """Build A-P4 throughput knobs from ``CF_INGEST_*`` (or defaults).

    ``CF_INGEST_MAX_CONCURRENCY`` bounds per-page prepare + upsert fan-out;
    ``CF_INGEST_UPSERT_BATCH_SIZE`` sets how many documents share one
    embed/upsert flush. Both fall back to :class:`IngestTuning` defaults.
    """
    from ingestion.workflow import IngestTuning  # noqa: PLC0415

    defaults = IngestTuning()
    return IngestTuning(
        max_concurrency=int(
            os.environ.get("CF_INGEST_MAX_CONCURRENCY", defaults.max_concurrency)
        ),
        upsert_batch_size=int(
            os.environ.get("CF_INGEST_UPSERT_BATCH_SIZE", defaults.upsert_batch_size)
        ),
    )


def _maybe_register_demo(registry: Any, registrations: list[Any]) -> None:
    """Register the synthetic demo corpus when ``CF_INGEST_DEMO`` is set.

    A dev/demo affordance only: it needs no credentials so the durable path can
    be run and observed locally. Kept out of any default worker (the env flag is
    unset in production) so real task queues never see a synthetic corpus.
    """
    if not _env_truthy("CF_INGEST_DEMO"):
        return
    from ingestion.bootstrap import CorpusRegistration  # noqa: PLC0415
    from ingestion.demo import (  # noqa: PLC0415
        DEFAULT_DEMO_DELAY_SECONDS,
        DEFAULT_DEMO_DOCS,
        DEFAULT_DEMO_PAGE_SIZE,
        DEMO_CONNECTOR,
        DEMO_CORPUS,
        register_demo_corpus,
    )

    docs = int(os.environ.get("CF_INGEST_DEMO_DOCS", DEFAULT_DEMO_DOCS))
    page_size = int(os.environ.get("CF_INGEST_DEMO_PAGE_SIZE", DEFAULT_DEMO_PAGE_SIZE))
    delay = float(os.environ.get("CF_INGEST_DEMO_DELAY_S", DEFAULT_DEMO_DELAY_SECONDS))
    register_demo_corpus(registry, docs=docs, page_size=page_size, delay_seconds=delay)
    registrations.append(
        CorpusRegistration(
            connector=DEMO_CONNECTOR,
            connector_version="0.0.0",
            corpus=DEMO_CORPUS,
            capability="noop",
            tenants=("(any)",),
            connections=(f"synthetic:{docs}docs/{page_size}per-page/{delay}s",),
        )
    )
    print(
        f"ingestion: demo corpus enabled — {DEMO_CONNECTOR}/{DEMO_CORPUS} "
        f"({docs} docs, {page_size}/page, {delay}s/page)"
    )


async def _list() -> None:  # pragma: no cover - network + entrypoint
    from ingestion.memory_backend import build_memory, describe_backend  # noqa: PLC0415

    _registry, registrations, plugins, connections, _resolver, _base = (
        await _load_registry(build_memory())
    )
    print(f"ingestion: memory backend = {describe_backend()}")
    names = ", ".join(sorted(plugins)) or "(none)"
    print(f"ingestion: discovered {len(plugins)} connector plugin(s): {names}")
    print(f"ingestion: fetched {len(connections)} active connection(s)")
    if not registrations:
        print("ingestion: no ingestion corpora registered")
        return
    print(f"ingestion: registered {len(registrations)} corpus/corpora:")
    for reg in registrations:
        print(
            f"  - {reg.connector}/{reg.corpus} (capability={reg.capability}) "
            f"tenants={list(reg.tenants)} connections={list(reg.connections)}"
        )


async def _serve() -> None:  # pragma: no cover - requires a live Temporal server
    # Deferred imports: `temporal_worker` needs `temporalio`; keep it out of
    # the module top so `--check`/`--list` never require the extra.
    from ingestion.bootstrap import (  # noqa: PLC0415
        control_plane_token,
        control_plane_url,
    )
    from ingestion.memory_backend import build_memory, describe_backend  # noqa: PLC0415
    from ingestion.run_reporter import RunReporter  # noqa: PLC0415
    from ingestion.temporal_worker import (  # noqa: PLC0415
        INGEST_TASK_QUEUE,
        build_worker,
        connect,
    )

    # Raises on an unknown backend name — better to refuse to boot than to
    # serve ingests into a store the operator didn't ask for.
    memory = build_memory()
    print(f"ingestion: memory backend = {describe_backend()}")
    registry, registrations, plugins, connections, resolver, base = (
        await _load_registry(memory)
    )

    target = os.environ.get("TEMPORAL_TARGET", "localhost:7233")
    namespace = os.environ.get("TEMPORAL_NAMESPACE", "default")
    client = await connect(target, namespace=namespace)
    # Surface each run on the control-plane's /v1/runs store so it shows in the
    # CF console (best-effort; a down control-plane never stalls an ingest).
    reporter = RunReporter(control_plane_url(), token=control_plane_token())
    tuning = _tuning_from_env()
    worker = build_worker(
        client,
        registry,
        task_queue=INGEST_TASK_QUEUE,
        reporter=reporter,
        tuning=tuning,
    )
    print(
        f"ingestion: worker connected to {target} (ns={namespace}) "
        f"queue={INGEST_TASK_QUEUE}; registered corpora={len(registrations)}; "
        f"reporting runs to {control_plane_url()}; "
        f"throughput(max_concurrency={tuning.max_concurrency}, "
        f"upsert_batch_size={tuning.upsert_batch_size})"
    )
    await _maybe_reconcile_schedules(client, registrations)
    # One immediate orphan sweep at boot so a run stranded by a crash/terminate
    # before this worker came up is converged right away (not only after the
    # first loop tick).
    await _maybe_reconcile_runs(client, reporter, connections)

    # Pick up connections created *after* boot without a restart: a background
    # loop re-reads the control-plane, refreshes the live registry in place, and
    # reconciles schedules (creating a schedule → immediate backfill for each new
    # corpus). Runs concurrently with the worker; cancelled on shutdown.
    loop_task = _spawn_reconcile_loop(
        client,
        registry=registry,
        plugins=plugins,
        resolver=resolver,
        base=base,
        reporter=reporter,
    )
    # On-demand trigger surface (Playground control tower). Runs in-process
    # so it shares this worker's live Temporal client + registry.
    http_task = _maybe_spawn_http_api(client, registry, registrations)
    try:
        await worker.run()
    finally:
        if loop_task is not None:
            loop_task.cancel()
        if http_task is not None:
            http_task.cancel()


def _maybe_spawn_http_api(  # pragma: no cover - requires uvicorn + Temporal
    client: Any, registry: Any, registrations: list[Any]
) -> Any:
    """Start the in-process HTTP trigger API as a background task.

    On by default (``CF_INGEST_HTTP_ENABLED``); listens on
    ``CF_INGEST_HTTP_HOST``/``CF_INGEST_HTTP_PORT`` (default ``0.0.0.0:8092``)
    — the compose network only, never a published host port. Best-effort:
    a bind failure logs and is swallowed so the worker still serves.
    """
    if os.environ.get("CF_INGEST_HTTP_ENABLED", "true").strip().lower() in {
        "0",
        "false",
        "no",
        "off",
    }:
        print("ingestion: HTTP trigger API disabled (CF_INGEST_HTTP_ENABLED)")
        return None
    try:
        import uvicorn  # noqa: PLC0415

        from ingestion.http_api import create_trigger_app  # noqa: PLC0415
    except ImportError as exc:
        print(f"ingestion: HTTP trigger API unavailable ({exc})")
        return None

    host = os.environ.get("CF_INGEST_HTTP_HOST", "0.0.0.0")  # noqa: S104
    port = int(os.environ.get("CF_INGEST_HTTP_PORT", "8092"))
    app = create_trigger_app(client, registry, registrations)
    config = uvicorn.Config(app, host=host, port=port, log_level="info")
    server = uvicorn.Server(config)
    print(f"ingestion: HTTP trigger API on {host}:{port} (POST /v1/trigger)")
    return asyncio.create_task(server.serve())


#: Periodic auto-ingest schedule interval (seconds). 15 min by default.
DEFAULT_SCHEDULE_INTERVAL_SECONDS = 900


async def _maybe_reconcile_schedules(  # pragma: no cover - requires Temporal
    client: object, registrations: list[Any]
) -> None:
    """Ensure a Temporal Schedule per corpus so ingestion self-refreshes.

    On by default (``CF_INGEST_SCHEDULE_ENABLED``); interval via
    ``CF_INGEST_SCHEDULE_INTERVAL_S``. The synthetic demo corpus is excluded.
    Best-effort: a scheduling failure logs and is swallowed so the worker still
    serves manual and already-scheduled runs.
    """
    if os.environ.get("CF_INGEST_SCHEDULE_ENABLED", "true").strip().lower() in {
        "0",
        "false",
        "no",
        "off",
    }:
        print("ingestion: auto-ingest schedules disabled (CF_INGEST_SCHEDULE_ENABLED)")
        return
    from datetime import timedelta  # noqa: PLC0415

    from ingestion.demo import DEMO_CONNECTOR  # noqa: PLC0415
    from ingestion.scheduler import reconcile_schedules  # noqa: PLC0415

    interval_s = int(
        os.environ.get(
            "CF_INGEST_SCHEDULE_INTERVAL_S", DEFAULT_SCHEDULE_INTERVAL_SECONDS
        )
    )
    try:
        results = await reconcile_schedules(
            client,
            registrations,
            interval=timedelta(seconds=interval_s),
            exclude_connectors=frozenset({DEMO_CONNECTOR}),
        )
    except Exception as exc:  # never let scheduling stop the worker
        print(f"ingestion: schedule reconciliation failed (ignored): {exc}")
        return
    created = sum(1 for r in results if r.created)
    updated = sum(1 for r in results if getattr(r, "updated", False))
    print(
        f"ingestion: reconciled {len(results)} auto-ingest schedule(s) "
        f"(interval={interval_s}s, {created} newly created + backfilled, "
        f"{updated} re-paced)"
    )


async def _maybe_reconcile_runs(  # pragma: no cover - requires Temporal
    client: object, reporter: Any, connections: list[Any]
) -> None:
    """Close console runs stranded at ``running`` after their workflow closed.

    Self-heals the orphan case (e.g. a Temporal ``terminate`` skips the
    activity's in-line ``finish`` report). On by default; disable with
    ``CF_INGEST_RUN_RECONCILE_ENABLED=false``. Cadence follows the reconcile
    loop (``CF_INGEST_RECONCILE_INTERVAL_S``). Best-effort: any failure logs and
    is swallowed so it can never disturb a live ingest.
    """
    if reporter is None:
        return
    if os.environ.get("CF_INGEST_RUN_RECONCILE_ENABLED", "true").strip().lower() in {
        "0",
        "false",
        "no",
        "off",
    }:
        return
    from ingestion.run_reconciler import reconcile_orphaned_runs  # noqa: PLC0415

    try:
        summary = await reconcile_orphaned_runs(
            client,  # type: ignore[arg-type]
            reporter,
            connections=connections,
        )
    except Exception as exc:  # never let reconciliation stop the worker/loop
        print(f"ingestion: run reconcile failed (ignored): {exc}")
        return
    if summary.closed:
        print(
            f"ingestion: run reconcile — closed {summary.closed} orphaned run(s) "
            f"of {summary.checked} running (converged to Temporal's terminal state)"
        )


#: How often the background loop re-reads connections + reconciles (seconds).
DEFAULT_RECONCILE_INTERVAL_SECONDS = 60


def _spawn_reconcile_loop(  # pragma: no cover - requires Temporal
    client: object,
    *,
    registry: Any,
    plugins: dict[str, Any],
    resolver: Any,
    base: str,
    reporter: Any = None,
) -> asyncio.Task[None] | None:
    """Start the periodic reconcile loop unless disabled.

    Off switch: ``CF_INGEST_RECONCILE_ENABLED=false``. Cadence:
    ``CF_INGEST_RECONCILE_INTERVAL_S`` (default 60s).
    """
    if os.environ.get("CF_INGEST_RECONCILE_ENABLED", "true").strip().lower() in {
        "0",
        "false",
        "no",
        "off",
    }:
        print("ingestion: periodic reconcile disabled (CF_INGEST_RECONCILE_ENABLED)")
        return None
    interval_s = int(
        os.environ.get(
            "CF_INGEST_RECONCILE_INTERVAL_S", DEFAULT_RECONCILE_INTERVAL_SECONDS
        )
    )
    print(f"ingestion: periodic reconcile every {interval_s}s")
    return asyncio.create_task(
        _reconcile_loop(
            client,
            registry=registry,
            plugins=plugins,
            resolver=resolver,
            base=base,
            interval_s=interval_s,
            reporter=reporter,
        )
    )


async def _reconcile_loop(  # pragma: no cover - requires Temporal
    client: object,
    *,
    registry: Any,
    plugins: dict[str, Any],
    resolver: Any,
    base: str,
    interval_s: int,
    reporter: Any = None,
) -> None:
    """Re-read connections, refresh the live registry, reconcile schedules.

    Best-effort per tick: any error (control-plane blip, one bad corpus) is
    logged and the loop keeps going. New corpora are registered into the SAME
    registry the worker's activities resolve against, so a connection created
    after boot becomes ingestible — and gets a schedule + immediate backfill —
    without a worker restart.
    """
    from ingestion.bootstrap import build_registry, fetch_connections  # noqa: PLC0415

    while True:
        await asyncio.sleep(interval_s)
        try:
            connections = await fetch_connections(base)
            _registry, registrations = await build_registry(
                memory=registry.memory,
                connections=connections,
                plugins=plugins,
                secret_resolver=resolver,
                registry=registry,
            )
            await _maybe_reconcile_schedules(client, registrations)
            # Converge any console runs stranded at 'running' whose Temporal
            # workflow has since closed (orphan self-heal).
            await _maybe_reconcile_runs(client, reporter, connections)
            print(
                f"ingestion: reconcile tick — {len(connections)} connection(s), "
                f"{len(registrations)} corpus/corpora live"
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # keep the loop alive across transient failures
            print(f"ingestion: reconcile tick failed (ignored): {exc}")


def _parse_kv(args: list[str]) -> dict[str, str]:
    """Parse ``--key value`` pairs (and bare ``--flag``) into a dict."""
    opts: dict[str, str] = {}
    i = 0
    while i < len(args):
        tok = args[i]
        if tok.startswith("--"):
            key = tok[2:]
            if i + 1 < len(args) and not args[i + 1].startswith("--"):
                opts[key] = args[i + 1]
                i += 2
                continue
            opts[key] = "true"
        i += 1
    return opts


async def _resolve_connector_version(
    *, connector: str, tenant: str, base: str
) -> str | None:
    """Best-effort *real* connector version for a ``--trigger`` run.

    ``--trigger`` used to hardcode ``0.0.0``, which then showed on the console
    run row even though the ingested records carried the connection's true
    version. Resolve it the same way the worker does, in priority order:

    1. The control-plane connection's ``package_version`` (what the tenant is
       pinned to — and exactly what ingested records are stamped with).
    2. The installed plugin's self-declared ``spec().version`` (the running
       wheel's truth) as a fallback when the control-plane can't be reached.

    Returns ``None`` only when neither source resolves (the caller then keeps
    the CLI default), so a version lookup can never block a run.
    """
    from ingestion.bootstrap import (  # noqa: PLC0415
        discover_plugins,
        fetch_connections,
    )

    try:
        conns = await fetch_connections(base, tenant=tenant, package=connector)
        for conn in conns:
            if conn.connector == connector:
                return conn.connector_version
    except Exception as exc:  # never let version lookup break a trigger
        print(
            f"ingestion: version lookup via control-plane failed (ignored): {exc}",
            file=sys.stderr,
        )

    try:
        cls = discover_plugins().get(connector)
        if cls is not None:
            pkg = await cls().spec()
            return str(pkg.version)
    except Exception as exc:  # fall through to the caller's default
        print(
            f"ingestion: version lookup via plugin spec failed (ignored): {exc}",
            file=sys.stderr,
        )
    return None


async def _trigger(args: list[str]) -> None:  # pragma: no cover - live Temporal
    from ingestion.bootstrap import control_plane_url  # noqa: PLC0415
    from ingestion.durable import IngestRequest  # noqa: PLC0415
    from ingestion.temporal_worker import (  # noqa: PLC0415
        INGEST_TASK_QUEUE,
        IngestCorpusWorkflow,
        connect,
    )

    opts = _parse_kv(args)
    hb = opts.get("heartbeat-timeout")
    mode = opts.get("mode", "backfill")
    if mode not in {"backfill", "delta", "auto"}:
        mode = "backfill"
    connector = opts.get("connector", "demo")
    tenant = opts.get("tenant", "dev")
    # Honour an explicit --connector-version; otherwise resolve the real one
    # (control-plane connection → installed plugin spec) so the run row no
    # longer defaults to a meaningless 0.0.0.
    version = opts.get("connector-version")
    if not version:
        version = (
            await _resolve_connector_version(
                connector=connector, tenant=tenant, base=control_plane_url()
            )
            or "0.0.0"
        )
    request = IngestRequest(
        tenant=tenant,
        connector=connector,
        connector_version=version,
        corpus=opts.get("corpus", "docs"),
        mode=mode,  # type: ignore[arg-type]
        since=opts.get("since"),
        heartbeat_timeout_seconds=int(hb) if hb else None,
    )
    # Deterministic id resumes the SAME run across worker restarts; a suffix
    # lets you launch a fresh run without colliding with a completed one.
    workflow_id = request.temporal_id()
    if suffix := opts.get("run-suffix"):
        workflow_id = f"{workflow_id}.{suffix}"

    target = os.environ.get("TEMPORAL_TARGET", "localhost:7233")
    namespace = os.environ.get("TEMPORAL_NAMESPACE", "default")
    client = await connect(target, namespace=namespace)
    handle = await client.start_workflow(
        IngestCorpusWorkflow.run,
        request,
        id=workflow_id,
        task_queue=INGEST_TASK_QUEUE,
    )
    print(
        f"ingestion: started workflow id={workflow_id} "
        f"({request.connector}/{request.corpus} tenant={request.tenant} "
        f"mode={request.mode} heartbeat_timeout={request.heartbeat_timeout_seconds}); "
        f"awaiting result — this survives worker restarts"
    )
    result = await handle.result()
    print(f"ingestion: workflow completed: {result.model_dump_json()}")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=os.environ.get("CF_LOG_LEVEL", "INFO"))
    args = list(sys.argv[1:] if argv is None else argv)
    if "--check" in args:
        return _check()
    if "--list" in args:
        asyncio.run(_list())
        return 0
    if "--trigger" in args:
        rest = args[args.index("--trigger") + 1 :]
        asyncio.run(_trigger(rest))
        return 0
    asyncio.run(_serve())
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
