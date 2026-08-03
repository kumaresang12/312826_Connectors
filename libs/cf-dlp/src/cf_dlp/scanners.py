"""Scanner protocol and the shipped baseline scanners.

A ``Scanner`` is anything with a ``scan(text) -> Iterable[ScanHit]``
method. This keeps the interface trivial to satisfy from a regex
table, a lookup service, or an ML classifier -- the profile layer
(see :mod:`cf_dlp.profiles`) turns hits into an ``Action`` after the
scanner has done its work.

The baseline :class:`RegexScanner` covers the requirements-doc P-16
"PII / PHI / financial" checklist enough to prove the plumbing.
Enterprise-grade coverage is expected to plug in as an additional
scanner via :class:`CompositeScanner`, not to replace the baseline.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from cf_core.residency import DataClass

from cf_dlp.models import ScanHit
from cf_dlp.redaction import mask_sample


@runtime_checkable
class Scanner(Protocol):
    """The single method every DLP scanner must expose."""

    def scan(self, text: str) -> Iterable[ScanHit]:  # pragma: no cover - protocol
        ...


# ---------------------------------------------------------------------------
# Regex baseline
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RegexRule:
    """A single named regex rule.

    ``replacement`` may reference a placeholder like ``"[EMAIL]"``;
    :func:`cf_dlp.redaction.redact` substitutes the whole span with
    this string.
    """

    name: str
    pattern: re.Pattern[str]
    data_class: DataClass
    replacement: str = "[REDACTED]"


# The default rule pack. Deliberately narrow -- these are the classes
# the requirements doc calls out for the P-16 baseline. Anything
# fancier belongs in a supplementary scanner registered alongside.
DEFAULT_RULES: tuple[RegexRule, ...] = (
    RegexRule(
        name="email",
        pattern=re.compile(
            r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
        ),
        data_class=DataClass.PII,
        replacement="[EMAIL]",
    ),
    RegexRule(
        name="us_ssn",
        # 3-2-4 with hyphens; requires word boundaries so we don't
        # match inside longer digit runs.
        pattern=re.compile(r"\b(?!000|666)(?:[0-9]{3})-(?!00)[0-9]{2}-(?!0000)[0-9]{4}\b"),
        data_class=DataClass.PII,
        replacement="[SSN]",
    ),
    RegexRule(
        name="credit_card",
        # 13-19 digits, optional single-space or hyphen separators
        # after every four digits. Not Luhn-validated -- that's a
        # supplementary scanner's job.
        pattern=re.compile(
            r"\b(?:\d[ -]?){12,18}\d\b"
        ),
        data_class=DataClass.PII,
        replacement="[CARD]",
    ),
    RegexRule(
        name="iban",
        pattern=re.compile(r"\b[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}\b"),
        data_class=DataClass.PII,
        replacement="[IBAN]",
    ),
    RegexRule(
        name="us_phone",
        pattern=re.compile(
            r"\b(?:\+?1[-.\s]?)?\(?[2-9][0-9]{2}\)?[-.\s]?[0-9]{3}[-.\s]?[0-9]{4}\b"
        ),
        data_class=DataClass.PII,
        replacement="[PHONE]",
    ),
    RegexRule(
        name="us_medical_record_number",
        # Common MRN shape: "MRN" or "mrn:" followed by 5-10 digits.
        pattern=re.compile(r"\bMRN[:# ]?\s?[0-9]{5,10}\b", re.IGNORECASE),
        data_class=DataClass.PHI,
        replacement="[MRN]",
    ),
    RegexRule(
        name="gxp_batch_id",
        # Batch-record identifiers are treated as GxP-controlled data
        # per the requirements doc's residency matrix.
        pattern=re.compile(r"\bBATCH-[A-Z0-9]{6,12}\b"),
        data_class=DataClass.GXP,
        replacement="[BATCH]",
    ),
)


class RegexScanner:
    """Scan text against a fixed table of :class:`RegexRule`.

    Rules are applied in declaration order; :func:`redact` merges
    overlapping spans, so a slight rule overlap is safe.
    """

    def __init__(self, rules: Sequence[RegexRule] = DEFAULT_RULES) -> None:
        self._rules: tuple[RegexRule, ...] = tuple(rules)

    @property
    def rules(self) -> tuple[RegexRule, ...]:
        return self._rules

    def scan(self, text: str) -> Iterable[ScanHit]:
        if not text:
            return ()
        hits: list[ScanHit] = []
        for rule in self._rules:
            for match in rule.pattern.finditer(text):
                hits.append(
                    ScanHit(
                        rule=rule.name,
                        data_class=rule.data_class,
                        start=match.start(),
                        end=match.end(),
                        sample=mask_sample(match.group(0)),
                        replacement=rule.replacement,
                    )
                )
        return hits


class CompositeScanner:
    """Fan out to several scanners and merge their hits.

    Order-preserving: hits from earlier scanners appear first.
    Callers should still hand the result to :func:`redact` which
    handles overlap merging.
    """

    def __init__(self, scanners: Sequence[Scanner]) -> None:
        self._scanners: tuple[Scanner, ...] = tuple(scanners)

    def scan(self, text: str) -> Iterable[ScanHit]:
        merged: list[ScanHit] = []
        for scanner in self._scanners:
            merged.extend(scanner.scan(text))
        return merged


__all__ = [
    "CompositeScanner",
    "DEFAULT_RULES",
    "RegexRule",
    "RegexScanner",
    "Scanner",
]
