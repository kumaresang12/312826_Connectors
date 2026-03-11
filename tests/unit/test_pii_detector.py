"""
Unit tests for PIIDetector.
"""

import pytest
from reinvention_ai_connectors.response_filtering.pii_detector import PIIDetector


class TestPIIDetector:
    """Tests for PIIDetector."""

    def test_detect_pii_fields_by_name(self):
        detector = PIIDetector()
        data = {"email": "user@example.com", "name": "Alice"}
        result = detector.detect_pii_fields(data, "tenant-1")
        assert "email" in result
        assert "name" not in result

    def test_detect_pii_fields_by_value_email(self):
        detector = PIIDetector()
        data = {"contact": "support@company.org"}
        result = detector.detect_pii_fields(data, "tenant-1")
        assert "contact" in result

    def test_detect_pii_fields_by_value_phone(self):
        detector = PIIDetector()
        data = {"phone_number": "555-123-4567"}
        result = detector.detect_pii_fields(data, "tenant-1")
        assert "phone_number" in result

    def test_detect_pii_fields_by_value_ssn(self):
        detector = PIIDetector()
        data = {"identifier": "123-45-6789"}
        result = detector.detect_pii_fields(data, "tenant-1")
        assert "identifier" in result

    def test_detect_pii_fields_by_value_credit_card(self):
        detector = PIIDetector()
        data = {"card": "4111 1111 1111 1111"}
        result = detector.detect_pii_fields(data, "tenant-1")
        assert "card" in result

    def test_detect_pii_fields_no_pii(self):
        detector = PIIDetector()
        data = {"name": "Alice", "count": 42}
        result = detector.detect_pii_fields(data, "tenant-1")
        assert result == []

    def test_detect_pii_fields_multiple(self):
        detector = PIIDetector()
        data = {
            "email": "a@b.com",
            "ssn": "000-00-0000",
            "title": "Manager",
        }
        result = detector.detect_pii_fields(data, "tenant-1")
        assert "email" in result
        assert "ssn" in result
        assert "title" not in result

    def test_is_pii_field_by_name(self):
        detector = PIIDetector()
        assert detector._is_pii_field("email", "x") is True
        assert detector._is_pii_field("phone", "x") is True
        assert detector._is_pii_field("name", "x") is False

    def test_is_pii_field_by_value_non_string(self):
        detector = PIIDetector()
        assert detector._is_pii_field("other", 123) is False
        assert detector._is_pii_field("other", None) is False
