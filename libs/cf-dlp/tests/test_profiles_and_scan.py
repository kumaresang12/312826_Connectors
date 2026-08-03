"""Unit tests for cf-dlp profiles + scan helpers."""

from __future__ import annotations

from cf_core.residency import DataClass
from cf_dlp import (
    PROFILE_PERMISSIVE,
    PROFILE_SHADOW,
    PROFILE_STRICT,
    Action,
    DlpProfile,
    scan_payload,
    scan_record,
)


def test_strict_profile_refuses_phi_and_gxp() -> None:
    v = scan_payload(
        "patient at MRN:1234567", profile=PROFILE_STRICT
    )
    assert v.action == Action.REFUSE
    assert DataClass.PHI in v.data_classes
    assert v.redacted == ""


def test_strict_profile_redacts_pii() -> None:
    v = scan_payload(
        "reach me at jane@example.com", profile=PROFILE_STRICT
    )
    assert v.action == Action.REDACT
    assert "jane@example.com" not in v.redacted
    assert "[EMAIL]" in v.redacted
    assert v.data_classes == frozenset({DataClass.PII})
    assert "profile=strict" in v.reason


def test_permissive_profile_never_refuses() -> None:
    v = scan_payload(
        "MRN:1234567 and email jane@example.com",
        profile=PROFILE_PERMISSIVE,
    )
    assert v.action == Action.REDACT
    assert "[EMAIL]" in v.redacted
    assert "[MRN]" in v.redacted


def test_shadow_profile_allows_but_reports_hits() -> None:
    v = scan_payload(
        "email jane@example.com", profile=PROFILE_SHADOW
    )
    assert v.action == Action.ALLOW
    assert v.hits  # discovered but not enforced
    assert v.redacted == "email jane@example.com"


def test_clean_payload_yields_allow() -> None:
    v = scan_payload("nothing sensitive", profile=PROFILE_STRICT)
    assert v.action == Action.ALLOW
    assert v.clean
    assert v.redacted == "nothing sensitive"
    assert v.reason == ""


def test_declared_data_class_forces_action_without_hits() -> None:
    v = scan_payload(
        "opaque blob",
        profile=PROFILE_STRICT,
        declared=frozenset({DataClass.PHI}),
    )
    assert v.action == Action.REFUSE
    assert DataClass.PHI in v.data_classes


def test_profile_resolve_picks_strictest() -> None:
    p = DlpProfile(
        name="mixed",
        actions={
            DataClass.PII: Action.REDACT,
            DataClass.PHI: Action.REFUSE,
        },
        default=Action.ALLOW,
    )
    assert p.resolve(frozenset()) == Action.ALLOW
    assert p.resolve(frozenset({DataClass.PII})) == Action.REDACT
    assert p.resolve(frozenset({DataClass.PII, DataClass.PHI})) == Action.REFUSE


def test_scan_record_scans_string_fields() -> None:
    v = scan_record(
        {"subject": "hello", "body": "email jane@example.com", "id": 7},
        profile=PROFILE_STRICT,
    )
    assert v.action == Action.REDACT
    assert "[EMAIL]" in v.redacted


def test_scan_record_respects_text_fields_selector() -> None:
    v = scan_record(
        {"safe": "no pii", "risky": "jane@example.com"},
        profile=PROFILE_STRICT,
        text_fields=("safe",),
    )
    assert v.action == Action.ALLOW
