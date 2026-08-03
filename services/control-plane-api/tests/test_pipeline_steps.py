"""Pipeline plane P5 — governed steps (``dlp`` / ``classify``).

Covers the three things that make a governance step trustworthy rather than
decorative:

* it **acts** — PII is redacted, PHI is refused, and a refused record never
  reaches a sink;
* it is **deterministic** — the P4 approval reconciler re-runs it to reproduce
  the payloads a human approved, so the same records must always produce the
  same output;
* it **cannot be bypassed** — a misconfigured step fails the whole fan-out
  instead of being skipped.

The scanner is the real :class:`cf_dlp.RegexScanner`, not a fake: the point of
P5 is that a pipeline governs records with the *same* rules the ingestion lane
uses, and a fake scanner would test the plumbing while hiding whether the two
lanes actually agree.
"""

from __future__ import annotations

import pytest
from cf_core.residency import DataClass
from control_plane_api.pipeline_sinks import (
    STATUS_FAILED,
    STATUS_OK,
    STATUS_SKIPPED,
    SinkContext,
    SinkResolver,
    apply_fan_out,
    fan_out,
)
from control_plane_api.pipeline_steps import (
    StepError,
    apply_steps,
    build_step,
    text_leaves,
    validate_steps,
)
from control_plane_api.records import (
    PipelineRecord,
    PipelineRunRecord,
    RunRecord,
)
from control_plane_api.repository import InMemoryRepository

DLP = {"type": "dlp", "profile": "strict"}
CLASSIFY = {"type": "classify"}

#: Redacted under PROFILE_STRICT (email is PII → REDACT).
PII_RECORD = {"number": "INC001", "caller": "ada@example.com"}
#: Refused under PROFILE_STRICT (MRN is PHI → REFUSE).
PHI_RECORD = {"number": "INC002", "notes": "patient MRN 4471902 admitted"}
CLEAN_RECORD = {"number": "INC003", "short_description": "printer offline"}


class RecordingSink:
    def __init__(self) -> None:
        self.calls: list[SinkContext] = []

    async def deliver(self, ctx: SinkContext) -> int:
        self.calls.append(ctx)
        return len(ctx.records)


def _pipeline(*, steps: list[dict], sinks: list[dict] | None = None) -> PipelineRecord:
    return PipelineRecord(
        tenant_id="acme",
        name="p",
        source={"connection_id": "c1", "capability": "list_incidents"},
        steps=steps,
        sinks=sinks if sinks is not None else [{"sink_type": "cognee"}],
    )


def _run(records: list[dict]) -> RunRecord:
    return RunRecord(
        tenant_id="acme",
        instance_id="c1",
        capability="list_incidents",
        status="succeeded",
        records=records,
    )


# ---------------------------------------------------------------------------
# The dlp step
# ---------------------------------------------------------------------------


def test_dlp_step_redacts_pii_in_place() -> None:
    gov = apply_steps([DLP], [dict(PII_RECORD)])

    assert len(gov.records) == 1
    assert gov.records[0]["caller"] == "[EMAIL]"
    # Untouched fields survive verbatim — a redaction is not a rewrite.
    assert gov.records[0]["number"] == "INC001"
    assert gov.outcomes[0].redacted == 1
    assert gov.outcomes[0].refused == 0


def test_dlp_step_drops_a_refused_record_whole() -> None:
    """A REFUSE removes the record, not just the offending field.

    Delivering the rest of it would ship a record the profile said must not
    leave the platform, minus the evidence that it should not have.
    """

    gov = apply_steps([DLP], [dict(PHI_RECORD)])

    assert gov.records == []
    assert gov.outcomes[0].refused == 1
    assert "refused" in (gov.outcomes[0].detail or "")


def test_dlp_step_keeps_siblings_of_a_refused_record() -> None:
    gov = apply_steps([DLP], [dict(PHI_RECORD), dict(CLEAN_RECORD)])

    assert [r["number"] for r in gov.records] == ["INC003"]
    assert (gov.outcomes[0].records_in, gov.outcomes[0].records_out) == (2, 1)


def test_dlp_step_reaches_nested_fields() -> None:
    """Connector records nest, and the nested field is often the sensitive one."""

    gov = apply_steps(
        [DLP], [{"id": "1", "assignee": {"email": "bob@example.com"}, "tags": ["ok"]}]
    )

    assert gov.records[0]["assignee"]["email"] == "[EMAIL]"
    assert gov.records[0]["tags"] == ["ok"]


def test_dlp_step_can_be_scoped_to_named_fields() -> None:
    gov = apply_steps(
        [{"type": "dlp", "profile": "strict", "fields": ["caller"]}],
        [{"caller": "ada@example.com", "reporter": "eve@example.com"}],
    )

    assert gov.records[0]["caller"] == "[EMAIL]"
    # Not listed, so not scanned — the operator narrowed the step deliberately.
    assert gov.records[0]["reporter"] == "eve@example.com"


def test_shadow_profile_observes_without_changing_anything() -> None:
    gov = apply_steps([{"type": "dlp", "profile": "shadow"}], [dict(PHI_RECORD)])

    assert gov.records == [PHI_RECORD]
    assert (gov.outcomes[0].refused, gov.outcomes[0].redacted) == (0, 0)


def test_a_clean_record_is_returned_unchanged() -> None:
    gov = apply_steps([DLP], [dict(CLEAN_RECORD)])

    assert gov.records == [CLEAN_RECORD]
    assert gov.outcomes[0].redacted == 0


# ---------------------------------------------------------------------------
# The classify step
# ---------------------------------------------------------------------------


def test_classify_step_derives_a_class_per_record() -> None:
    gov = apply_steps([CLASSIFY], [dict(PII_RECORD), dict(CLEAN_RECORD)])

    assert gov.data_classes == [DataClass.PII.value, DataClass.INTERNAL.value]
    assert gov.outcomes[0].classified == {"pii": 1, "internal": 1}


def test_classify_step_honours_a_source_label() -> None:
    gov = apply_steps(
        [CLASSIFY], [{"id": "1", "sensitivity": "Confidential", "body": "hello"}]
    )

    assert gov.data_classes == [DataClass.CONFIDENTIAL.value]


def test_classify_step_does_not_write_into_the_record() -> None:
    """The verdict travels beside the records, never inside them.

    A record flowing on to a ``connection.write`` sink with a pass-through
    mapping would otherwise post a platform field into someone else's system.
    """

    gov = apply_steps([CLASSIFY], [dict(CLEAN_RECORD)])

    assert gov.records == [CLEAN_RECORD]


def test_classify_step_falls_back_to_its_configured_default() -> None:
    gov = apply_steps(
        [{"type": "classify", "default": "restricted"}], [dict(CLEAN_RECORD)]
    )

    assert gov.data_classes == [DataClass.RESTRICTED.value]


def test_classify_step_maps_an_acl_scope_to_a_class() -> None:
    gov = apply_steps(
        [
            {
                "type": "classify",
                "acl_field": "kb_knowledge_base",
                "acl_map": {"hr-private": "restricted"},
            }
        ],
        [{"id": "1", "kb_knowledge_base": "hr-private", "body": "policy"}],
    )

    assert gov.data_classes == [DataClass.RESTRICTED.value]


def test_strictest_summarises_the_run() -> None:
    gov = apply_steps([CLASSIFY], [dict(CLEAN_RECORD), dict(PII_RECORD)])

    assert gov.strictest == DataClass.PII.value


def test_no_classify_step_means_no_declared_classes() -> None:
    gov = apply_steps([DLP], [dict(CLEAN_RECORD)])

    assert gov.data_classes == [None]
    assert gov.strictest is None


# ---------------------------------------------------------------------------
# Ordering — the trap this design exists to avoid
# ---------------------------------------------------------------------------


def test_classify_after_dlp_still_sees_the_unredacted_record() -> None:
    """The ordering guarantee, and the whole reason originals are kept.

    A ``classify`` declared *after* a ``dlp`` must not read the redaction as
    an absence of sensitive content, or adding DLP to a pipeline would
    silently downgrade its classification — governance weakening the label it
    was added to protect.
    """

    after = apply_steps([DLP, CLASSIFY], [dict(PII_RECORD)])
    before = apply_steps([CLASSIFY, DLP], [dict(PII_RECORD)])

    assert after.data_classes == [DataClass.PII.value]
    assert after.data_classes == before.data_classes
    # ...and the record really was redacted either way.
    assert after.records[0]["caller"] == "[EMAIL]"
    assert before.records[0]["caller"] == "[EMAIL]"


def test_a_second_classify_can_only_tighten() -> None:
    gov = apply_steps(
        [{"type": "classify", "default": "restricted"}, {"type": "classify"}],
        [dict(CLEAN_RECORD)],
    )

    # The second step's own signals say INTERNAL; the first said RESTRICTED.
    # A declared class is a signal, not a ceiling, so the stricter one holds.
    assert gov.data_classes == [DataClass.RESTRICTED.value]


def test_steps_are_deterministic() -> None:
    """What the P4 approval reconciler depends on to reproduce a digest."""

    records = [dict(PII_RECORD), dict(CLEAN_RECORD), dict(PHI_RECORD)]
    first = apply_steps([CLASSIFY, DLP], [dict(r) for r in records])
    second = apply_steps([CLASSIFY, DLP], [dict(r) for r in records])

    assert first.records == second.records
    assert first.data_classes == second.data_classes


def test_later_steps_are_skipped_once_everything_is_refused() -> None:
    gov = apply_steps([DLP, CLASSIFY], [dict(PHI_RECORD)])

    assert gov.records == []
    assert [o.type for o in gov.outcomes] == ["dlp"]


def test_no_steps_leaves_records_untouched() -> None:
    """The pre-P5 fan-out is exactly the zero-step case."""

    gov = apply_steps([], [dict(PII_RECORD)])

    assert gov.records == [PII_RECORD]
    assert gov.outcomes == []
    assert gov.data_classes == [None]


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def test_unknown_step_type_is_rejected() -> None:
    with pytest.raises(StepError, match="unknown step type"):
        build_step({"type": "summarise"})


def test_unknown_dlp_profile_is_rejected() -> None:
    with pytest.raises(StepError, match="unknown dlp profile"):
        build_step({"type": "dlp", "profile": "lenient"})


def test_bad_dlp_fields_shape_is_rejected() -> None:
    with pytest.raises(StepError, match="must be a list"):
        build_step({"type": "dlp", "fields": "caller"})


def test_unknown_data_class_is_rejected() -> None:
    with pytest.raises(StepError, match="must be one of"):
        build_step({"type": "classify", "default": "top-secret"})


def test_bad_acl_map_value_is_rejected() -> None:
    with pytest.raises(StepError, match="acl_map"):
        build_step({"type": "classify", "acl_map": {"hr": "very-secret"}})


def test_validate_steps_names_the_offending_index() -> None:
    with pytest.raises(StepError, match=r"steps\[1\]"):
        validate_steps([DLP, {"type": "nope"}])


def test_text_leaves_ignores_non_text_and_bottoms_out() -> None:
    assert text_leaves({"a": "x", "b": 1, "c": None, "d": ["y", {"e": "z"}]}) == [
        "x",
        "y",
        "z",
    ]


# ---------------------------------------------------------------------------
# Integration with the fan-out
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_every_sink_sees_the_governed_records() -> None:
    """Steps run once, before the loop — sinks must not disagree about the data."""

    a, b = RecordingSink(), RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", a)
    resolver.register("outbound-webhook", b)

    outcomes, gov = await fan_out(
        pipeline=_pipeline(
            steps=[CLASSIFY, DLP],
            sinks=[{"sink_type": "cognee"}, {"sink_type": "outbound-webhook"}],
        ),
        source_run=_run([dict(PII_RECORD), dict(PHI_RECORD)]),
        resolver=resolver,
    )

    assert [o.status for o in outcomes] == [STATUS_OK, STATUS_OK]
    for sink in (a, b):
        assert sink.calls[0].records == [{"number": "INC001", "caller": "[EMAIL]"}]
        assert sink.calls[0].data_classes == [DataClass.PII.value]
    assert gov.outcomes[1].refused == 1


@pytest.mark.asyncio
async def test_a_sink_is_skipped_when_governance_refused_everything() -> None:
    """And the reason says so, rather than blaming the source."""

    sink = RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", sink)

    outcomes, _ = await fan_out(
        pipeline=_pipeline(steps=[DLP]),
        source_run=_run([dict(PHI_RECORD)]),
        resolver=resolver,
    )

    assert outcomes[0].status == STATUS_SKIPPED
    assert "refused by governance" in (outcomes[0].error or "")
    assert sink.calls == []


@pytest.mark.asyncio
async def test_a_broken_step_fails_every_sink_and_delivers_nothing() -> None:
    """Governance is not skippable.

    A step that cannot run leaves the records' safety unknown, so the fan-out
    refuses to deliver at all — otherwise misconfiguring a DLP step would be
    a way to turn it off.
    """

    repo = InMemoryRepository()
    sink = RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", sink)

    pipeline = await repo.create_pipeline(
        _pipeline(steps=[{"type": "dlp", "profile": "nonsense"}])
    )
    prun = await repo.create_pipeline_run(
        PipelineRunRecord(pipeline_id=pipeline.id, tenant_id="acme", status="running")
    )
    run = await repo.create_run(
        _run([dict(CLEAN_RECORD)]).model_copy(update={"pipeline_run_id": prun.id})
    )

    await apply_fan_out(repo, resolver, run)

    saved = await repo.get_pipeline_run(prun.id)
    assert saved is not None
    assert saved.status == "failed"
    assert saved.sink_delivery[0]["status"] == STATUS_FAILED
    assert "StepError" in saved.sink_delivery[0]["error"]
    assert sink.calls == []


@pytest.mark.asyncio
async def test_the_run_records_what_each_step_did() -> None:
    """Because a pipeline that silently drops records has to be explainable."""

    repo = InMemoryRepository()
    resolver = SinkResolver()
    resolver.register("cognee", RecordingSink())

    pipeline = await repo.create_pipeline(_pipeline(steps=[CLASSIFY, DLP]))
    prun = await repo.create_pipeline_run(
        PipelineRunRecord(pipeline_id=pipeline.id, tenant_id="acme", status="running")
    )
    run = await repo.create_run(
        _run([dict(PII_RECORD), dict(PHI_RECORD), dict(CLEAN_RECORD)]).model_copy(
            update={"pipeline_run_id": prun.id}
        )
    )

    await apply_fan_out(repo, resolver, run)

    saved = await repo.get_pipeline_run(prun.id)
    assert saved is not None
    assert saved.status == "succeeded"
    assert [s["type"] for s in saved.steps_applied] == ["classify", "dlp"]
    dlp_row = saved.steps_applied[1]
    assert (dlp_row["records_in"], dlp_row["records_out"]) == (3, 2)
    assert dlp_row["refused"] == 1
    assert dlp_row["redacted"] == 1
    assert saved.steps_applied[0]["classified"] == {"pii": 1, "phi": 1, "internal": 1}
