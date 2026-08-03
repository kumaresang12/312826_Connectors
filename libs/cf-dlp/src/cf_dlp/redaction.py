"""Deterministic span-based redaction.

The scanner returns hits with half-open ``[start, end)`` spans; this
module produces the safe payload. Kept separate from the scanner so
it can be reused when a caller wants to redact based on hits from
somewhere else (e.g. an ML classifier that hands us spans directly).
"""

from __future__ import annotations

from collections.abc import Iterable

from cf_dlp.models import ScanHit


def redact(text: str, hits: Iterable[ScanHit]) -> str:
    """Return ``text`` with every hit's span replaced by its
    ``replacement``.

    Overlapping spans are merged (the earlier hit's replacement
    wins); this keeps the output stable even when two rules match
    the same substring.
    """

    ordered = sorted(hits, key=lambda h: (h.start, h.end))
    if not ordered:
        return text

    # Merge overlaps.
    merged: list[ScanHit] = [ordered[0]]
    for hit in ordered[1:]:
        last = merged[-1]
        if hit.start < last.end:
            # Extend the last span but keep last's replacement.
            if hit.end > last.end:
                merged[-1] = last.model_copy(update={"end": hit.end})
            continue
        merged.append(hit)

    parts: list[str] = []
    cursor = 0
    for hit in merged:
        if hit.start > cursor:
            parts.append(text[cursor : hit.start])
        parts.append(hit.replacement)
        cursor = hit.end
    if cursor < len(text):
        parts.append(text[cursor:])
    return "".join(parts)


def mask_sample(match: str, keep: int = 2) -> str:
    """Return an audit-safe excerpt of a raw match.

    Keeps up to ``keep`` characters from each end and masks the
    middle so the sample can appear in logs without leaking the raw
    PII value. Short matches are fully masked.
    """

    if len(match) <= keep * 2:
        return "*" * len(match)
    return f"{match[:keep]}{'*' * (len(match) - keep * 2)}{match[-keep:]}"


__all__ = ["mask_sample", "redact"]
