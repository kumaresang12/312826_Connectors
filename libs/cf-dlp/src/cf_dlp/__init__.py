"""cf-dlp -- P-16 DLP primitives for the connector framework.

Public surface:

* Models: :class:`Action`, :class:`ScanHit`, :class:`ScanVerdict`.
* Scanners: :class:`Scanner` protocol, :class:`RegexScanner`,
  :class:`RegexRule`, :class:`CompositeScanner`, :data:`DEFAULT_RULES`.
* Profiles: :class:`DlpProfile`, :data:`PROFILE_STRICT`,
  :data:`PROFILE_PERMISSIVE`, :data:`PROFILE_SHADOW`.
* Helpers: :func:`scan_payload`, :func:`scan_record`,
  :func:`redact`, :func:`mask_sample`.
* Errors: :class:`DlpError`, :class:`DlpRefusedError`,
  :class:`ResidencyViolationError`.

Wire adapters (the HTTP client used against ``services/dlp``) live
under :mod:`cf_dlp.adapters` behind the ``service`` extra so the
top-level import stays wire-free.
"""

from __future__ import annotations

from cf_dlp.errors import DlpError, DlpRefusedError, ResidencyViolationError
from cf_dlp.middleware import (
    DlpMiddleware,
    TenantResolver,
    install_dlp_middleware,
)
from cf_dlp.models import Action, ScanHit, ScanVerdict
from cf_dlp.profiles import (
    PROFILE_PERMISSIVE,
    PROFILE_SHADOW,
    PROFILE_STRICT,
    DlpProfile,
)
from cf_dlp.redaction import mask_sample, redact
from cf_dlp.scan import scan_payload, scan_record
from cf_dlp.scanners import (
    DEFAULT_RULES,
    CompositeScanner,
    RegexRule,
    RegexScanner,
    Scanner,
)

__all__ = [
    "Action",
    "CompositeScanner",
    "DEFAULT_RULES",
    "DlpError",
    "DlpMiddleware",
    "DlpProfile",
    "DlpRefusedError",
    "PROFILE_PERMISSIVE",
    "PROFILE_SHADOW",
    "PROFILE_STRICT",
    "RegexRule",
    "RegexScanner",
    "ResidencyViolationError",
    "ScanHit",
    "ScanVerdict",
    "Scanner",
    "TenantResolver",
    "install_dlp_middleware",
    "mask_sample",
    "redact",
    "scan_payload",
    "scan_record",
    ]
