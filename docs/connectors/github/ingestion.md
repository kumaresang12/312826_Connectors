# GitHub → Enterprise Memory ingestion

**GitHub declares no ingestion corpus.** Its manifest (`spec()`) has no
`ingestion=(...)` block, so there is no Enterprise Memory sync for GitHub today —
no scheduled lane, no `--trigger` corpus, and the webhook → memory sink no-ops for
it (see [webhook.md](./webhook.md)).

Compare S3 (`objects`) and ServiceNow (`kb_knowledge`), which each declare an
`IngestionSpec` and therefore appear in `python -m ingestion --list`. GitHub does
not:

```bash
python -m ingestion --list
#   → servicenow/kb_knowledge (capability=sync_kb) …
#   → aws-s3/objects (capability=sync_objects) …
#   (no github entry)
```

## Full path — if a corpus were declared (illustrative)

GitHub has no ingestion path today. The diagram below shows what the lane
**would** look like after adding an `issues` corpus (see the sketch further
down) — it is the same shape as [S3](../s3/ingestion.md) and
[ServiceNow](../servicenow/ingestion.md):

```
trigger: python -m ingestion --trigger --connector github --corpus issues --tenant <t>
  │        (or a Temporal Schedule, or POST /v1/trigger on :8092)
  ▼
ingestion worker          ── bootstrap.build_registry (control-plane connections + plugins)
  │                          workflow id: ingest.{tenant}.github.issues
  ▼
ConnectorCorpusSource     ── plugin.plan("list_issues") → GitHubConnector.execute()
  ▼
GitHubConnector.execute()  ── optional Bearer PAT → GET /repos/{owner}/{repo}/issues
  │                            walk Link header; issue `body` is inline (markdown)
  ▼
backfill / delta workflow ── parse markdown → chunk → classify → DLP scan
  ▼
EnterpriseMemoryPort.upsert_chunks   keyed on doc_id = number
```

Until the manifest declares that corpus, none of the above runs and
`python -m ingestion --list` shows no `github` entry.

## Why not

GitHub is wired as a pull-only **API-tool** reference (issues/PRs/commits/repo).
Those records are structured metadata an agent queries on demand via
[MCP](./mcp.md) or [REST](./rest.md) — not a document corpus that benefits from
chunking + embedding. So the connector intentionally stops at the tool lane.

## What adding a corpus would take

If you wanted issues (or PR descriptions, or repo docs) searchable in Enterprise
Memory, add an `IngestionSpec` to the GitHub manifest, mapped to a paginated read
capability. Sketch for an issues corpus:

```python
from cf_core import IngestionSpec, CitationSpec
from cf_core.residency import DataClass

ingestion=(
    IngestionSpec(
        corpus="issues",
        capability="list_issues",     # the paginated lane that drives the sync
        cursor_field="updated_at",    # GitHub issues sort by updated_at
        doc_id_field="number",        # upsert identity
        body_field="body",            # the issue body (markdown)
        body_mime="text/markdown",
        sensitivity_default=DataClass.INTERNAL,
        citation=CitationSpec(
            url="html_url",
            title="title",
            updated_at="updated_at",
        ),
    ),
)
```

Considerations specific to GitHub:

- **Cursor durability.** `list_issues` today paginates via the `Link` header and
  does not persist a per-page checkpoint the way S3's `sync_objects` and
  ServiceNow's `sync_kb` do. A resumable corpus would want a watermark on
  `updated_at` (issues already sort `updated,asc`), plus checkpoint persistence in
  `execute` — mirror the S3/ServiceNow pattern.
- **Body is inline.** An issue's `body` rides in the list response, so no
  `fetch_capability` is needed (like ServiceNow's KB, unlike S3's objects).
- **Markdown parsing.** `cf_parse` handles markdown; set `body_mime`
  accordingly so the right parser/chunker is selected.

Once the manifest declares the corpus, the rest is automatic: the ingestion lane
discovers it, the scheduled/`--trigger`/HTTP-trigger paths work unchanged, and the
webhook → memory sink stops returning `ignored` for that capability.

## Related

- The two connectors that *do* declare a corpus:
  [S3 ingestion](../s3/ingestion.md), [ServiceNow ingestion](../servicenow/ingestion.md).
- Sink design: [`docs/connectors/sink_webhook.md`](../sink_webhook.md).
- Ingestion service overview: [`services/ingestion/README.md`](../../../services/ingestion/README.md).
