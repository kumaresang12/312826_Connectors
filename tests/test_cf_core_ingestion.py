"""Phase 13 tests: the manifest ``ingestion`` block.

Locks the three properties consumers of ``ConnectorPackage.ingestion``
depend on:

1. **Defaults are safe.** A package without an ``ingestion`` block
   validates cleanly (empty tuple); every :class:`IngestionSpec` field
   has the roadmap-mandated default (384/64, sensitivity=internal,
   citation fields url/title/updated_at).
2. **JSON round-trip preserves every field.** Wire format is the
   contract -- if it survives ``model_dump_json`` ->
   ``model_validate_json`` the manifest can travel through the control
   plane and Temporal activity boundary unchanged.
3. **Corpus names are unique per connector.** Two ingestion specs with
   the same ``corpus`` are rejected at construction time -- the
   workflow id ``ingest.{tenant}.{connector}.{corpus}`` must be unique
   per source or delta cursors would collide.
"""

from __future__ import annotations

import pytest
from cf_core import (
    Capability,
    CapabilityMode,
    CitationSpec,
    ConfigSchema,
    ConnectorPackage,
    DataClass,
    IngestionSpec,
)
from pydantic import ValidationError


def _read_capability() -> Capability:
    return Capability(
        name="list_kb_articles",
        display_name="List KB Articles",
        description="Pages ServiceNow kb_knowledge by sys_updated_on.",
        mode=CapabilityMode.BATCH,
    )


def _package(
    *,
    ingestion: tuple[IngestionSpec, ...] = (),
) -> ConnectorPackage:
    return ConnectorPackage(
        name="servicenow",
        version="1.0.0",
        display_name="ServiceNow",
        description="ServiceNow connector.",
        vendor="ServiceNow Inc.",
        min_sdk_version="0.1.0",
        config_schema=ConfigSchema(),
        capabilities=(_read_capability(),),
        ingestion=ingestion,
    )


# ---------------------------------------------------------------------------
# 1. Defaults
# ---------------------------------------------------------------------------


def test_package_default_has_empty_ingestion_tuple() -> None:
    pkg = _package()
    assert pkg.ingestion == ()


def test_ingestion_spec_defaults_match_roadmap() -> None:
    spec = IngestionSpec(
        corpus="kb_knowledge",
        capability="list_kb_articles",
        cursor_field="sys_updated_on",
    )
    assert spec.body_field == "body"
    assert spec.body_mime == "text/html"
    assert spec.chunk_tokens == 384
    assert spec.chunk_overlap == 64
    assert spec.acl_field is None
    assert spec.sensitivity_default is DataClass.INTERNAL
    assert spec.citation == CitationSpec()
    assert spec.citation.url == "url"
    assert spec.citation.title == "title"
    assert spec.citation.updated_at == "updated_at"


# ---------------------------------------------------------------------------
# 2. Validation
# ---------------------------------------------------------------------------


def test_chunk_overlap_must_be_less_than_chunk_tokens() -> None:
    with pytest.raises(ValidationError):
        IngestionSpec(
            corpus="kb",
            capability="list",
            cursor_field="ts",
            chunk_tokens=64,
            chunk_overlap=64,
        )
    with pytest.raises(ValidationError):
        IngestionSpec(
            corpus="kb",
            capability="list",
            cursor_field="ts",
            chunk_tokens=32,
            chunk_overlap=64,
        )


def test_corpus_names_must_be_unique_per_connector() -> None:
    a = IngestionSpec(corpus="kb", capability="list", cursor_field="ts")
    b = IngestionSpec(corpus="kb", capability="list2", cursor_field="ts")
    with pytest.raises(ValidationError):
        _package(ingestion=(a, b))


def test_corpus_name_pattern_is_enforced() -> None:
    with pytest.raises(ValidationError):
        IngestionSpec(corpus="KB Knowledge", capability="list", cursor_field="ts")
    with pytest.raises(ValidationError):
        IngestionSpec(corpus="", capability="list", cursor_field="ts")


# ---------------------------------------------------------------------------
# 3. JSON round-trip
# ---------------------------------------------------------------------------


def test_ingestion_spec_json_round_trip_preserves_every_field() -> None:
    spec = IngestionSpec(
        corpus="kb_knowledge",
        capability="list_kb_articles",
        cursor_field="sys_updated_on",
        body_field="text",
        body_mime="text/html",
        chunk_tokens=512,
        chunk_overlap=96,
        acl_field="kb_knowledge_base",
        sensitivity_default=DataClass.CONFIDENTIAL,
        citation=CitationSpec(
            url="short_url",
            title="short_description",
            updated_at="sys_updated_on",
        ),
    )
    restored = IngestionSpec.model_validate_json(spec.model_dump_json())
    assert restored == spec
    assert restored.acl_field == "kb_knowledge_base"
    assert restored.sensitivity_default is DataClass.CONFIDENTIAL
    assert restored.citation.url == "short_url"


def test_package_with_ingestion_round_trips_through_json() -> None:
    spec = IngestionSpec(
        corpus="kb_knowledge",
        capability="list_kb_articles",
        cursor_field="sys_updated_on",
        acl_field="kb_knowledge_base",
    )
    pkg = _package(ingestion=(spec,))
    restored = ConnectorPackage.model_validate_json(pkg.model_dump_json())
    assert restored == pkg
    assert len(restored.ingestion) == 1
    assert restored.ingestion[0].corpus == "kb_knowledge"
    assert restored.ingestion[0].acl_field == "kb_knowledge_base"