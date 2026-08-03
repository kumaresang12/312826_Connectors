"""Governed transform steps for the pipeline fan-out — Pipeline plane, P5.

``docs/connectors/pipelines.md`` §3.3 promised that governance would be a
*pipeline step* rather than per-connector code. P1 persisted ``steps`` and
validated their shape; nothing ever executed them. This module is the engine
that does, and the two steps it ships:

* ``dlp``      — scan every text leaf of a record, redact or refuse.
* ``classify`` — assign an authoritative :class:`DataClass` per record.

Why these two, and not chunk / cite / ACL
-----------------------------------------
The five stages §3.3 lists are not peers. Chunking, citations and ACL scope
are properties of a *parsed document* — they need a body, a MIME type and a
tokenizer, which is why they live in the ingestion service and run over
``IngestedRecord``. A pipeline step runs over a raw connector record dict
(``{"number": "INC001", "short_description": "..."}``), where "chunk this"
has no meaning. DLP and classification are the two that *do* apply to a bare
record, and they are also the two that were missing everywhere except the
memory lane: before P5 a ``connection.write`` sink forwarded whatever PII the
source held straight into another system.

Why the steps are pure and synchronous
--------------------------------------
Two callers must produce **byte-identical** output from the same records: the
fan-out, and the P4 approval reconciler resuming a gated write. That write's
grant is bound to a digest of its rendered payloads, so if the resume pass
transformed records even slightly differently the digest would not match and
a human-approved write would fail closed. Re-running a pure function is
cheaper and less fragile than persisting a second copy of every record, so
determinism is the contract here: no clocks, no network, no randomness.

That is also why DLP runs in-process against :mod:`cf_dlp` rather than over
HTTP to ``services/dlp``. The service is a thin wrapper over the same
library; calling it would add a network dependency to the middle of a
governance decision, and a timeout would leave the engine unable to say
whether a record was safe. The ingestion lane made the same call for the same
reason.

Ordering, and the trap in it
----------------------------
Steps run in declared order, but each step sees the record **as it stands**
*and* the record **as it arrived**. Only ``classify`` uses the latter, and it
has to: classification is a property of the source data, so a ``classify``
declared after a ``dlp`` must still see the unredacted text or it would read
the redaction as an absence of sensitive content. That is the same weakening
described in :func:`cf_parse.classify`, one level down — and the reason the
engine keeps originals rather than trusting authors to order steps correctly.

Failure model
-------------
A step that cannot run is **not** skipped. A misconfigured governance step
means the run's guarantees are unknown, and delivering anyway would let a
pipeline bypass DLP by misspelling a profile name — so
:class:`StepError` aborts the whole fan-out and every sink is reported
failed. Per-*record* refusal is different and expected: a refused record is
dropped, its siblings continue, and the count is recorded.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from cf_core.residency import DataClass
from cf_dlp import Action, RegexScanner, Scanner, scan_payload
from cf_dlp.profiles import (
    PROFILE_PERMISSIVE,
    PROFILE_SHADOW,
    PROFILE_STRICT,
    DlpProfile,
)
from cf_parse import SensitivityConfig, classify

logger = logging.getLogger(__name__)

#: Profiles a pipeline may name, by the id the console shows.
PROFILES: dict[str, DlpProfile] = {
    "strict": PROFILE_STRICT,
    "permissive": PROFILE_PERMISSIVE,
    "shadow": PROFILE_SHADOW,
}

DEFAULT_PROFILE = "strict"

#: How deep to walk nested records looking for text. Connector records nest
#: (``{"assignee": {"email": "..."}}``), so a top-level-only scan would miss
#: the field most likely to hold PII. Bounded to match
#: :data:`control_plane_api.pipeline_mapping.MAX_DEPTH` — the same records,
#: the same reason.
MAX_DEPTH = 8

#: Longest joined body a classify step will scan. Classification only needs
#: enough text for a regex to fire; scanning an unbounded concatenation of
#: every field of every record would let one fat record dominate a fan-out.
MAX_CLASSIFY_BODY = 64_000


class StepError(ValueError):
    """A step is misconfigured or cannot run. Aborts the fan-out."""


@dataclass(frozen=True, slots=True)
class StepOutcome:
    """What one step did, as stored in ``PipelineRunRecord.steps_applied``.

    Recorded per step rather than rolled into one governance summary
    because "which stage dropped my record?" is the question an operator
    actually asks, and a single count cannot answer it.
    """

    type: str
    records_in: int
    records_out: int
    #: Records this step dropped (a DLP ``REFUSE``).
    refused: int = 0
    #: Records this step rewrote (a DLP ``REDACT``).
    redacted: int = 0
    #: ``{data_class: count}`` for a classify step.
    classified: dict[str, int] = field(default_factory=dict)
    #: Human-readable note — the refusal reasons, the profile used.
    detail: str | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "type": self.type,
            "records_in": self.records_in,
            "records_out": self.records_out,
        }
        if self.refused:
            out["refused"] = self.refused
        if self.redacted:
            out["redacted"] = self.redacted
        if self.classified:
            out["classified"] = dict(self.classified)
        if self.detail:
            out["detail"] = self.detail
        return out


@dataclass(frozen=True, slots=True)
class Governance:
    """The result of running a pipeline's steps over a run's records.

    ``data_classes`` is index-aligned with ``records``: the engine drops from
    both together, so a sink can zip them without a length check. ``None`` at
    a position means no ``classify`` step ran.
    """

    records: list[dict[str, Any]]
    data_classes: list[str | None]
    outcomes: list[StepOutcome]

    @property
    def strictest(self) -> str | None:
        """The strictest class any record carries — the run-level headline."""

        seen = [dc for dc in self.data_classes if dc]
        if not seen:
            return None
        return max(seen, key=lambda name: _STRICTNESS.get(name, -1))


# Local copy of cf-parse's strictness order, keyed by the wire string. Kept
# here rather than imported because ``cf_parse`` exposes the ordering only as
# a private dict, and a governance decision should not depend on another
# package's private name.
_STRICTNESS: dict[str, int] = {
    DataClass.PUBLIC.value: 0,
    DataClass.INTERNAL.value: 1,
    DataClass.CONFIDENTIAL.value: 2,
    DataClass.RESTRICTED.value: 3,
    DataClass.PII.value: 4,
    DataClass.PHI.value: 5,
    DataClass.GXP.value: 6,
}


@runtime_checkable
class Step(Protocol):
    """One governed transform over a run's records.

    Returns the surviving records plus an outcome. Pure: same input, same
    output, no I/O (see the module docstring on why the reconciler depends
    on that).
    """

    type: str

    def apply(
        self,
        records: list[dict[str, Any]],
        originals: list[dict[str, Any]],
        data_classes: list[str | None],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str | None], StepOutcome]:
        ...


# ---------------------------------------------------------------------------
# Text extraction — shared by both steps so they judge the same content
# ---------------------------------------------------------------------------


def text_leaves(value: Any, *, _depth: int = 0) -> list[str]:
    """Every string leaf in a record, depth-first.

    Both steps need "the text of this record": DLP to scan it, classify to
    derive a class from it. Sharing one traversal is what makes their
    verdicts consistent — a field one of them missed would produce a record
    classified clean and redacted, or the reverse.
    """

    if _depth > MAX_DEPTH:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, dict):
        out: list[str] = []
        for v in value.values():
            out.extend(text_leaves(v, _depth=_depth + 1))
        return out
    if isinstance(value, list | tuple):
        out = []
        for v in value:
            out.extend(text_leaves(v, _depth=_depth + 1))
        return out
    return []


#: ``(value, changed, refusal_reason)`` — what one redaction walk produced.
_Walked = tuple[Any, bool, str | None]


@dataclass(frozen=True, slots=True)
class _Redactor:
    """Rewrites a record's string leaves per a DLP profile.

    A class rather than a recursive function with six keyword arguments: the
    profile, scanner and field filter are fixed for the whole walk, so
    threading them through every frame only obscured the recursion.

    A refusal anywhere in a record propagates all the way up and the original
    value is returned untouched — the record is the unit a sink writes, and
    half an incident is not a safer incident than none.
    """

    profile: DlpProfile
    scanner: Scanner
    fields: frozenset[str] | None

    def walk(self, value: Any, *, depth: int = 0, key: str | None = None) -> _Walked:
        if depth > MAX_DEPTH:
            return value, False, None
        if isinstance(value, str):
            return self._string(value, key)
        if isinstance(value, dict):
            return self._mapping(value, depth)
        if isinstance(value, list):
            return self._sequence(value, depth, key)
        return value, False, None

    def _string(self, value: str, key: str | None) -> _Walked:
        if not value or (self.fields is not None and key not in self.fields):
            return value, False, None
        verdict = scan_payload(value, profile=self.profile, scanner=self.scanner)
        if verdict.action is Action.REFUSE:
            return value, False, verdict.reason or "refused"
        if verdict.action is Action.REDACT and verdict.redacted != value:
            return verdict.redacted, True, None
        return value, False, None

    def _mapping(self, value: dict[str, Any], depth: int) -> _Walked:
        out: dict[str, Any] = {}
        changed = False
        for k, v in value.items():
            new, ch, refused = self.walk(v, depth=depth + 1, key=str(k))
            if refused:
                return value, False, refused
            out[k] = new
            changed = changed or ch
        return (out if changed else value), changed, None

    def _sequence(self, value: list[Any], depth: int, key: str | None) -> _Walked:
        items: list[Any] = []
        changed = False
        for v in value:
            # A list inherits its parent's key: ``notes: [...]`` is still the
            # ``notes`` field, so a ``fields`` filter naming it still applies.
            new, ch, refused = self.walk(v, depth=depth + 1, key=key)
            if refused:
                return value, False, refused
            items.append(new)
            changed = changed or ch
        return (items if changed else value), changed, None


# ---------------------------------------------------------------------------
# The steps
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DlpStep:
    """Scan and redact — or refuse — each record before any sink sees it.

    Record-level refusal (rather than field-level blanking) because a sink
    writes whole records: dropping the one field that triggered a REFUSE
    would deliver a record the profile said must not leave the platform,
    minus the evidence that it should not have.
    """

    type: str = "dlp"
    profile_name: str = DEFAULT_PROFILE
    #: Restrict scanning to these field names. ``None`` scans every text
    #: leaf, which is the safe default — an unlisted field is exactly where
    #: an unexpected SSN turns up.
    fields: frozenset[str] | None = None
    scanner: Scanner | None = None

    def apply(
        self,
        records: list[dict[str, Any]],
        originals: list[dict[str, Any]],
        data_classes: list[str | None],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str | None], StepOutcome]:
        profile = PROFILES.get(self.profile_name)
        if profile is None:  # pragma: no cover - validated at create time
            raise StepError(f"unknown dlp profile {self.profile_name!r}")
        redactor = _Redactor(
            profile=profile,
            scanner=self.scanner or RegexScanner(),
            fields=self.fields,
        )

        kept: list[dict[str, Any]] = []
        kept_originals: list[dict[str, Any]] = []
        kept_classes: list[str | None] = []
        refused = 0
        redacted = 0
        reasons: list[str] = []

        for record, original, dc in zip(records, originals, data_classes, strict=True):
            new, changed, refusal = redactor.walk(record)
            if refusal:
                refused += 1
                if refusal not in reasons:
                    reasons.append(refusal)
                continue
            if changed:
                redacted += 1
            kept.append(new)
            kept_originals.append(original)
            kept_classes.append(dc)

        detail = f"profile={self.profile_name}"
        if reasons:
            detail += "; refused: " + "; ".join(reasons[:3])
        return (
            kept,
            kept_originals,
            kept_classes,
            StepOutcome(
                type=self.type,
                records_in=len(records),
                records_out=len(kept),
                refused=refused,
                redacted=redacted,
                detail=detail,
            ),
        )


@dataclass(frozen=True, slots=True)
class ClassifyStep:
    """Assign a :class:`DataClass` per record, for sinks to carry forward.

    The verdict is deliberately **not** written into the record. Records flow
    on to ``connection.write`` sinks, whose pass-through mapping would then
    post a platform field into someone else's ticketing system. It travels
    beside the records instead, on :class:`Governance`.
    """

    type: str = "classify"
    default: str = DataClass.INTERNAL.value
    #: Record field holding a source-provided label, e.g. ``sensitivity``.
    label_field: str | None = "sensitivity"
    #: Record field naming the record's ACL scope, looked up in ``acl_map``.
    acl_field: str | None = None
    acl_map: dict[str, str] = field(default_factory=dict)
    scanner: Scanner | None = None

    def apply(
        self,
        records: list[dict[str, Any]],
        originals: list[dict[str, Any]],
        data_classes: list[str | None],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str | None], StepOutcome]:
        try:
            config = SensitivityConfig(
                acl_label_map={k: DataClass(v) for k, v in self.acl_map.items()},
                label_header_field=self.label_field,
                default=DataClass(self.default),
            )
        except ValueError as exc:  # pragma: no cover - validated at create time
            raise StepError(f"classify: {exc}") from exc

        scanner = self.scanner or RegexScanner()
        out: list[str | None] = []
        counts: dict[str, int] = {}

        for original, prior in zip(originals, data_classes, strict=True):
            # ``original``, not the possibly-redacted current record: a
            # classify declared after a dlp step must still see the evidence
            # (see the module docstring on ordering).
            body = "\n".join(text_leaves(original))[:MAX_CLASSIFY_BODY]
            verdict = classify(
                original,
                body,
                acl_field=self.acl_field,
                config=config,
                scanner=scanner,
                # A prior classify step's verdict is a signal, never a
                # ceiling — two classify steps can only tighten.
                declared=DataClass(prior) if prior else None,
            )
            name = verdict.data_class.value
            out.append(name)
            counts[name] = counts.get(name, 0) + 1

        return (
            records,
            originals,
            out,
            StepOutcome(
                type=self.type,
                records_in=len(records),
                records_out=len(records),
                classified=counts,
            ),
        )


# ---------------------------------------------------------------------------
# Registry + engine
# ---------------------------------------------------------------------------

#: Step types a pipeline may declare. The single source of truth for both
#: create-time validation and the engine, so a type cannot be accepted by one
#: and unknown to the other.
STEP_TYPES: frozenset[str] = frozenset({"dlp", "classify"})


def build_step(config: dict[str, Any]) -> Step:
    """Turn a stored step dict into a runnable step.

    Raises :class:`StepError` for anything unusable — the same function the
    pipelines router calls at create time, so a pipeline that saves is a
    pipeline that runs.
    """

    step_type = str(config.get("type") or "").strip()
    if step_type == "dlp":
        profile = str(config.get("profile") or DEFAULT_PROFILE)
        if profile not in PROFILES:
            raise StepError(
                f"unknown dlp profile {profile!r}; "
                f"known: {', '.join(sorted(PROFILES))}"
            )
        fields = config.get("fields")
        if fields is not None:
            if not isinstance(fields, list) or not all(
                isinstance(f, str) and f for f in fields
            ):
                raise StepError("dlp step 'fields' must be a list of field names")
            fields = frozenset(fields)
        return DlpStep(profile_name=profile, fields=fields)

    if step_type == "classify":
        default = str(config.get("default") or DataClass.INTERNAL.value)
        _assert_data_class(default, "default")
        acl_map_raw = config.get("acl_map") or {}
        if not isinstance(acl_map_raw, dict):
            raise StepError("classify step 'acl_map' must be an object")
        acl_map: dict[str, str] = {}
        for key, value in acl_map_raw.items():
            _assert_data_class(str(value), f"acl_map[{key!r}]")
            acl_map[str(key)] = str(value)
        label_field = config.get("label_field", "sensitivity")
        if label_field is not None and not isinstance(label_field, str):
            raise StepError("classify step 'label_field' must be a string or null")
        acl_field = config.get("acl_field")
        if acl_field is not None and not isinstance(acl_field, str):
            raise StepError("classify step 'acl_field' must be a string or null")
        return ClassifyStep(
            default=default,
            label_field=label_field or None,
            acl_field=acl_field or None,
            acl_map=acl_map,
        )

    raise StepError(
        f"unknown step type {step_type!r}; known: {', '.join(sorted(STEP_TYPES))}"
    )


def _assert_data_class(value: str, where: str) -> None:
    try:
        DataClass(value)
    except ValueError:
        raise StepError(
            f"classify step {where} must be one of: "
            f"{', '.join(dc.value for dc in DataClass)}"
        ) from None


def validate_steps(steps: list[dict[str, Any]]) -> None:
    """Reject an unrunnable step list. Raises :class:`StepError`."""

    for index, step in enumerate(steps):
        try:
            build_step(step)
        except StepError as exc:
            raise StepError(f"steps[{index}]: {exc}") from None


def apply_steps(
    steps: list[dict[str, Any]], records: list[dict[str, Any]]
) -> Governance:
    """Run a pipeline's steps over its records, in order.

    Pure and deterministic — the P4 approval reconciler re-runs this to
    reproduce the payloads a human approved (module docstring).

    A pipeline with no steps returns its records untouched with no outcomes,
    so the pre-P5 fan-out behaviour is exactly the zero-step case.
    """

    current = list(records)
    originals = list(records)
    classes: list[str | None] = [None] * len(records)
    outcomes: list[StepOutcome] = []

    for index, config in enumerate(steps):
        try:
            step = build_step(config)
            current, originals, classes, outcome = step.apply(
                current, originals, classes
            )
        except StepError:
            raise
        except Exception as exc:  # a step blew up on real data
            raise StepError(f"steps[{index}] ({config.get('type')}): {exc}") from exc
        outcomes.append(outcome)
        if not current:
            # Everything was refused. Later steps have nothing to act on and
            # recording them as having run would misreport what happened.
            logger.info(
                "pipeline steps: all %d record(s) refused by %s",
                len(records),
                config.get("type"),
            )
            break

    return Governance(records=current, data_classes=classes, outcomes=outcomes)


__all__ = [
    "DEFAULT_PROFILE",
    "MAX_CLASSIFY_BODY",
    "PROFILES",
    "STEP_TYPES",
    "ClassifyStep",
    "DlpStep",
    "Governance",
    "Step",
    "StepError",
    "StepOutcome",
    "apply_steps",
    "build_step",
    "text_leaves",
    "validate_steps",
]
