"""
Unit tests for ResponseFilter.
"""

import pytest
from unittest.mock import patch, MagicMock
from reinvention_ai_connectors.response_filtering.response_filter import ResponseFilter


class TestResponseFilter:
    """Tests for ResponseFilter."""

    def test_init(self):
        with patch("reinvention_ai_connectors.response_filtering.response_filter.settings") as mock_settings:
            mock_settings.MAX_PAYLOAD_SIZE_MB = 10
            rf = ResponseFilter()
            assert rf.max_payload_size_mb == 10
            assert rf.max_payload_size_bytes == 10 * 1024 * 1024

    def test_redact_pii_replaces_detected_fields(self):
        with patch("reinvention_ai_connectors.response_filtering.response_filter.PIIDetector") as mock_detector_cls:
            mock_detector = MagicMock()
            mock_detector.detect_pii_fields.return_value = ["email", "ssn"]
            mock_detector_cls.return_value = mock_detector

            rf = ResponseFilter()
            data = {"email": "a@b.com", "ssn": "123-45-6789", "name": "Alice"}
            result = rf.redact_pii(data, "tenant-1")

            assert result["email"] == "REDACTED"
            assert result["ssn"] == "REDACTED"
            assert result["name"] == "Alice"
            mock_detector.detect_pii_fields.assert_called_once_with(data, "tenant-1")

    def test_redact_pii_no_pii(self):
        with patch("reinvention_ai_connectors.response_filtering.response_filter.PIIDetector") as mock_detector_cls:
            mock_detector = MagicMock()
            mock_detector.detect_pii_fields.return_value = []
            mock_detector_cls.return_value = mock_detector

            rf = ResponseFilter()
            data = {"name": "Alice"}
            result = rf.redact_pii(data, "tenant-1")
            assert result == data

    def test_truncate_payload_under_limit(self):
        with patch("reinvention_ai_connectors.response_filtering.response_filter.settings") as mock_settings:
            mock_settings.MAX_PAYLOAD_SIZE_MB = 10
            rf = ResponseFilter()
            data = {"small": "payload"}
            result, was_truncated = rf.truncate_payload(data)
            assert result == data
            assert was_truncated is False

    def test_truncate_payload_over_limit(self):
        with patch("reinvention_ai_connectors.response_filtering.response_filter.settings") as mock_settings:
            mock_settings.MAX_PAYLOAD_SIZE_MB = 1
            rf = ResponseFilter()
            # Create payload > 1 MB
            data = {"x": "a" * (1024 * 1024 + 1)}
            result, was_truncated = rf.truncate_payload(data)
            assert was_truncated is True
