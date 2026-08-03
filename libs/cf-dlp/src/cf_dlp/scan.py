"""Top-level scan helpers.

These are what callers -- the runtime worker, the northbound plane,
the ingestion service -- import. They tie together a
:class:`Scanner`, a :class:`DlpProfile`, and (for
:func:`scan_record`) the record's declared sensitivity.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cf_core.residency import DataClass

from cf_dlp.models import Action, ScanHit, ScanVerdict
from cf_dlp.profiles import DlpProfile
from cf_dlp.redaction import redact
from cf_dlp.scanners import RegexScanner, Scanner


def _collect_hits(text: str, scanner: Scanner) -> list[ScanHit]:
    hits = list(scanner.scan(text))
    hits.sort(key=lambda h: (h.start, h.end))
    return hits


def scan_payload(
    payload: str,
    *,
    profile: DlpProfile,
    scanner: Scanner | None = None,
    declared: frozenset[DataClass] = frozenset(),
) -> ScanVerdict:
    """Scan a text payload and resolve the profile's action.

    ``declared`` is the record's already-known sensitivity (e.g. from
    an ingestion label). The profile takes the strictest action
    across declared + discovered data classes, so a record labelled
    PHI at ingest triggers REFUSE even if the scanner finds nothing.
    """

    scanner = scanner or RegexScanner()
    hits = _collect_hits(payload, scanner)
    discovered: frozenset[DataClass] = frozenset(h.data_class for h in hits)
    data_classes = declared | discovered
    action = profile.resolve(data_classes)

    if action == Action.REFUSE:
        return ScanVerdict(
            action=Action.REFUSE,
            hits=tuple(hits),
            data_classes=data_classes,
            redacted="",
            reason=_reason_for(action, data_classes, profile),
        )
    if action == Action.REDACT:
        return ScanVerdict(
            action=Action.REDACT,
            hits=tuple(hits),
            data_classes=data_classes,
            redacted=redact(payload, hits),
            reason=_reason_for(action, data_classes, profile),
        )
    return ScanVerdict(
        action=Action.ALLOW,
        hits=tuple(hits),
        data_classes=data_classes,
        redacted=payload,
        reason="",
    )


def scan_record(
    record: Mapping[str, Any],
    *,
    profile: DlpProfile,
    scanner: Scanner | None = None,
    text_fields: tuple[str, ...] = (),
    declared: frozenset[DataClass] = frozenset(),
) -> ScanVerdict:
    """Scan every text-valued field of ``record``.

    ``text_fields`` narrows the scan; empty means "every string
    value". The returned verdict's ``redacted`` field is JSON-ish
    (``repr(dict)`` is not what callers want) so we surface only the
    combined text stream. Callers wanting a per-field redaction can
    call :func:`scan_payload` per field instead.
    """

    keys = text_fields or tuple(
        k for k, v in record.items() if isinstance(v, str)
    )
    joined = "\n".join(str(record.get(k, "")) for k in keys)
    return scan_payload(
        joined, profile=profile, scanner=scanner, declared=declared
    )


def _reason_for(
    action: Action,
    data_classes: frozenset[DataClass],
    profile: DlpProfile,
) -> str:
    labels = ",".join(sorted(dc.value for dc in data_classes))
    return f"profile={profile.name} action={action.value} data_classes={labels}"


__all__ = ["scan_payload", "scan_record"]
