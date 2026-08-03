"""Sensitivity classifier -- source labels first, DLP fallback.

Phase 13 requires each ingested record to carry an authoritative
:class:`~cf_core.residency.DataClass`. Source systems already tell us
most of the story:

* SharePoint / OneDrive emit **MIP sensitivity labels** as a
  ``sensitivity`` header (``Public``, ``Internal``, ``Confidential``,
  ``Highly Confidential``, ``Restricted``); we honour those verbatim.
* ServiceNow's ``kb_knowledge`` table splits corpora by
  ``kb_knowledge_base`` -- a name convention doc-authored by KB
  admins. The mapping is per-tenant configuration; we take it as a
  plain ``dict``.
* Confluence uses space keys similarly; also a per-tenant map.

If none of those apply, we fall back to a regex scan via
:mod:`cf_dlp` and use the *strictest* :class:`DataClass` found. When
the scanner is clean too, we return the manifest's
``sensitivity_default`` -- which is exactly what
:class:`~cf_core.ingestion.IngestionSpec` was designed to supply.

The classifier is deliberately not a service: it is a pure function
of (record, config). The ingestion service calls it inside its
Temporal activity so the verdict is captured in the same audit log
line as the record.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cf_core.residency import DataClass
from cf_dlp import RegexScanner, Scanner, scan_payload
from cf_dlp.profiles import PROFILE_SHADOW, DlpProfile
from pydantic import BaseModel, ConfigDict, Field

# Strictness order -- higher = stricter. When we merge multiple signals
# we pick the max on this axis. Anything not listed pins to INTERNAL.
_STRICTNESS: dict[DataClass, int] = {
    DataClass.PUBLIC: 0,
    DataClass.INTERNAL: 1,
    DataClass.CONFIDENTIAL: 2,
    DataClass.RESTRICTED: 3,
    DataClass.PII: 4,
    DataClass.PHI: 5,
    DataClass.GXP: 6,
}


# MIP sensitivity label -> DataClass. Names are case-insensitive.
_MIP_LABELS: dict[str, DataClass] = {
    "public": DataClass.PUBLIC,
    "internal": DataClass.INTERNAL,
    "confidential": DataClass.CONFIDENTIAL,
    "highly confidential": DataClass.RESTRICTED,
    "restricted": DataClass.RESTRICTED,
}


class SensitivityConfig(BaseModel):
    """Per-connector configuration for :func:`classify`.

    * ``acl_label_map`` -- lookup from an ACL-scope string (e.g. a
      ``kb_knowledge_base`` name or a SharePoint site path) to a
      :class:`DataClass`. Authored per-tenant, per-connector.
    * ``label_header_field`` -- record field carrying a source-provided
      sensitivity label (e.g. ``sensitivity`` for MIP, or a custom
      ServiceNow column). ``None`` disables label-first lookup.
    * ``default`` -- fallback when neither label nor DLP scan produces
      a verdict. Wired to :attr:`IngestionSpec.sensitivity_default` by
      the ingestion service.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    acl_label_map: Mapping[str, DataClass] = Field(default_factory=dict)
    label_header_field: str | None = Field(default="sensitivity")
    default: DataClass = Field(default=DataClass.INTERNAL)


class SensitivityVerdict(BaseModel):
    """Authoritative sensitivity assignment for one record.

    ``sources`` lists every signal that voted, in order of consideration.
    The audit log records this so an operator can reconstruct why a
    particular record was tagged PHI vs INTERNAL.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    data_class: DataClass
    sources: tuple[str, ...]


def _pick_strictest(candidates: list[DataClass]) -> DataClass:
    return max(candidates, key=lambda dc: _STRICTNESS.get(dc, -1))


def _label_from_header(value: Any) -> DataClass | None:
    if not isinstance(value, str):
        return None
    key = value.strip().lower()
    return _MIP_LABELS.get(key)


def _label_from_acl(
    record: Mapping[str, Any],
    *,
    acl_field: str | None,
    label_map: Mapping[str, DataClass],
) -> DataClass | None:
    if not acl_field or not label_map:
        return None
    raw = record.get(acl_field)
    if not isinstance(raw, str):
        return None
    return label_map.get(raw)


def classify(
    record: Mapping[str, Any],
    body: str,
    *,
    acl_field: str | None,
    config: SensitivityConfig,
    scanner: Scanner | None = None,
    profile: DlpProfile | None = None,
    declared: DataClass | None = None,
) -> SensitivityVerdict:
    """Assign an authoritative :class:`DataClass` to *record*.

    Signals are consulted in order:

    0. ``declared`` -- a verdict an upstream stage already reached.
    1. ``config.label_header_field`` on the record (MIP-shaped label).
    2. ``acl_field`` looked up in ``config.acl_label_map`` (per-tenant
       KB / space / site mapping).
    3. Regex-based DLP scan over the rendered ``body``.

    The verdict is the *strictest* :class:`DataClass` from any signal
    that fired; when none fire, ``config.default`` is used.

    ``declared`` exists because a pipeline can classify records *before*
    its DLP step redacts them (Pipeline plane P5). By the time those
    records reach ingestion the regex evidence is gone, so signal 3
    would find nothing and a genuinely PII document would be stored as
    ``INTERNAL`` -- governance weakening the label it was added to
    protect. Passing the earlier verdict in as a signal (rather than as
    ``config.default``, which only applies when *nothing* fires) makes
    the merge monotonic: a later stage can raise the class, never lower
    it.
    """

    candidates: list[DataClass] = []
    sources: list[str] = []

    if declared is not None:
        candidates.append(declared)
        sources.append("declared")

    if config.label_header_field:
        header_dc = _label_from_header(record.get(config.label_header_field))
        if header_dc is not None:
            candidates.append(header_dc)
            sources.append(f"header:{config.label_header_field}")

    acl_dc = _label_from_acl(
        record, acl_field=acl_field, label_map=config.acl_label_map
    )
    if acl_dc is not None:
        candidates.append(acl_dc)
        sources.append(f"acl:{acl_field}")

    # DLP scan runs unconditionally: even a labelled record may carry
    # cross-class content (e.g. an "Internal" doc that pastes an SSN).
    dlp_scanner = scanner or RegexScanner()
    # SHADOW profile: we only want the discovered data classes, not an
    # action verdict. The action is not consumed here -- the ingestion
    # service will call scan_payload again with the tenant's real
    # profile when it needs to decide REFUSE / REDACT.
    dlp_profile = profile or PROFILE_SHADOW
    verdict = scan_payload(body, profile=dlp_profile, scanner=dlp_scanner)
    for dc in verdict.data_classes:
        candidates.append(dc)
    if verdict.data_classes:
        sources.append("dlp:regex")

    if not candidates:
        return SensitivityVerdict(
            data_class=config.default,
            sources=("default",),
        )

    return SensitivityVerdict(
        data_class=_pick_strictest(candidates),
        sources=tuple(sources),
    )


__all__ = ["SensitivityConfig", "SensitivityVerdict", "classify"]
