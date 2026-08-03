"""In-memory FGAClient with a minimal relationship walker.

Semantics — for a `check(user, relation, object)` call, `allowed` is
true iff any of the following succeeds:

1. **direct/this**  — the exact tuple `(user, relation, object)` is
   stored (or supplied as a contextual tuple), AND `user` matches one
   of the relation's `direct_types` (either by type prefix, e.g.
   `caller:*`, or by a userset direct type like `tenant#member` where
   the walker recursively checks that user has `member` on the tenant).
2. **computed_userset** — the relation resolves to `<other_rel>` on
   the same object; recurse with `(user, other_rel, object)`.
3. **union** — a direct-types bracket OR a computed relation; either
   branch succeeds.
4. **tuple_to_userset** — `<child> from <parent>`: find any tuple
   `(?, <parent>, object)` and recurse with `(user, <child>, ?)`.

Cycle protection: every recursive call carries a visited set on
`(user, relation, object)` triples; a repeat is treated as `deny`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable

from cf_authz.errors import AuthorizationError
from cf_authz.model import AuthorizationModel, RelationDefinition
from cf_authz.protocol import CheckRequest, CheckResponse, Tuple

_Triple = tuple[str, str, str]


class InMemoryFGAClient:
    """Deny-by-default in-memory FGA store.

    Not intended for production — the reference implementation is the
    OpenFGA server behind `HTTPOpenFGAClient`. This backend is here so
    tests and local dev can exercise the same policy shape without a
    sidecar.
    """

    def __init__(self, model: AuthorizationModel) -> None:
        self._model = model
        self._tuples: set[_Triple] = set()
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    async def write(self, tuples: tuple[Tuple, ...]) -> None:
        async with self._lock:
            for t in tuples:
                self._validate_tuple(t)
                self._tuples.add((t.user, t.relation, t.object))

    async def delete(self, tuples: tuple[Tuple, ...]) -> None:
        async with self._lock:
            for t in tuples:
                self._tuples.discard((t.user, t.relation, t.object))

    async def read(
        self,
        *,
        user: str | None = None,
        relation: str | None = None,
        object: str | None = None,
    ) -> tuple[Tuple, ...]:
        async with self._lock:
            snapshot = tuple(self._tuples)
        out: list[Tuple] = []
        for u, r, o in snapshot:
            if user is not None and u != user:
                continue
            if relation is not None and r != relation:
                continue
            if object is not None and o != object:
                continue
            out.append(Tuple(user=u, relation=r, object=o))
        return tuple(out)

    # ------------------------------------------------------------------
    # Reads / checks
    # ------------------------------------------------------------------

    async def check(self, request: CheckRequest) -> CheckResponse:
        async with self._lock:
            snapshot = frozenset(self._tuples)
        contextual = frozenset(
            (t.user, t.relation, t.object) for t in request.contextual_tuples
        )
        all_tuples = snapshot | contextual
        allowed, reason = self._resolve(
            user=request.tuple.user,
            relation=request.tuple.relation,
            obj=request.tuple.object,
            tuples=all_tuples,
            visited=set(),
        )
        return CheckResponse(allowed=allowed, reason=reason)

    async def list_objects(
        self, *, user: str, relation: str, type: str
    ) -> tuple[str, ...]:
        async with self._lock:
            snapshot = frozenset(self._tuples)
        prefix = f"{type}:"
        # Candidate objects: anything of the requested type that appears
        # as an `object` in the store. This is a superset of the
        # true answer; we then filter by an actual `check`.
        candidates = {o for _, _, o in snapshot if o.startswith(prefix)}
        allowed: list[str] = []
        for obj in sorted(candidates):
            ok, _ = self._resolve(
                user=user, relation=relation, obj=obj, tuples=snapshot, visited=set()
            )
            if ok:
                allowed.append(obj)
        return tuple(allowed)

    # ------------------------------------------------------------------
    # Walker
    # ------------------------------------------------------------------

    def _resolve(
        self,
        *,
        user: str,
        relation: str,
        obj: str,
        tuples: frozenset[_Triple],
        visited: set[_Triple],
    ) -> tuple[bool, str]:
        triple = (user, relation, obj)
        if triple in visited:
            return False, "cycle"
        visited = visited | {triple}

        obj_type = _type_of(obj)
        type_def = self._model.type(obj_type)
        if type_def is None:
            return False, f"unknown type {obj_type!r}"

        rel = type_def.relation(relation)
        if rel is None:
            return False, f"unknown relation {obj_type}#{relation}"

        return self._eval_relation(user, obj, rel, tuples, visited)

    def _eval_relation(  # noqa: PLR0911 — each `return` documents one branch of the OpenFGA relation forms
        self,
        user: str,
        obj: str,
        rel: RelationDefinition,
        tuples: frozenset[_Triple],
        visited: set[_Triple],
    ) -> tuple[bool, str]:
        form = rel.form
        if form == "this":
            return self._eval_this(user, obj, rel, tuples, visited)
        if form == "computed_userset":
            assert rel.computed is not None
            return self._resolve(
                user=user,
                relation=rel.computed,
                obj=obj,
                tuples=tuples,
                visited=visited,
            )
        if form == "union":
            ok, reason = self._eval_this(user, obj, rel, tuples, visited)
            if ok:
                return True, reason
            assert rel.computed is not None
            if rel.tupleset is not None:
                # Right branch is `<child> from <parent>`.
                for u, r, o in tuples:
                    if o != obj or r != rel.tupleset:
                        continue
                    ok2, reason2 = self._resolve(
                        user=user,
                        relation=rel.computed,
                        obj=u,
                        tuples=tuples,
                        visited=visited,
                    )
                    if ok2:
                        return True, reason2
                return False, f"no {rel.tupleset} tuple grants {rel.computed}"
            return self._resolve(
                user=user,
                relation=rel.computed,
                obj=obj,
                tuples=tuples,
                visited=visited,
            )
        if form == "tuple_to_userset":
            assert rel.computed is not None and rel.tupleset is not None
            # Find any (?, <parent>, obj) tuple, then recurse for
            # (user, <child>, <parent-object>).
            for u, r, o in tuples:
                if o != obj or r != rel.tupleset:
                    continue
                parent_obj = u
                ok, reason = self._resolve(
                    user=user,
                    relation=rel.computed,
                    obj=parent_obj,
                    tuples=tuples,
                    visited=visited,
                )
                if ok:
                    return True, reason
            return False, f"no {rel.tupleset} tuple grants {rel.computed}"
        raise AuthorizationError(f"unsupported relation form {form!r}")

    def _eval_this(
        self,
        user: str,
        obj: str,
        rel: RelationDefinition,
        tuples: frozenset[_Triple],
        visited: set[_Triple],
    ) -> tuple[bool, str]:
        # Direct tuple match — user is a concrete principal.
        if (user, rel.name, obj) in tuples and _user_type_permitted(user, rel.direct_types):
            return True, f"direct tuple {user}#{rel.name}@{obj}"
        # Tuple may exist but user type isn't in the direct-types list —
        # that's a not-a-match rather than an error (mirrors OpenFGA).

        # Userset direct types like `tenant:acme#member`: any stored tuple
        # `(user, member, tenant:acme)` combined with a stored `tenant:acme`
        # tuple targeting `obj` under `rel.name` allows `user`.
        for direct in rel.direct_types:
            if "#" not in direct:
                continue
            direct_type, direct_rel = direct.split("#", 1)
            for u, r, o in tuples:
                if o != obj or r != rel.name:
                    continue
                if _type_of(u) != direct_type:
                    continue
                ok, _ = self._resolve(
                    user=user,
                    relation=direct_rel,
                    obj=u,
                    tuples=tuples,
                    visited=visited,
                )
                if ok:
                    return True, f"via {direct} → {u}"
        return False, "no direct grant"

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def _validate_tuple(self, t: Tuple) -> None:
        obj_type = _type_of(t.object)
        type_def = self._model.type(obj_type)
        if type_def is None:
            raise AuthorizationError(
                f"tuple object {t.object!r} references unknown type {obj_type!r}"
            )
        rel = type_def.relation(t.relation)
        if rel is None:
            raise AuthorizationError(
                f"tuple relation {t.relation!r} not defined on type {obj_type!r}"
            )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _type_of(reference: str) -> str:
    """`tenant:acme` → `tenant`; `tenant:acme#member` → `tenant`."""
    head = reference.split("#", 1)[0]
    if ":" not in head:
        return head
    return head.split(":", 1)[0]


def _user_type_permitted(user: str, direct_types: Iterable[str]) -> bool:
    """True if `user`'s type appears in `direct_types` (concrete or userset)."""
    ut = _type_of(user)
    for direct in direct_types:
        base = direct.split("#", 1)[0]
        if base == ut:
            return True
    return False


__all__ = ["InMemoryFGAClient"]
