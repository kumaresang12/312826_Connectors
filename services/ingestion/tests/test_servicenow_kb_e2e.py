"""End-to-end Phase 13 integration test.

Wires a ServiceNow-shaped ``kb_knowledge`` fixture through the full
pipeline -- source -> HTML parser -> chunker -> sensitivity
classifier -> DLP -> Enterprise Memory upsert -> ACL-enforced query.

This is the roadmap's Phase 13 exit criterion in a single test:

    ServiceNow ``kb_knowledge`` (Foundation) ingests through the
    pipeline with ACLs preserved and DLP verdicts recorded;
    query-time ACL enforcement demoable against a fixture user.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime

from cf_core import IngestionSpec
from cf_core.residency import DataClass
from cf_parse import SensitivityConfig
from ingestion import (
    AclScope,
    IngestedRecord,
    InMemoryEnterpriseMemory,
    Page,
    backfill_workflow,
)

# ---------------------------------------------------------------------------
# ServiceNow-shaped fixture
# ---------------------------------------------------------------------------


# Two KB bases, both with realistic ACLs. The "internal-ops" base is
# CONFIDENTIAL per tenant policy; "public-help" is INTERNAL.
_KB_ARTICLES = [
    {
        "sys_id": "kb-001",
        "short_description": "How to reset your password",
        "text": (
            "<h1>Password reset</h1>"
            "<h2>Steps</h2>"
            "<p>Open the self-service portal and click <em>Reset</em>.</p>"
            "<p>You will receive a code by email.</p>"
        ),
        "sys_updated_on": "2024-01-05T10:00:00",
        "kb_knowledge_base": "public-help",
        "workflow_state": "published",
    },
    {
        "sys_id": "kb-002",
        "short_description": "On-call runbook: prod DB failover",
        "text": (
            "<h1>Prod DB failover</h1>"
            "<h2>Runbook</h2>"
            "<p>Ensure the standby is caught up.</p>"
            "<p>Promote the standby with <code>pg_ctl promote</code>.</p>"
        ),
        "sys_updated_on": "2024-01-06T09:30:00",
        "kb_knowledge_base": "internal-ops",
        "workflow_state": "published",
    },
    {
        "sys_id": "kb-003",
        "short_description": "Contact directory",
        "text": (
            "<p>For billing questions email finance@example.com "
            "or call our SSN-free hotline.</p>"
        ),
        "sys_updated_on": "2024-01-07T12:00:00",
        "kb_knowledge_base": "public-help",
        "workflow_state": "published",
    },
]


# ACL vocabulary the connector emits: KB base -> principal set.
_KB_ACL = {
    "public-help": AclScope(principals=frozenset({"group:kb-public"})),
    "internal-ops": AclScope(principals=frozenset({"group:kb-oncall"})),
}


class ServiceNowKbSource:
    """Faithful stand-in for a real ServiceNow ``kb_knowledge`` source.

    Paginates all ``published`` articles ordered by ``sys_updated_on``.
    Records satisfy the same shape a real connector would emit at the
    ingestion boundary.
    """

    def __init__(self, articles: list[dict]) -> None:
        self._articles = [a for a in articles if a["workflow_state"] == "published"]

    async def pages(self, *, since: str | None) -> AsyncIterator[Page]:
        filtered = sorted(
            (a for a in self._articles if since is None or a["sys_updated_on"] > since),
            key=lambda a: a["sys_updated_on"],
        )
        if not filtered:
            return
        records = tuple(
            IngestedRecord(
                tenant="acme",
                connector="servicenow",
                connector_version="1.0.0",
                corpus="kb_knowledge",
                doc_id=article["sys_id"],
                body=article["text"],
                body_mime="text/html",
                cursor_value=article["sys_updated_on"],
                acl=_KB_ACL[article["kb_knowledge_base"]],
                citation_fields={
                    "url": f"https://acme.service-now.com/kb_view.do?sysparm_article={article['sys_id']}",
                    "title": article["short_description"],
                    "updated_at": datetime.fromisoformat(article["sys_updated_on"]),
                },
                raw=article,
            )
            for article in filtered
        )
        yield Page(records=records, next_cursor=filtered[-1]["sys_updated_on"])


# ---------------------------------------------------------------------------
# End-to-end
# ---------------------------------------------------------------------------


async def test_servicenow_kb_knowledge_ingests_end_to_end() -> None:
    spec = IngestionSpec(
        corpus="kb_knowledge",
        capability="list_kb_articles",
        cursor_field="sys_updated_on",
        body_field="text",
        body_mime="text/html",
        chunk_tokens=128,
        chunk_overlap=16,
        acl_field="kb_knowledge_base",
        sensitivity_default=DataClass.INTERNAL,
    )
    # Tenant-scoped classification: internal-ops => CONFIDENTIAL.
    sensitivity = SensitivityConfig(
        acl_label_map={
            "internal-ops": DataClass.CONFIDENTIAL,
            "public-help": DataClass.INTERNAL,
        },
        default=DataClass.INTERNAL,
    )

    memory = InMemoryEnterpriseMemory()
    outcome = await backfill_workflow(
        ServiceNowKbSource(_KB_ARTICLES),
        spec=spec,
        memory=memory,
        sensitivity_config=sensitivity,
    )

    # All three published articles landed.
    assert outcome.documents_seen == 3
    assert memory.document_count() == 3
    # Cursor advanced to the newest published article.
    assert outcome.last_cursor == "2024-01-07T12:00:00"

    # Sensitivity was recorded per chunk, keyed off the KB base.
    # - kb-002 (internal-ops) => CONFIDENTIAL from the ACL map.
    # - kb-001 (public-help, clean body) => INTERNAL from ACL map.
    # - kb-003 (public-help, but body contains an email) => PII from
    #   the DLP fallback -- exactly the behaviour the classifier
    #   promised: pick the strictest signal across all sources.
    for chunk in memory.all_chunks():
        if chunk.doc_id == "kb-002":
            assert chunk.data_class is DataClass.CONFIDENTIAL
            assert any(s.startswith("acl:") for s in chunk.sensitivity_sources)
        elif chunk.doc_id == "kb-001":
            assert chunk.data_class is DataClass.INTERNAL
            assert any(s.startswith("acl:") for s in chunk.sensitivity_sources)
        elif chunk.doc_id == "kb-003":
            assert chunk.data_class is DataClass.PII
            assert "dlp:regex" in chunk.sensitivity_sources
        else:
            raise AssertionError(f"unexpected doc_id {chunk.doc_id!r}")

    # Citation carries the ServiceNow-shaped URL for every chunk.
    for chunk in memory.all_chunks():
        assert chunk.citation.url.startswith("https://acme.service-now.com/")
        assert chunk.citation.source_connector == "servicenow"

    # -- Query-time ACL enforcement ------------------------------------

    # An on-call engineer sees the runbook.
    oncall = frozenset({"user:carol", "group:kb-oncall"})
    oncall_hits = await memory.search(
        tenant="acme", query="failover", caller_principals=oncall
    )
    assert any(h.doc_id == "kb-002" for h in oncall_hits)

    # A regular employee does not.
    employee = frozenset({"user:dave", "group:kb-public"})
    employee_hits = await memory.search(
        tenant="acme", query="failover", caller_principals=employee
    )
    assert all(h.doc_id != "kb-002" for h in employee_hits)

    # Both can still see the public password-reset article.
    reset_hits = await memory.search(
        tenant="acme", query="reset", caller_principals=employee
    )
    assert any(h.doc_id == "kb-001" for h in reset_hits)


async def test_delta_run_after_new_article_picks_it_up() -> None:
    spec = IngestionSpec(
        corpus="kb_knowledge",
        capability="list_kb_articles",
        cursor_field="sys_updated_on",
        acl_field="kb_knowledge_base",
    )
    source = ServiceNowKbSource(_KB_ARTICLES)
    memory = InMemoryEnterpriseMemory()

    first = await backfill_workflow(source, spec=spec, memory=memory)
    assert first.documents_seen == 3

    # Author publishes a new article after the backfill cursor.
    new_article = {
        "sys_id": "kb-004",
        "short_description": "SSO troubleshooting",
        "text": "<p>Check Keycloak logs first, then IdP metadata.</p>",
        "sys_updated_on": "2024-01-08T08:00:00",
        "kb_knowledge_base": "public-help",
        "workflow_state": "published",
    }
    updated_articles = [*_KB_ARTICLES, new_article]
    from ingestion import delta_workflow

    second = await delta_workflow(
        ServiceNowKbSource(updated_articles),
        spec=spec,
        memory=memory,
        since=first.last_cursor or "",
    )
    assert second.documents_seen == 1
    assert memory.document_count() == 4
    assert second.last_cursor == "2024-01-08T08:00:00"