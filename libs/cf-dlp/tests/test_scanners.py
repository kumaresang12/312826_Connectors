"""Unit tests for cf-dlp scanners + redaction."""

from __future__ import annotations

from cf_core.residency import DataClass
from cf_dlp import (
    RegexRule,
    RegexScanner,
    ScanHit,
    mask_sample,
    redact,
)
from cf_dlp.scanners import CompositeScanner


def test_regex_scanner_flags_email_and_ssn() -> None:
    scanner = RegexScanner()
    text = "email me at jane@example.com; ssn 123-45-6789 pls"
    hits = list(scanner.scan(text))
    rules = {h.rule for h in hits}
    assert "email" in rules
    assert "us_ssn" in rules
    assert all(h.data_class == DataClass.PII for h in hits)


def test_regex_scanner_returns_empty_on_clean_text() -> None:
    scanner = RegexScanner()
    assert list(scanner.scan("nothing sensitive here")) == []


def test_regex_scanner_empty_input_short_circuits() -> None:
    assert list(RegexScanner().scan("")) == []


def test_regex_scanner_flags_gxp_batch_and_phi_mrn() -> None:
    scanner = RegexScanner()
    text = "batch BATCH-ABC1234 filed under MRN: 9876543"
    hits = list(scanner.scan(text))
    kinds = {(h.rule, h.data_class) for h in hits}
    assert ("gxp_batch_id", DataClass.GXP) in kinds
    assert ("us_medical_record_number", DataClass.PHI) in kinds


def test_composite_scanner_merges_scanners() -> None:
    inner_rule = RegexRule(
        name="secret_word",
        pattern=__import__("re").compile(r"topsecret"),
        data_class=DataClass.RESTRICTED,
        replacement="[X]",
    )
    outer = CompositeScanner(
        [RegexScanner(), RegexScanner(rules=(inner_rule,))]
    )
    hits = list(outer.scan("topsecret email jane@example.com"))
    assert {h.rule for h in hits} == {"secret_word", "email"}


def test_redact_replaces_spans_in_order() -> None:
    text = "email me at jane@example.com right now"
    hits = [
        ScanHit(
            rule="email",
            data_class=DataClass.PII,
            start=text.index("jane@example.com"),
            end=text.index("jane@example.com") + len("jane@example.com"),
            replacement="[EMAIL]",
        )
    ]
    assert redact(text, hits) == "email me at [EMAIL] right now"


def test_redact_merges_overlapping_spans() -> None:
    text = "AAAABBBBCCCC"
    hits = [
        ScanHit(rule="a", data_class=DataClass.PII, start=0, end=6, replacement="[A]"),
        ScanHit(rule="b", data_class=DataClass.PII, start=4, end=10, replacement="[B]"),
    ]
    # First replacement wins; span extends to max end.
    assert redact(text, hits) == "[A]CC"


def test_redact_no_hits_returns_original() -> None:
    assert redact("hello world", []) == "hello world"


def test_mask_sample_keeps_ends_and_masks_middle() -> None:
    assert mask_sample("jane@example.com") == "ja************om"
    assert mask_sample("abcd") == "****"
    assert mask_sample("abcde", keep=1) == "a***e"