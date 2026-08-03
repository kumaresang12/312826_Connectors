"""Health-truthfulness conformance test.

Platform guarantee: ``health()`` must return HEALTHY only when the
connector can actually process traffic, and UNHEALTHY (with a
non-empty diagnostic message) otherwise. The default implementation
returns HEALTHY iff ``validate()`` passes \u2014 override it to actually
probe the target.

The test here asserts:

- ``health()`` returns HEALTHY for a valid config the fixture declares.
- If the fixture also supplies an ``invalid_config_values`` sample,
  ``health()`` returns UNHEALTHY for it, and the returned message is
  non-empty.

Connectors that legitimately cannot construct an invalid config
(e.g. they have no fields to invalidate) opt out by setting
``invalid_config_values=None`` in their ``ConformanceTarget``.
"""

from __future__ import annotations

from cf_core import HealthStatus

from tests.conformance.conftest import ConformanceTarget


async def test_health_is_healthy_for_valid_config(
    conformance_target: ConformanceTarget,
) -> None:
    plugin = conformance_target.plugin_cls()
    config = conformance_target.build_config()

    report = await plugin.health(config)
    assert report.status is HealthStatus.HEALTHY, (
        f"health() returned {report.status} for a valid config; "
        f"message={report.message!r}"
    )


async def test_health_is_unhealthy_for_invalid_config(
    conformance_target: ConformanceTarget,
) -> None:
    invalid = conformance_target.build_invalid_config()
    if invalid is None:
        # The connector opted out \u2014 there is no invalid config to test.
        return

    plugin = conformance_target.plugin_cls()
    report = await plugin.health(invalid)
    assert report.status is HealthStatus.UNHEALTHY, (
        f"health() returned HEALTHY for a config the fixture flagged invalid; "
        f"message={report.message!r}"
    )
    assert report.message, (
        "health() returned UNHEALTHY without a diagnostic message; "
        "callers rely on the message to route the failure"
    )
