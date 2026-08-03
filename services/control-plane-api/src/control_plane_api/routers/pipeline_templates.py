"""Pipeline template catalogue (``GET /v1/pipeline-templates``) — P7.

A *template* is a pre-wired pipeline definition: a trigger, a source
capability, the governed steps, and the sinks, with everything tenant-specific
left blank. It exists because the P6 builder asks an operator four questions
before anything runs — which trigger, which connection, which steps, which
sinks — and "sync my S3 bucket into memory" has one right answer to three of
them. A template supplies those three and leaves the fourth.

**Not a resource.** Templates are static, tenant-independent, and read-only,
exactly like the sink registry (P0, :mod:`routers.sinks`) — whose shape this
module deliberately mirrors, models and catalogue and route in one file.
Nothing is stored per tenant and nothing is instantiated server-side: the
console fetches the catalogue, pre-fills the builder, and the operator saves an
ordinary pipeline through ``POST /v1/pipelines``. So there is no template *row*,
no migration, and a template can never drift from the pipeline it produced — the
pipeline stops being a template's instance the moment it is created.

**Blank, not guessed.** A template never invents a ``connection_id`` or a
corpus name. Those are the fields where a wrong value is expensive (a pipeline
that reads the wrong bucket, or writes into another team's corpus), and the
operator is the only one who knows them. :attr:`PipelineTemplateOut.requires`
says in prose what they will have to supply, so the console can warn *before*
opening the builder rather than after.

**Must be creatable.** Every entry is validated against the same step engine
and sink registry the create endpoint uses (see
``tests/test_pipeline_templates.py``). A template that cannot be saved is
worse than no template: it teaches an operator that the builder is broken.

**Why a top-level path** and not ``/v1/pipelines/templates``: the pipelines
router's item routes match any ``[A-Za-z0-9_-]+`` as a pipeline id, so
``templates`` would be a reserved word there — resolvable for ``GET`` by
declaring the literal first, but ``PATCH`` and ``DELETE`` have no literal to
declare and would fall through to "update the pipeline called templates"
(answering 422/404 where the contract requires 405). A sibling path has no such
collision for any method, and templates are not a sub-collection of pipelines
anyway: they outlive every pipeline made from them.

Adding one: append a :class:`PipelineTemplateOut` below. If it needs a step
option or a sink the server does not accept yet, the test fails — which is the
point.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

router = APIRouter(prefix="/v1/pipeline-templates", tags=["pipelines"])


class PipelineTemplateOut(BaseModel):
    """One template catalogue entry.

    The graph fields (``trigger`` / ``source`` / ``steps`` / ``sinks``) are
    deliberately plain dicts in the same shape as :class:`schemas.PipelineCreate`
    accepts, so the console can spread a template straight into a builder draft
    without a translation layer that could quietly diverge from the writer.
    """

    id: str = Field(..., description="Stable template id, e.g. 's3-to-cognee'.")
    display_name: str
    description: str = ""
    #: Grouping for the console's template gallery ("Ingestion", "Eventing", …).
    category: str = "Ingestion"
    #: Suggested pipeline slug. A hint, not a reservation — two operators may
    #: use one template, so the console must still handle the 409 on collision.
    name_hint: str = ""
    #: Connector package the source connection must be built on (e.g.
    #: ``aws-s3``), so the console can filter the connection picker and say
    #: "you have no S3 connection yet" instead of offering an empty dropdown.
    source_package: str | None = None
    #: Human-readable prerequisites — what the operator has to supply.
    requires: list[str] = Field(default_factory=list)

    trigger: dict[str, Any] = Field(default_factory=lambda: {"type": "manual"})
    source: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Source graph with 'connection_id' intentionally empty — the "
            "operator picks it in the builder."
        ),
    )
    steps: list[dict[str, Any]] = Field(default_factory=list)
    sinks: list[dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# The catalogue
# ---------------------------------------------------------------------------

TEMPLATES: list[PipelineTemplateOut] = [
    PipelineTemplateOut(
        id="s3-to-cognee",
        display_name="S3 → Cognee",
        description=(
            "Sync new and changed objects from an S3 bucket into Enterprise "
            "Memory on a schedule. Records are scanned and redacted, then "
            "classified, before anything is written."
        ),
        category="Ingestion",
        name_hint="s3-to-cognee",
        source_package="aws-s3",
        requires=[
            "An AWS S3 connection (the bucket and prefix come from it)",
            "A target corpus name for the Cognee sink",
        ],
        # Every 15 minutes rather than continuously: sync_objects is resumable
        # and checkpoints its watermark, so a slower cadence costs nothing but
        # freshness and keeps a large bucket from being re-walked constantly.
        trigger={"type": "schedule", "schedule": "15m"},
        source={
            # Blank on purpose — see the module docstring.
            "connection_id": "",
            # The resumable listing capability: emits only objects modified
            # after the persisted watermark, which is what makes a repeating
            # schedule cheap instead of a full re-read every quarter hour.
            "capability": "sync_objects",
            "input": {},
        },
        steps=[
            # DLP first, then classify. The order matters and is the reverse of
            # what reads naturally: redaction destroys the evidence classify
            # reads, so a `classify` placed first would label the *unredacted*
            # record. The step engine keeps originals for exactly this reason
            # (pipeline_steps §"Ordering"), so this order is safe either way —
            # but it is the order that stays correct if that ever changes.
            {"type": "dlp", "profile": "strict"},
            {"type": "classify", "default": "internal"},
        ],
        sinks=[
            # Corpus left blank: a default here would silently pool two
            # tenants' buckets into one namespace on first save.
            {"sink_type": "cognee", "config": {"corpus": ""}},
        ],
    ),
]


def list_templates(category: str | None = None) -> list[PipelineTemplateOut]:
    """The catalogue, optionally narrowed to one category."""

    if category is None:
        return list(TEMPLATES)
    return [t for t in TEMPLATES if t.category == category]


def get_template(template_id: str) -> PipelineTemplateOut | None:
    """One entry by id, or ``None``."""

    return next((t for t in TEMPLATES if t.id == template_id), None)


@router.get(
    "",
    response_model=list[PipelineTemplateOut],
    summary="List pre-wired pipeline templates (the gallery)",
)
async def list_pipeline_templates(
    category: str | None = Query(
        default=None, description="Filter by gallery category, e.g. 'Ingestion'."
    ),
) -> list[PipelineTemplateOut]:
    """Static catalogue; a cheap re-scan on every call is fine.

    Read-only and tenant-independent — a template carries a shape, never data —
    so unlike the pipelines router this needs no permission dependency and no
    tenant scope. Nothing is instantiated here: the console pre-fills the
    builder from this and the operator saves through ``POST /v1/pipelines``.

    The filter is a lenient plain string rather than an enum, matching
    ``/v1/sinks/types``: an unknown category matches nothing instead of 422-ing.
    """

    return list_templates(category)


__all__ = [
    "TEMPLATES",
    "PipelineTemplateOut",
    "get_template",
    "list_pipeline_templates",
    "list_templates",
    "router",
]
