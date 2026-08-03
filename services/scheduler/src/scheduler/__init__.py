"""scheduler \u2014 runtime-plane rate limiting + run enqueue.

Public surface (Slice 2.8):

- ``TokenBucket`` \u2014 leaky-bucket rate limiter, async-safe.
- ``BucketStore`` Protocol + ``InMemoryBucketStore`` \u2014 pluggable
  storage; Redis backend lives behind the ``[redis]`` extra (future).
- ``SchedulerService`` \u2014 accepts run submissions, consults the bucket,
  hands accepted runs to a ``Sink``.
- ``SchedulerSettings`` \u2014 pydantic-settings config.
- ``SchedulerRateLimited`` \u2014 typed error raised when a submission is
  rejected by the rate limiter.
"""

from scheduler.buckets import (
    BucketStore,
    InMemoryBucketStore,
    TokenBucket,
)
from scheduler.quotas import (
    InMemoryQuotaRegistry,
    QuotaRegistry,
    TenantQuota,
)
from scheduler.pools import InMemoryPoolSelector, PoolSelector, is_sensitive
from scheduler.service import (
    ResidencyLookup,
    SchedulerRateLimited,
    SchedulerResidencyViolation,
    SchedulerService,
)
from scheduler.settings import SchedulerSettings

__all__ = [
    "BucketStore",
    "InMemoryBucketStore",
    "InMemoryPoolSelector",
    "InMemoryQuotaRegistry",
    "PoolSelector",
    "QuotaRegistry",
    "ResidencyLookup",
    "SchedulerRateLimited",
    "SchedulerResidencyViolation",
    "SchedulerService",
    "SchedulerSettings",
    "TenantQuota",
    "TokenBucket",
    "is_sensitive",
]

__version__ = "0.1.0"
