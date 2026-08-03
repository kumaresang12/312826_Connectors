"""Minimal parser for the OpenFGA `.fga` DSL.

Supported grammar (deliberately narrow):

    model
      schema 1.1

    type <name>
      relations
        define <rel>: [<type>[, <type>...]]                    # direct/this
        define <rel>: <other_rel>                              # computed_userset
        define <rel>: [<type>] or <other_rel>                  # union of direct + computed
        define <rel>: <other_rel> from <parent_rel>            # tuple_to_userset

Anything else — `and`, `but not`, wildcards, conditions — raises
`AuthorizationModelError`. We prefer loud failure to silent under-
enforcement.

The parser is small on purpose: the OpenFGA server itself is the
authoritative implementation for a live deployment; ours only has to
be faithful enough that the in-memory walker returns the same answers
as the server would for the reference model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from cf_authz.errors import AuthorizationModelError

RelationForm = Literal["this", "computed_userset", "tuple_to_userset", "union"]


@dataclass(frozen=True, slots=True)
class RelationDefinition:
    """One `define <rel>: ...` line in a `type` block."""

    name: str
    form: RelationForm
    # `this` populates `direct_types`; `computed_userset` populates `computed`;
    # `tuple_to_userset` populates `computed` (the child relation) and `tupleset`
    # (the parent relation to walk); `union` may set any combination.
    direct_types: tuple[str, ...] = ()
    computed: str | None = None
    tupleset: str | None = None


@dataclass(frozen=True, slots=True)
class TypeDefinition:
    """A `type <name>` block."""

    name: str
    relations: tuple[RelationDefinition, ...] = ()

    def relation(self, name: str) -> RelationDefinition | None:
        for r in self.relations:
            if r.name == name:
                return r
        return None


@dataclass(frozen=True, slots=True)
class AuthorizationModel:
    """A parsed authorization model."""

    schema_version: str
    types: tuple[TypeDefinition, ...] = field(default_factory=tuple)

    def type(self, name: str) -> TypeDefinition | None:
        for t in self.types:
            if t.name == name:
                return t
        return None


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def _strip_comment(line: str) -> str:
    """Remove a trailing `# ...` comment while preserving `#`s in userset
    references (e.g. `tenant#member`).

    A `#` starts a comment only when it is at the beginning of the line or
    preceded by whitespace.
    """
    out: list[str] = []
    prev_ws = True
    for ch in line:
        if ch == "#" and prev_ws:
            break
        out.append(ch)
        prev_ws = ch.isspace()
    return "".join(out)


def parse_fga_model(source: str) -> AuthorizationModel:
    """Parse the DSL into an `AuthorizationModel`.

    The parser is line-oriented: comments (`#`) and blank lines are
    ignored. Indentation is not significant beyond section separation,
    but for readability we still expect the canonical layout the
    OpenFGA playground emits.
    """
    lines = [_strip_comment(ln).rstrip() for ln in source.splitlines()]
    lines = [ln for ln in lines if ln.strip()]

    if not lines:
        raise AuthorizationModelError("empty model file")

    idx = 0
    if lines[idx].strip() != "model":
        raise AuthorizationModelError(f"expected `model` header, got {lines[idx]!r}")
    idx += 1

    schema = _expect_schema(lines[idx])
    idx += 1

    types: list[TypeDefinition] = []
    while idx < len(lines):
        line = lines[idx].strip()
        if not line.startswith("type "):
            raise AuthorizationModelError(f"expected `type <name>`, got {line!r}")
        type_name = line[len("type ") :].strip()
        if not type_name.isidentifier():
            raise AuthorizationModelError(f"invalid type name {type_name!r}")
        idx += 1

        relations: list[RelationDefinition] = []
        if idx < len(lines) and lines[idx].strip() == "relations":
            idx += 1
            while idx < len(lines) and lines[idx].strip().startswith("define "):
                relations.append(_parse_relation(lines[idx].strip()))
                idx += 1
        types.append(TypeDefinition(name=type_name, relations=tuple(relations)))

    _check_no_duplicate_types(types)
    return AuthorizationModel(schema_version=schema, types=tuple(types))


def _expect_schema(line: str) -> str:
    stripped = line.strip()
    if not stripped.startswith("schema "):
        raise AuthorizationModelError(f"expected `schema <version>`, got {stripped!r}")
    return stripped[len("schema ") :].strip()


def _parse_relation(line: str) -> RelationDefinition:
    # `define <name>: <body>`
    body = line[len("define ") :]
    if ":" not in body:
        raise AuthorizationModelError(f"missing ':' in relation definition: {line!r}")
    name, rhs = (part.strip() for part in body.split(":", 1))
    if not name.isidentifier():
        raise AuthorizationModelError(f"invalid relation name {name!r}")
    return _parse_rhs(name, rhs)


def _parse_rhs(name: str, rhs: str) -> RelationDefinition:
    """Parse the right-hand side of `define <name>:`.

    Order of checks matters — `[T] or rel` must be recognised as a
    union before we fall through to the plain forms.
    """
    if " or " in rhs:
        left, right = (part.strip() for part in rhs.split(" or ", 1))
        if " or " in right:
            raise AuthorizationModelError(
                f"only one `or` is supported per relation ({name!r})"
            )
        # Left side must be a direct-types bracket; right side is either
        # a bare relation (computed_userset) or `<rel> from <parent>`
        # (tuple_to_userset).
        direct_types = _parse_direct_types(left, owner=name)
        if " from " in right:
            child, parent = (part.strip() for part in right.split(" from ", 1))
            if not (_is_identifier(child) and _is_identifier(parent)):
                raise AuthorizationModelError(
                    f"union right side `<rel> from <parent>` requires bare names in {name!r}"
                )
            return RelationDefinition(
                name=name,
                form="union",
                direct_types=direct_types,
                computed=child,
                tupleset=parent,
            )
        if not _is_identifier(right):
            raise AuthorizationModelError(
                f"right side of `or` must be `<rel>` or `<rel> from <parent>` in {name!r}"
            )
        return RelationDefinition(
            name=name,
            form="union",
            direct_types=direct_types,
            computed=right,
        )

    if rhs.startswith("["):
        return RelationDefinition(
            name=name,
            form="this",
            direct_types=_parse_direct_types(rhs, owner=name),
        )

    if " from " in rhs:
        child, parent = (part.strip() for part in rhs.split(" from ", 1))
        if not (_is_identifier(child) and _is_identifier(parent)):
            raise AuthorizationModelError(
                f"`<rel> from <parent>` requires bare names in {name!r}"
            )
        return RelationDefinition(
            name=name,
            form="tuple_to_userset",
            computed=child,
            tupleset=parent,
        )

    if _is_identifier(rhs):
        return RelationDefinition(name=name, form="computed_userset", computed=rhs)

    raise AuthorizationModelError(
        f"unsupported relation body in {name!r}: {rhs!r}"
    )


def _parse_direct_types(fragment: str, *, owner: str) -> tuple[str, ...]:
    if not (fragment.startswith("[") and fragment.endswith("]")):
        raise AuthorizationModelError(
            f"expected `[type, ...]` in direct-types for {owner!r}, got {fragment!r}"
        )
    inside = fragment[1:-1].strip()
    if not inside:
        raise AuthorizationModelError(f"empty direct-types list for {owner!r}")
    parts = tuple(p.strip() for p in inside.split(","))
    for p in parts:
        # Allow `tenant#member` — a userset reference — as a direct type.
        base = p.split("#", 1)[0]
        if not _is_identifier(base):
            raise AuthorizationModelError(
                f"invalid direct type {p!r} in {owner!r}"
            )
    return parts


def _is_identifier(s: str) -> bool:
    return bool(s) and s.replace("_", "a").isalnum() and not s[0].isdigit()


def _check_no_duplicate_types(types: list[TypeDefinition]) -> None:
    seen: set[str] = set()
    for t in types:
        if t.name in seen:
            raise AuthorizationModelError(f"duplicate type {t.name!r}")
        seen.add(t.name)
        rel_seen: set[str] = set()
        for r in t.relations:
            if r.name in rel_seen:
                raise AuthorizationModelError(
                    f"duplicate relation {r.name!r} on type {t.name!r}"
                )
            rel_seen.add(r.name)


__all__ = [
    "AuthorizationModel",
    "RelationDefinition",
    "TypeDefinition",
    "parse_fga_model",
]
