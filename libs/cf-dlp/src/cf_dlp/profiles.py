"""Tenant DLP profiles: turn hits into an :class:`Action`.

Scanners produce *hits* (what was found); profiles produce *decisions*
(what to do about them). Splitting the two lets us swap scanners
without touching policy and lets tenants tune per-data-class
strictness without changing rules.

Three profiles ship out of the box; a control-plane operator can
build others via :class:`DlpProfile` directly.

* :data:`PROFILE_STRICT` -- refuse on PHI / GxP / restricted, redact
  on PII / financial. Intended for regulated tenants (default in
  production).
* :data:`PROFILE_PERMISSIVE` -- redact everything, refuse nothing.
  Intended for developer / staging tenants where breaking a
  workflow is worse than a leak.
* :data:`PROFILE_SHADOW` -- allow everything, but the caller still
  gets the hit list so it can log without blocking. Intended for
  the two-week per-tenant rollout window the phase plan calls out.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from pydantic import Field

from cf_core._base import CFModel
from cf_core.residency import DataClass

from cf_dlp.models import Action


class DlpProfile(CFModel):
    """Per-tenant mapping from :class:`DataClass` to :class:`Action`.

    ``default`` applies when a hit's data class is not in
    ``actions``. ``name`` is opaque; the control plane keys off it
    for audit rows.
    """

    name: str
    actions: Mapping[DataClass, Action] = Field(default_factory=dict)
    default: Action = Action.REDACT

    def action_for(self, data_class: DataClass) -> Action:
        return self.actions.get(data_class, self.default)

    def resolve(self, data_classes: frozenset[DataClass]) -> Action:
        """Return the strictest action across ``data_classes``.

        Strictness order: REFUSE > REDACT > ALLOW. Called by
        :func:`cf_dlp.scan.scan_payload` after the scanner has run.
        """

        if not data_classes:
            return Action.ALLOW
        best = Action.ALLOW
        for dc in data_classes:
            candidate = self.action_for(dc)
            if candidate == Action.REFUSE:
                return Action.REFUSE
            if candidate == Action.REDACT and best == Action.ALLOW:
                best = Action.REDACT
        return best


PROFILE_STRICT: Final[DlpProfile] = DlpProfile(
    name="strict",
    actions={
        DataClass.PUBLIC: Action.ALLOW,
        DataClass.INTERNAL: Action.ALLOW,
        DataClass.CONFIDENTIAL: Action.REDACT,
        DataClass.RESTRICTED: Action.REFUSE,
        DataClass.PII: Action.REDACT,
        DataClass.PHI: Action.REFUSE,
        DataClass.GXP: Action.REFUSE,
    },
    default=Action.REFUSE,
)


PROFILE_PERMISSIVE: Final[DlpProfile] = DlpProfile(
    name="permissive",
    actions={
        DataClass.PUBLIC: Action.ALLOW,
        DataClass.INTERNAL: Action.ALLOW,
    },
    default=Action.REDACT,
)


PROFILE_SHADOW: Final[DlpProfile] = DlpProfile(
    name="shadow",
    actions={},
    default=Action.ALLOW,
)


__all__ = [
    "DlpProfile",
    "PROFILE_PERMISSIVE",
    "PROFILE_SHADOW",
    "PROFILE_STRICT",
]
