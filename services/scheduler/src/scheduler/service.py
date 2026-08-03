"""SchedulerService — accepts run submissions with backpressure.

Flow
----
1. ``submit(request)`` receives a ``RunRequest`` from the caller
   (northbound HTTP layer in Phase 3; a test in Phase 2).
2. The service consults ``BucketStore.get_or_create`` for the
   ``(tenant, connector)`` key and attempts to consume one token.
3. On success, the request is handed to the wired ``Sink``
   (``runtime_worker.InMemoryBus`` in tests, ``KafkaSink`` in prod).
4. On failure, ``SchedulerRateLimited`` is raised with a
   ``retry_after_seconds`` hint derived from the bucket refill rate.

The service is deliberately transport-agnostic — there is no HTTP
here. Northbound Phase 3 wraps it in FastAPI; this slice ships the
core so the runtime plane is complete end-to-end without waiting on
Phase 3.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from cf_core.residency import ResidencyPolicy
from cf_dlp.errors import ResidencyViolationError
from cf_telemetry import QUOTA_CAPACITY, QUOTA_TOKENS
from runtime_worker import RunRequest

from scheduler.buckets import BucketStore, InMemoryBucketStore
from scheduler.pools import PoolSelector
from scheduler.quotas import QuotaRegistry, TenantQuota

_SERVICE = "scheduler"

# Signature of a residency lookup: given ``(connector, version)`` the
# caller returns the ``ResidencyPolicy`` declared by the connector
# package -- or ``None`` if the manifest omitted it. Kept as a bare
# callable so callers can back it by the in-memory package registry,
# a control-plane HTTP call, or a test fixture without inheritance.
ResidencyLookup = Callable[[str, str], Awaitable[ResidencyPolicy | None]]

class SchedulerRateLimited(Exception):
    """Raised when a submission is rejected by the rate limiter.

    Carries a ``retry_after_seconds`` hint derived from the bucket's
    refill rate — callers should back off at least that long before
    retrying.
    """

    def __init__(self, message: str, *, retry_after_seconds: float) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class SchedulerResidencyViolation(Exception):
    """Raised when a submission cannot land on a residency-compliant pool.

    A thin adapter around :class:`cf_dlp.ResidencyViolationError` so
    callers get a scheduler-namespaced type in tracebacks. The original
    error is preserved as ``__cause__`` for audit sinks.
    """

    def __init__(
        self,
        message: str,
        *,
        tenant: str,
        connector: str,
        wanted: tuple[str, ...],
        available: tuple[str, ...],
    ) -> None:
        super().__init__(message)
        self.tenant = tenant
        self.connector = connector
        self.wanted = wanted
        self.available = available


class _SinkLike:
    """Structural type alias for the sink shape the scheduler needs.

    We deliberately don't import ``runtime_worker.Sink`` and require
    the full Protocol — the scheduler only ever calls one method
    (``emit_result`` for accepted requests). This keeps the coupling
    minimal so the runtime-worker package can evolve without breaking
    the scheduler.
    """


class SchedulerService:
    """Backpressure gate + fan-out to the runtime worker's ingress.

    Parameters
    ----------
    accept:
        Async callable ``(RunRequest) -> None`` called for each
        accepted submission. In production this is a Kafka producer
        that publishes to ``cf.runs.{connector}``; in tests it's a
        list-append callback or ``InMemoryBus.submit``.
    store:
        Bucket registry. Defaults to ``InMemoryBucketStore()``.
    capacity, refill_rate:
        Default bucket parameters. Per-``(tenant, connector)`` overrides
        will land in a follow-up slice (needs a policy source).
    """

    __slots__ = (
        "_accept",
        "_capacity",
        "_pool_selector",
        "_quotas",
        "_refill_rate",
        "_residency_lookup",
        "_store",
    )

    def __init__(
        self,
        *,
        accept: object,  # Callable[[RunRequest], Awaitable[None]]
        store: BucketStore | None = None,
        quotas: QuotaRegistry | None = None,
        capacity: float = 10.0,
        refill_rate: float = 5.0,
        pool_selector: PoolSelector | None = None,
        residency_lookup: ResidencyLookup | None = None,
    ) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        if refill_rate <= 0:
            raise ValueError("refill_rate must be positive")
        self._accept = accept
        self._store = store if store is not None else InMemoryBucketStore()
        self._quotas = quotas
        self._capacity = capacity
        self._refill_rate = refill_rate
        self._pool_selector = pool_selector
        self._residency_lookup = residency_lookup

    async def submit(self, request: RunRequest) -> None:
        """Accept ``request`` or raise ``SchedulerRateLimited`` /
        ``SchedulerResidencyViolation``.

        Order matters: residency is enforced *before* the token
        bucket. A run that cannot land on any compliant pool must
        fail closed regardless of whether tokens are available.
        """
        # 1. Residency pinning (Phase 12). Only runs when the caller
        #    has wired both a lookup and a selector; otherwise the
        #    scheduler stays behaviourally identical to Phase 11.
        target_pool = await self._select_pool(request)
        if target_pool is not None and target_pool != request.target_pool:
            request = request.model_copy(update={"target_pool": target_pool})

        # 2. Rate limiting.
        key = self._bucket_key(request)
        capacity, refill_rate = await self._resolve_quota(
            request.tenant, request.connector
        )
        bucket = await self._store.get_or_create(
            key,
            capacity=capacity,
            refill_rate=refill_rate,
        )
        # Publish the configured capacity as a gauge so the KEDA / HPA
        # scrapers see per-tenant limits without another API round-trip.
        QUOTA_CAPACITY.labels(_SERVICE, request.tenant, request.connector).set(
            capacity
        )
        granted = await bucket.try_consume(1.0)
        # After the consume attempt, publish the resulting token count so
        # ``cf_scheduler_quota_tokens`` reflects post-op state.
        try:
            remaining = await bucket.available()
            QUOTA_TOKENS.labels(_SERVICE, request.tenant, request.connector).set(
                remaining
            )
        except Exception:  # pragma: no cover - defensive
            pass
        if not granted:
            # Suggest a wait long enough to refill one token; callers
            # should honour this hint (matches ``RateLimitedError`` in
            # the SDK error taxonomy).
            retry_after = 1.0 / refill_rate
            raise SchedulerRateLimited(
                f"rate limit exceeded for {key!r}",
                retry_after_seconds=retry_after,
            )
        await self._accept(request)  # type: ignore[operator]

    async def _select_pool(self, request: RunRequest) -> str | None:
        """Consult the pool selector; ``None`` if not wired.

        Raises :class:`SchedulerResidencyViolation` on a compliant-
        pool miss, wrapping the underlying
        :class:`ResidencyViolationError` so callers get a scheduler
        namespaced type.
        """
        if self._pool_selector is None:
            return None
        policy: ResidencyPolicy | None = None
        if self._residency_lookup is not None:
            policy = await self._residency_lookup(
                request.connector, request.connector_version
            )
        try:
            return await self._pool_selector.select(
                tenant=request.tenant,
                connector=request.connector,
                connector_version=request.connector_version,
                policy=policy,
            )
        except ResidencyViolationError as exc:
            raise SchedulerResidencyViolation(
                str(exc),
                tenant=exc.tenant,
                connector=exc.connector,
                wanted=exc.wanted,
                available=exc.available,
            ) from exc

    async def _resolve_quota(
        self, tenant: str, connector: str
    ) -> tuple[float, float]:
        """Return the effective (capacity, refill_rate) for a submission.

        Prefers per-tenant overrides from the ``QuotaRegistry``; falls
        back to the scheduler-wide defaults when either the registry is
        absent or the tenant has no entry.
        """
        if self._quotas is None:
            return self._capacity, self._refill_rate
        override = await self._quotas.get(tenant, connector)
        if override is None:
            return self._capacity, self._refill_rate
        return override.capacity, override.refill_rate

    # ------------------------------------------------------------------
    # Introspection helpers (tests + future metrics)
    # ------------------------------------------------------------------

    @property
    def store(self) -> BucketStore:
        return self._store

    @staticmethod
    def _bucket_key(request: RunRequest) -> str:
        return f"{request.tenant}:{request.connector}"


__all__ = [
    "ResidencyLookup",
    "SchedulerRateLimited",
    "SchedulerResidencyViolation",
    "SchedulerService",
]