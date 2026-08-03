"""Normalised ACL scope + intersection helpers.

Different sources speak different ACL vocabularies:

* SharePoint yields SIDs (``S-1-5-21-...``) or Entra ID group objects.
* ServiceNow ``kb_knowledge_base`` yields role names or group ``sys_id``.
* Confluence yields space-permission group keys.

We collapse all three into a bag of opaque **principal strings**
namespaced by kind::

    "user:{id}"      -- a specific user
    "group:{id}"     -- a group/role/space membership
    "role:{name}"    -- a KB / RBAC role
    "public"         -- the record is world-readable inside the tenant

Query-time enforcement is a set-intersection test between the
caller's normalised principal bag and the record's principal bag; a
record is visible iff the intersection is non-empty *or* the record
carries the ``public`` sentinel.

Kept out of :mod:`cf_core` because ACL normalisation is a per-source
concern that would balloon the framework surface. It lives here so
the ingestion service and the (future) retrieval service share it
without a cross-repo dependency.
"""

from __future__ import annotations

from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict, Field

PUBLIC = "public"


class AclScope(BaseModel):
    """A record's readability scope.

    ``principals`` is a set of namespaced principal strings; the empty
    set + ``public=False`` means "no one can see this" (which the
    ingestion service treats as a poison record and refuses to
    upsert).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    principals: frozenset[str] = Field(default_factory=frozenset)
    public: bool = Field(
        default=False,
        description=(
            "When true, the record is readable by any authenticated "
            "user in the tenant regardless of ``principals``."
        ),
    )

    @classmethod
    def public_scope(cls) -> AclScope:
        return cls(public=True)

    @classmethod
    def from_iterable(
        cls,
        principals: Iterable[str],
        *,
        public: bool = False,
    ) -> AclScope:
        return cls(principals=frozenset(principals), public=public)

    def is_empty(self) -> bool:
        return not self.public and not self.principals


def principals_intersect(
    scope: AclScope, caller: Iterable[str]
) -> bool:
    """True iff *caller* can read a record with :class:`AclScope` *scope*.

    ``caller`` is the caller's own bag of normalised principals --
    usually ``{"user:{sub}", "group:g1", "group:g2", ...}``. Callers
    with an empty bag can only see ``public`` records.
    """

    if scope.public:
        return True
    caller_set = set(caller)
    if not caller_set:
        return False
    return bool(scope.principals & caller_set)


__all__ = ["PUBLIC", "AclScope", "principals_intersect"]
