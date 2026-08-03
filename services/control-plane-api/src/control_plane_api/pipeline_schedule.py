"""Parsing and evaluating a pipeline's ``schedule`` trigger (P3).

``docs/connectors/pipelines.md`` §3.1 says a schedule trigger fires "when a
cron/interval elapses", and :class:`~control_plane_api.schemas.PipelineTrigger`
carries it as one free-text ``schedule`` string. This module is the only place
that string is interpreted, so the meaning of a schedule cannot drift between
the validator that accepts it at create time and the loop that fires it.

Two forms, because operators reach for both:

* **interval** — ``30s`` / ``15m`` / ``2h`` / ``1d``, optionally prefixed
  ``@every`` (``@every 15m``). Parsed here; the repo has no scheduling
  dependency and an interval needs none.
* **cron** — a standard 5-field expression (``*/5 * * * *``) plus the usual
  ``@hourly`` / ``@daily`` / ``@weekly`` / ``@monthly`` macros, evaluated with
  ``croniter``. Cron is what "every weekday at 06:00" requires, and
  hand-rolling that arithmetic is a well-known source of off-by-an-hour bugs.

Everything is UTC. A schedule that silently followed the server's local zone
would shift under a DST change or a container moving region, and a pipeline
that quietly runs an hour late is worse than one that refuses to be created.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

__all__ = [
    "InvalidSchedule",
    "describe",
    "is_interval",
    "next_after",
    "validate",
]


class InvalidSchedule(ValueError):
    """Raised for a schedule string this module cannot interpret."""


#: ``<number><unit>``, e.g. ``45s``, ``15m``, ``6h``, ``7d``.
_INTERVAL_RE = re.compile(r"^(?P<value>\d+)\s*(?P<unit>[smhd])$", re.IGNORECASE)

_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}

#: Cron macros. Spelled out rather than delegated to croniter's own handling
#: so the accepted vocabulary is identical whichever branch runs.
_MACROS = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
}

#: Floor for interval schedules. A pipeline run dispatches a connector run and
#: fans out to sinks, so sub-10s firing would queue work faster than it can
#: drain and hammer the vendor API. Operators wanting "continuously" want an
#: event trigger, not a 1s interval.
MIN_INTERVAL_SECONDS = 10


def _normalise(expr: str) -> str:
    return " ".join(expr.strip().split())


def _interval_seconds(expr: str) -> int | None:
    """Seconds for an interval expression, or ``None`` if not one."""

    candidate = _normalise(expr)
    lowered = candidate.lower()
    if lowered.startswith("@every"):
        candidate = candidate[len("@every") :].strip()
    elif lowered in _MACROS or candidate.startswith("@"):
        return None
    # A bare cron expression has spaces; an interval never does by this point.
    if " " in candidate:
        return None
    m = _INTERVAL_RE.match(candidate)
    if m is None:
        return None
    return int(m.group("value")) * _UNIT_SECONDS[m.group("unit").lower()]


def is_interval(expr: str) -> bool:
    """True when *expr* is an interval rather than a cron expression."""

    return _interval_seconds(expr) is not None


def validate(expr: str | None) -> None:
    """Raise :class:`InvalidSchedule` unless *expr* can be evaluated.

    Called from the pipeline create/update validator so a bad schedule is a
    400 at write time. A schedule only discovered to be unparseable by the
    background loop would leave a pipeline that looks active and never runs.
    """

    if expr is None or not expr.strip():
        raise InvalidSchedule("a schedule trigger needs a non-empty schedule")

    seconds = _interval_seconds(expr)
    if seconds is not None:
        if seconds < MIN_INTERVAL_SECONDS:
            raise InvalidSchedule(
                f"interval {expr!r} is below the {MIN_INTERVAL_SECONDS}s minimum"
            )
        return

    candidate = _MACROS.get(_normalise(expr).lower(), _normalise(expr))
    if candidate.startswith("@"):
        raise InvalidSchedule(f"unknown schedule macro {expr!r}")
    from croniter import croniter  # noqa: PLC0415 - optional at import time

    if not croniter.is_valid(candidate):
        raise InvalidSchedule(
            f"{expr!r} is neither an interval (15m) nor a valid cron expression"
        )


def next_after(expr: str, after: datetime) -> datetime:
    """The first firing time strictly after *after* (UTC).

    Intervals are measured from *after*, so an interval pipeline drifts with
    execution time rather than trying to catch up on a missed window — the
    intent of "every 15 minutes" is spacing, not a fixed grid. Cron keeps its
    absolute grid, which is the whole point of asking for ``0 6 * * 1-5``.
    """

    validate(expr)
    anchor = after.astimezone(UTC) if after.tzinfo else after.replace(tzinfo=UTC)

    seconds = _interval_seconds(expr)
    if seconds is not None:
        return anchor + timedelta(seconds=seconds)

    candidate = _MACROS.get(_normalise(expr).lower(), _normalise(expr))
    from croniter import croniter  # noqa: PLC0415

    nxt: datetime = croniter(candidate, anchor).get_next(datetime)
    return nxt if nxt.tzinfo else nxt.replace(tzinfo=UTC)


def describe(expr: str) -> str:
    """Short human form for logs / the console."""

    seconds = _interval_seconds(expr)
    if seconds is not None:
        return f"every {seconds}s"
    return f"cron {_MACROS.get(_normalise(expr).lower(), _normalise(expr))}"


def first_run_at(expr: str, *, now: datetime | None = None) -> datetime:
    """When a newly created/updated schedule pipeline should first fire.

    Deliberately *not* "immediately": creating a pipeline should not run it as
    a side effect, because the operator has a ``:run`` button for that and a
    surprise run against production on save is the kind of thing that gets a
    feature switched off.
    """

    return next_after(expr, now or datetime.now(UTC))
