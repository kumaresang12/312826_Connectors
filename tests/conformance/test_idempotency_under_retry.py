"""Idempotency-under-retry conformance test.

Platform guarantee (ADR-0003): running the same
``(plan, idempotency_key)`` pair twice must have the same externally
observable effect as running it once. This is what makes the platform's
at-least-once semantic safe.

The test here is *structural* rather than *side-effectual*: since we
can't observe writes to external systems from a unit test, we assert
the connector's own ``execute()`` output is deterministic under the
same inputs \u2014 the property connectors must uphold, and which real
sinks (idempotent by construction, per ADR-0003) rely on.

Connectors whose ``execute()`` output is *legitimately* non-deterministic
(e.g. a REST poller with server-side pagination that isn't
resume-stable) MUST override this test in their own conformance
harness with the equivalent proof against the target system.
"""

from __future__ import annotations

from cf_sdk import RunContext

from tests.conformance.conftest import ConformanceTarget, execute_all


async def test_execute_is_deterministic_under_retry(
    conformance_target: ConformanceTarget,
    run_context: RunContext,
) -> None:
    plugin = conformance_target.plugin_cls()
    config = conformance_target.build_config()

    plan = await plugin.plan(config, conformance_target.capability, conformance_target.input)

    # First attempt.
    first = await execute_all(plugin, run_context, config, plan)

    # Second attempt with the SAME idempotency_key + plan \u2014 must yield
    # the same records in the same order.
    second = await execute_all(plugin, run_context, config, plan)

    assert first == second, (
        "execute() output changed across attempts with identical idempotency_key + plan; "
        f"first={first}\nsecond={second}"
    )


async def test_plan_is_stable_for_same_inputs(
    conformance_target: ConformanceTarget,
) -> None:
    """Calling ``plan()`` twice with the same inputs must be equivalent.

    We compare ``plan_id`` and ``capability`` \u2014 the fields the runtime
    routes on. Connectors may reuse a plan across attempts (common) or
    generate a fresh one that is *equivalent*, so we don't demand
    reference equality.
    """
    plugin = conformance_target.plugin_cls()
    config = conformance_target.build_config()

    p1 = await plugin.plan(config, conformance_target.capability, conformance_target.input)
    p2 = await plugin.plan(config, conformance_target.capability, conformance_target.input)

    assert p1.capability == p2.capability
    assert p1.plan_id == p2.plan_id, (
        "plan() returned different plan_ids for identical inputs; "
        "runtime relies on plan_id equality to route retries"
    )
