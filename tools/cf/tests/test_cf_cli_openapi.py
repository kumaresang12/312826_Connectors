"""Tests for the OpenAPI -> rest-pull codegen shim."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from cf_cli.openapi import OpenAPIError, variables_from_openapi


def _write(path: Path, body: object) -> Path:
    path.write_text(json.dumps(body))
    return path


class TestVariablesFromOpenAPI:
    def test_seeds_name_and_version_from_info(self, tmp_path: Path) -> None:
        spec = _write(
            tmp_path / "spec.json",
            {
                "openapi": "3.0.0",
                "info": {"title": "Acme CRM", "version": "2.3.4"},
                "servers": [{"url": "https://api.acme.example"}],
                "paths": {},
            },
        )
        variables = variables_from_openapi(spec)
        assert variables["connector_slug"] == "acme-crm"
        assert variables["connector_display_name"] == "Acme CRM"
        assert variables["connector_version"] == "2.3.4"
        assert variables["base_url"] == "https://api.acme.example"
        assert variables["package_module"] == "cf_connector_acme_crm"
        assert variables["package_class"].endswith("Connector")

    def test_missing_openapi_field_rejected(self, tmp_path: Path) -> None:
        spec = _write(
            tmp_path / "spec.json",
            {"info": {"title": "x", "version": "0"}},
        )
        with pytest.raises(OpenAPIError, match="openapi"):
            variables_from_openapi(spec)

    def test_missing_info_block_rejected(self, tmp_path: Path) -> None:
        spec = _write(
            tmp_path / "spec.json",
            {"openapi": "3.0.0"},
        )
        with pytest.raises(OpenAPIError, match="info"):
            variables_from_openapi(spec)

    def test_untitled_api_falls_back_to_default_slug(self, tmp_path: Path) -> None:
        spec = _write(
            tmp_path / "spec.json",
            {"openapi": "3.0.0", "info": {}},
        )
        variables = variables_from_openapi(spec)
        assert variables["connector_slug"] == "untitled-api"

    def test_unsupported_extension_rejected(self, tmp_path: Path) -> None:
        spec = tmp_path / "spec.xml"
        spec.write_text("<openapi/>")
        with pytest.raises(OpenAPIError, match="unsupported extension"):
            variables_from_openapi(spec)

    def test_slug_survives_awkward_titles(self, tmp_path: Path) -> None:
        spec = _write(
            tmp_path / "spec.json",
            {"openapi": "3.0.0", "info": {"title": "  !!! ", "version": "1.0"}},
        )
        variables = variables_from_openapi(spec)
        # Falls back to the default 'connector' slug when title is all-non-alnum.
        assert variables["connector_slug"] == "connector"
        assert variables["package_class"].endswith("Connector")
