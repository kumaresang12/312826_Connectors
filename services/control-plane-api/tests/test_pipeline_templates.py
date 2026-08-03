"""Pipeline plane P7 — the template catalogue.

Covers ``docs/connectors/pipelines.md`` §8.2 and
:mod:`control_plane_api.routers.pipeline_templates`.

The load-bearing test here is not that the endpoint returns JSON — it is
:func:`test_every_template_would_be_accepted_by_create`. A template's whole
value is that saving it works on the first try, so every entry is walked
through the *same* validators ``POST /v1/pipelines`` uses. A template that
ships a misspelled DLP profile or a sink the registry does not know would
otherwise reach an operator as "the builder is broken".
"""

from __future__ import annotations

import pytest
from control_plane_api import pipeline_schedule, pipeline_steps
from control_plane_api.routers import pipeline_templates
from control_plane_api.routers.sinks import sink_type_ids
from httpx import AsyncClient

ENDPOINT = "/v1/pipeline-templates"


@pytest.mark.asyncio
async def test_list_templates_returns_the_catalogue(client: AsyncClient) -> None:
    resp = await client.get(ENDPOINT)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, list)
    assert len(body) == len(pipeline_templates.TEMPLATES)

    by_id = {t["id"]: t for t in body}
    assert "s3-to-cognee" in by_id, "the P7 reference template must ship"

    s3 = by_id["s3-to-cognee"]
    assert s3["source_package"] == "aws-s3"
    assert s3["trigger"] == {"type": "schedule", "schedule": "15m"}
    assert [s["type"] for s in s3["steps"]] == ["dlp", "classify"]
    assert [s["sink_type"] for s in s3["sinks"]] == ["cognee"]


@pytest.mark.asyncio
async def test_catalogue_is_not_a_subpath_of_pipelines(client: AsyncClient) -> None:
    """The catalogue must stay off the ``/v1/pipelines`` namespace.

    ``PipelineIdPath`` matches any ``[A-Za-z0-9_-]+``, so a nested
    ``/v1/pipelines/templates`` makes ``templates`` a reserved pipeline id: a
    ``GET`` can be rescued by declaring the literal first, but ``PATCH`` and
    ``DELETE`` have no literal to declare and fall through to the item route,
    answering 422/404 where the method contract requires 405. This asserts the
    nested path is *not* the catalogue, so moving it back there fails here
    rather than in the OpenAPI contract fuzz.
    """

    nested = await client.get("/v1/pipelines/templates")
    assert nested.status_code == 404, (
        "the catalogue must not live under /v1/pipelines — see the module "
        "docstring for why the nested path cannot answer 405 correctly"
    )

    resp = await client.get(ENDPOINT)
    assert resp.status_code == 200, resp.text
    assert isinstance(resp.json(), list)


@pytest.mark.asyncio
async def test_unlisted_methods_are_rejected(client: AsyncClient) -> None:
    """A read-only catalogue answers 405, not 422, for a write.

    This is the check the nested path could not pass: with no ``{id}`` route to
    fall through to, FastAPI reports the method as unsupported instead of
    trying to parse a body.
    """

    for method in ("post", "patch", "delete"):
        resp = await getattr(client, method)(ENDPOINT)
        assert resp.status_code == 405, f"{method.upper()} -> {resp.status_code}"


def test_every_template_would_be_accepted_by_create() -> None:
    """Steps and sinks must pass the create-time validators verbatim."""

    known_sinks = sink_type_ids()
    for template in pipeline_templates.TEMPLATES:
        # Raises StepError on an unknown profile / malformed option, exactly as
        # the router's _validate_steps does.
        pipeline_steps.validate_steps(template.steps)

        assert template.sinks, f"{template.id}: a pipeline needs at least one sink"
        for sink in template.sinks:
            assert sink["sink_type"] in known_sinks, (
                f"{template.id}: unknown sink_type {sink['sink_type']!r}"
            )

        assert template.trigger.get("type") in {"manual", "schedule", "event"}
        if template.trigger["type"] == "schedule":
            # Parsed by the same helper the router calls, so an unparseable
            # expression cannot reach an operator as a pipeline that saves and
            # never fires.
            pipeline_schedule.first_run_at(template.trigger["schedule"])


def test_templates_leave_tenant_specific_fields_blank() -> None:
    """A template must not guess a connection or a corpus.

    Both are fields where a plausible-looking default is actively harmful: a
    guessed ``connection_id`` reads the wrong system, and a guessed corpus
    pools two tenants' data into one namespace. The console relies on these
    being falsy to know what to prompt for.
    """

    for template in pipeline_templates.TEMPLATES:
        assert not template.source.get("connection_id"), (
            f"{template.id}: source.connection_id must be blank"
        )
        for sink in template.sinks:
            corpus = sink.get("config", {}).get("corpus")
            if corpus is not None:
                assert corpus == "", f"{template.id}: corpus must be blank, not guessed"
        assert template.requires, (
            f"{template.id}: say in prose what the operator must supply"
        )


def test_template_ids_are_unique() -> None:
    ids = [t.id for t in pipeline_templates.TEMPLATES]
    assert len(ids) == len(set(ids))


def test_get_template_and_category_filter() -> None:
    assert pipeline_templates.get_template("s3-to-cognee") is not None
    assert pipeline_templates.get_template("nope") is None
    assert pipeline_templates.list_templates("Ingestion")
    assert pipeline_templates.list_templates("Nonexistent") == []
