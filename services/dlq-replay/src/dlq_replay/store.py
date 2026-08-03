"""Store for DLQ entries.

The store is deliberately backend-agnostic. Slice 5.5 ships an
in-memory store; the Kafka consumer (``consumer.py``) turns every
message it reads into an ``ingest_envelope`` call, so the admin
surface is identical whether the entries were pushed in-process or
came off a broker.
"""

from __future__ import annotations

import asyncio
import json
from typing import Protocol, runtime_checkable

from cf_dlp import Action, DlpProfile, Scanner, scan_payload
from runtime_worker import RunRequest, RunResult

from dlq_replay.models import DLQEntry, DLQStatus


def make_entry_id(request: RunRequest) -> str:
    """Stable id: ``{connector}:{run_id}``.

    Idempotent under duplicate DLQ deliveries (which happen naturally
    with at-least-once producers) — the store treats a second ingest
    of the same id as an increment on ``receive_count``, not a new row.
    """
    return f"{request.connector}:{request.run_id}"


@runtime_checkable
class DLQStore(Protocol):
    async def put(self, entry: DLQEntry) -> None: ...

    async def get(self, entry_id: str) -> DLQEntry | None: ...

    async def list(
        self,
        *,
        tenant: str | None = None,
        connector: str | None = None,
        status: DLQStatus | None = None,
        limit: int = 100,
    ) -> list[DLQEntry]: ...

    async def update(self, entry: DLQEntry) -> None: ...

    async def size(self) -> int: ...


class InMemoryDLQStore:
    """Bounded, insertion-ordered store.

    Bounded by ``capacity``: when exceeded, the OLDEST *terminal* entry
    (replayed or discarded) is evicted first, and only if there are none
    do we evict the oldest pending. That keeps operators from losing an
    unhandled poison record just because a bunch of replays came through.
    """

    __slots__ = ("_capacity", "_entries", "_lock")

    def __init__(self, capacity: int = 10_000) -> None:
        if capacity < 0:
            raise ValueError("capacity must be >= 0 (0 disables the bound)")
        self._capacity = capacity
        self._entries: dict[str, DLQEntry] = {}
        self._lock = asyncio.Lock()

    async def put(self, entry: DLQEntry) -> None:
        async with self._lock:
            existing = self._entries.get(entry.id)
            if existing is not None:
                # Duplicate delivery — keep the original ``received_at``
                # so operators see when the record first landed. Refresh
                # the payload in case the retry attempt count is higher.
                existing.request = entry.request
                existing.result = entry.result
                return
            self._entries[entry.id] = entry
            self._evict_if_full_locked()

    async def get(self, entry_id: str) -> DLQEntry | None:
        return self._entries.get(entry_id)

    async def list(
        self,
        *,
        tenant: str | None = None,
        connector: str | None = None,
        status: DLQStatus | None = None,
        limit: int = 100,
    ) -> list[DLQEntry]:
        if limit <= 0:
            return []
        out: list[DLQEntry] = []
        # Iterate the dict directly — Python 3.7+ guarantees insertion
        # order, which is the order operators want when scanning the DLQ.
        for e in self._entries.values():
            if tenant is not None and e.tenant != tenant:
                continue
            if connector is not None and e.connector != connector:
                continue
            if status is not None and e.status is not status:
                continue
            out.append(e)
            if len(out) >= limit:
                break
        return out

    async def update(self, entry: DLQEntry) -> None:
        # In-place — the caller already has the model and mutated it.
        # We just keep the store's map consistent with the entry id.
        self._entries[entry.id] = entry

    async def size(self) -> int:
        return len(self._entries)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _evict_if_full_locked(self) -> None:
        if self._capacity == 0 or len(self._entries) <= self._capacity:
            return
        # Prefer evicting a terminal entry over a pending one.
        for key, entry in self._entries.items():
            if entry.status is not DLQStatus.PENDING:
                del self._entries[key]
                return
        # No terminals — evict the oldest overall.
        oldest_key = next(iter(self._entries))
        del self._entries[oldest_key]


# ---------------------------------------------------------------------------
# Ingest helper
# ---------------------------------------------------------------------------


def scan_dlq_records(
    result: RunResult,
    *,
    scanner: Scanner,
    profile: DlpProfile,
) -> tuple[RunResult, Action, tuple[str, ...]]:
    """Scan every string field of every record; return the safe copy.

    * ``ALLOW`` -- the returned ``RunResult`` is the same instance.
    * ``REDACT`` -- returns a copy with each string value replaced
      by its per-value redacted variant. ``error_message`` is also
      redacted.
    * ``REFUSE`` -- returns a copy with ``records=[]`` and an
      ``error_message`` that names the DLP reason without leaking
      the raw payload. Replaying such an entry intentionally emits
      nothing.

    Returns ``(safe_result, action, data_classes_tuple)`` so the
    caller can stamp the DLQ entry.
    """
    data_classes: set[str] = set()
    strictest = Action.ALLOW

    def _walk(value: object) -> object:
        nonlocal strictest
        if isinstance(value, str):
            verdict = scan_payload(value, profile=profile, scanner=scanner)
            for dc in verdict.data_classes:
                data_classes.add(dc.value)
            if verdict.action == Action.REFUSE:
                strictest = Action.REFUSE
                return "[REFUSED]"
            if verdict.action == Action.REDACT:
                if strictest == Action.ALLOW:
                    strictest = Action.REDACT
                return verdict.redacted
            return value
        if isinstance(value, dict):
            return {k: _walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [_walk(v) for v in value]
        return value

    scanned_records = [_walk(rec) for rec in result.records]
    scanned_error = (
        _walk(result.error_message)
        if result.error_message is not None
        else result.error_message
    )

    if strictest == Action.ALLOW:
        return result, Action.ALLOW, tuple(sorted(data_classes))

    if strictest == Action.REFUSE:
        safe = result.model_copy(
            update={
                "records": [],
                "error_message": (
                    f"[DLP-REFUSED profile={profile.name} "
                    f"data_classes={','.join(sorted(data_classes))}]"
                ),
            }
        )
        return safe, Action.REFUSE, tuple(sorted(data_classes))

    safe = result.model_copy(
        update={
            "records": scanned_records,
            "error_message": scanned_error,
        }
    )
    return safe, Action.REDACT, tuple(sorted(data_classes))


async def ingest_envelope(
    store: DLQStore,
    payload: bytes,
    *,
    dlp_scanner: Scanner | None = None,
    dlp_profile: DlpProfile | None = None,
) -> DLQEntry:
    """Decode a DLQ Kafka message and insert it into ``store``.

    The envelope format matches ``runtime_worker.kafka.encode_dlq``
    exactly: a JSON object with ``request`` and ``result`` keys, each
    a full ``model_dump(mode="json")`` of the corresponding runtime
    model. Reusing those models here (rather than reparsing) means the
    two services can never disagree on the wire schema.

    Phase 12 (P-16). If ``dlp_scanner`` + ``dlp_profile`` are supplied
    the ``RunResult`` is scanned before persistence; the returned
    entry carries the verdict.
    """
    doc = json.loads(payload.decode("utf-8"))
    if not isinstance(doc, dict) or "request" not in doc or "result" not in doc:
        raise ValueError("DLQ envelope must be an object with 'request' and 'result'")
    request = RunRequest.model_validate(doc["request"])
    result = RunResult.model_validate(doc["result"])

    dlp_action: str | None = None
    dlp_data_classes: tuple[str, ...] = ()
    if dlp_scanner is not None and dlp_profile is not None:
        result, verdict_action, dlp_data_classes = scan_dlq_records(
            result, scanner=dlp_scanner, profile=dlp_profile
        )
        dlp_action = verdict_action.value

    entry = DLQEntry(
        id=make_entry_id(request),
        tenant=request.tenant,
        connector=request.connector,
        capability=request.capability,
        request=request,
        result=result,
        dlp_action=dlp_action,
        dlp_data_classes=dlp_data_classes,
    )
    await store.put(entry)
    return entry


__all__ = [
    "DLQStore",
    "InMemoryDLQStore",
    "ingest_envelope",
    "make_entry_id",
    "scan_dlq_records",
]