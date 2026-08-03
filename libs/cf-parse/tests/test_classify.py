"""Tests for :mod:`cf_parse.classify`.

Locks the three properties the ingestion service depends on:

1. **Source labels win first.** An MIP ``sensitivity`` header on the
   record is honoured verbatim, even when the body is clean.
2. **ACL scope maps drive KB-style classification.** A ServiceNow
   ``kb_knowledge_base`` name mapped to ``CONFIDENTIAL`` in the
   config produces a CONFIDENTIAL verdict.
3. **DLP regex fallback catches unlabelled sensitive content.**
   An "Internal" doc that pastes an SSN comes back stricter than
   ``INTERNAL`` -- the classifier picks the max across signals.
4. **No signals => manifest default.**
"""

from __future__ import annotations

from cf_core.residency import DataClass
from cf_parse import SensitivityConfig, SensitivityVerdict, classify


def test_mip_header_public_is_honoured() -> None:
    record = {"sensitivity": "Public", "id": 1}
    verdict = classify(
        record,
        body="hello world",
        acl_field=None,
        config=SensitivityConfig(default=DataClass.INTERNAL),
    )
    assert verdict.data_class is DataClass.PUBLIC
    assert "header:sensitivity" in verdict.sources


def test_mip_header_confidential_is_case_insensitive() -> None:
    record = {"sensitivity": "CONFIDENTIAL"}
    verdict = classify(
        record,
        body="body text",
        acl_field=None,
        config=SensitivityConfig(),
    )
    assert verdict.data_class is DataClass.CONFIDENTIAL


def test_acl_map_promotes_kb_scope() -> None:
    record = {
        "kb_knowledge_base": "internal-ops",
        "sys_updated_on": "2024-01-01",
    }
    cfg = SensitivityConfig(
        acl_label_map={
            "internal-ops": DataClass.CONFIDENTIAL,
            "public-help": DataClass.PUBLIC,
        },
        label_header_field=None,
    )
    verdict = classify(
        record,
        body="benign body",
        acl_field="kb_knowledge_base",
        config=cfg,
    )
    assert verdict.data_class is DataClass.CONFIDENTIAL
    assert any(s.startswith("acl:") for s in verdict.sources)


def test_dlp_regex_catches_pii_in_body_and_wins_over_internal_label() -> None:
    record = {"sensitivity": "Internal"}
    # SSN pattern lives in cf_dlp.DEFAULT_RULES; use a valid-looking token.
    body = "Customer SSN: 123-45-6789 -- please redact."
    verdict = classify(
        record,
        body=body,
        acl_field=None,
        config=SensitivityConfig(),
    )
    # Header says INTERNAL, DLP finds PII => PII wins (higher strictness).
    assert verdict.data_class is DataClass.PII
    assert "header:sensitivity" in verdict.sources
    assert "dlp:regex" in verdict.sources


def test_no_signals_fires_default() -> None:
    record = {"id": 1}
    verdict = classify(
        record,
        body="nothing sensitive here",
        acl_field=None,
        config=SensitivityConfig(default=DataClass.INTERNAL, label_header_field=None),
    )
    assert verdict.data_class is DataClass.INTERNAL
    assert verdict.sources == ("default",)


def test_verdict_is_immutable_and_serialisable() -> None:
    record = {"sensitivity": "Public"}
    verdict = classify(
        record, body="", acl_field=None, config=SensitivityConfig()
    )
    assert isinstance(verdict, SensitivityVerdict)
    round_tripped = SensitivityVerdict.model_validate_json(verdict.model_dump_json())
    assert round_tripped == verdict


def test_unknown_mip_label_falls_through_to_dlp_or_default() -> None:
    # "Top Secret" isn't in _MIP_LABELS -- the header signal is skipped
    # and we fall back to DLP / default.
    record = {"sensitivity": "Top Secret"}
    verdict = classify(
        record,
        body="benign",
        acl_field=None,
        config=SensitivityConfig(default=DataClass.RESTRICTED),
    )
    assert verdict.data_class is DataClass.RESTRICTED
    assert verdict.sources == ("default",)


def test_declared_class_survives_a_body_with_no_evidence_left() -> None:
    """The signal an upstream redaction would otherwise destroy.

    A pipeline that classified a record PII and *then* redacted it hands this
    lane a clean body. Without ``declared`` the scan finds nothing and the
    document is stored as INTERNAL -- governance weakening the very label it
    was added to protect.
    """
    verdict = classify(
        {"id": 1},
        body="caller [EMAIL] reported an outage",
        acl_field=None,
        config=SensitivityConfig(default=DataClass.INTERNAL),
        declared=DataClass.PII,
    )
    assert verdict.data_class is DataClass.PII
    assert "declared" in verdict.sources


def test_declared_class_is_a_signal_not_a_ceiling() -> None:
    """A later stage may raise the class -- never lower it."""
    verdict = classify(
        {"id": 1},
        body="patient MRN 4471902 admitted",
        acl_field=None,
        config=SensitivityConfig(),
        declared=DataClass.INTERNAL,
    )
    # The local scan found PHI, which outranks the declared INTERNAL.
    assert verdict.data_class is DataClass.PHI


def test_declared_class_outranks_a_weaker_local_signal() -> None:
    verdict = classify(
        {"sensitivity": "Public"},
        body="benign",
        acl_field=None,
        config=SensitivityConfig(),
        declared=DataClass.RESTRICTED,
    )
    assert verdict.data_class is DataClass.RESTRICTED
    assert set(verdict.sources) == {"declared", "header:sensitivity"}


def test_no_declared_class_behaves_exactly_as_before() -> None:
    verdict = classify(
        {"id": 1},
        body="benign",
        acl_field=None,
        config=SensitivityConfig(default=DataClass.INTERNAL),
        declared=None,
    )
    assert verdict.data_class is DataClass.INTERNAL
    assert verdict.sources == ("default",)


def test_acl_unknown_key_is_ignored() -> None:
    record = {"kb_knowledge_base": "unknown-space"}
    cfg = SensitivityConfig(
        acl_label_map={"internal-ops": DataClass.CONFIDENTIAL},
        label_header_field=None,
    )
    verdict = classify(
        record,
        body="benign",
        acl_field="kb_knowledge_base",
        config=cfg,
    )
    # No signal fires -> default.
    assert verdict.data_class is DataClass.INTERNAL
    assert verdict.sources == ("default",)
