"""Deny-by-default evaluator that walks the AST built by `parser.py`."""

from __future__ import annotations

from typing import Any

from cf_policy.models import Decision, PolicyBundle
from cf_policy.parser import (
    AllowRule,
    BoolLit,
    Cmp,
    Condition,
    DenyRule,
    Eq,
    In,
    InputRef,
    Program,
    StringOp,
    Value,
    parse,
)
from cf_policy.store import BundleStore


def resolve_bundle_id(tenant_id: str | None, name: str) -> str:
    """Canonical id: `{tenant}/{name}` for tenant-scoped, `_global/{name}` otherwise."""

    scope = tenant_id if tenant_id else "_global"
    return f"{scope}/{name}"


def _resolve_input(ref: InputRef, payload: dict[str, Any]) -> Any:
    """Walk `input.a.b.c` against the payload; return `None` if missing."""

    cur: Any = payload
    for seg in ref.path:
        if not isinstance(cur, dict) or seg not in cur:
            return None
        cur = cur[seg]
    return cur


def _resolve_value(value: Value, payload: dict[str, Any]) -> Any:
    if isinstance(value, InputRef):
        return _resolve_input(value, payload)
    return value


def _evaluate_condition(cond: Condition, payload: dict[str, Any]) -> bool:  # noqa: PLR0911, PLR0912 — one branch per safe-Rego condition form
    if isinstance(cond, BoolLit):
        return cond.value

    if isinstance(cond, Eq):
        left = _resolve_value(cond.left, payload)
        right = _resolve_value(cond.right, payload)
        equal = left == right
        return (not equal) if cond.negate else equal

    if isinstance(cond, In):
        left = _resolve_input(cond.left, payload)
        return left in cond.options

    if isinstance(cond, Cmp):
        left = _resolve_input(cond.left, payload)
        if not isinstance(left, int) or isinstance(left, bool):
            return False
        if cond.op == "<":
            return left < cond.right
        if cond.op == "<=":
            return left <= cond.right
        if cond.op == ">":
            return left > cond.right
        if cond.op == ">=":
            return left >= cond.right
        return False

    if isinstance(cond, StringOp):
        left = _resolve_input(cond.ref, payload)
        if not isinstance(left, str):
            return False
        if cond.op == "startswith":
            return left.startswith(cond.literal)
        if cond.op == "endswith":
            return left.endswith(cond.literal)

    return False  # pragma: no cover - defensive


def _rule_matches(rule: AllowRule | DenyRule, payload: dict[str, Any]) -> bool:
    return all(_evaluate_condition(c, payload) for c in rule.conditions)


def _evaluate_program(program: Program, payload: dict[str, Any]) -> Decision:
    reasons: list[str] = []
    for deny in program.deny_rules:
        if _rule_matches(deny, payload):
            reasons.append(deny.message)

    if reasons:
        return Decision(allow=False, reasons=tuple(reasons), raw={"engine": "cf-policy"})

    for rule in program.allow_rules:
        if _rule_matches(rule, payload):
            return Decision(allow=True, reasons=(), raw={"engine": "cf-policy"})

    return Decision(
        allow=False,
        reasons=("no allow rule matched",),
        raw={"engine": "cf-policy"},
    )


class PolicyEngine:
    """Bundle-store-backed evaluator with deny-by-default semantics.

    A compiled-program cache keeps re-evaluations cheap; store mutations
    invalidate the cache lazily via bundle id.
    """

    def __init__(self, store: BundleStore) -> None:
        self._store = store
        self._compiled: dict[str, Program] = {}

    @property
    def store(self) -> BundleStore:
        """Expose the underlying bundle store (for CRUD in the API layer).

        This is a read-only property — callers must not swap the store
        at runtime, since the compiled-program cache is keyed to it.
        """

        return self._store

    async def evaluate(
        self,
        *,
        tenant_id: str | None,
        bundle: str,
        package: str,
        payload: dict[str, Any],
    ) -> Decision:
        """Resolve the bundle (tenant then global), compile if needed,
        and return a `Decision`. Missing bundle => deny.
        """

        candidates: list[str] = []
        if tenant_id:
            candidates.append(resolve_bundle_id(tenant_id, bundle))
        candidates.append(resolve_bundle_id(None, bundle))

        for bundle_id in candidates:
            found = await self._store.get(bundle_id)
            if found is None:
                continue
            if found.package != package:
                # Bundle exists but answers a different package — skip
                # to the next candidate (global fallback).
                continue
            program = self._compiled.get(bundle_id)
            if program is None:
                program = parse(found.source)
                self._compiled[bundle_id] = program
            return _evaluate_program(program, payload)

        return Decision(
            allow=False,
            reasons=(f"no bundle found for package '{package}'",),
            raw={"engine": "cf-policy", "candidates": candidates},
        )

    def invalidate(self, bundle_id: str) -> None:
        """Drop the cached compiled program for `bundle_id` (call this
        from the router after upserting or deleting a bundle)."""

        self._compiled.pop(bundle_id, None)

    def invalidate_all(self) -> None:
        self._compiled.clear()

    async def compile_bundle(self, bundle: PolicyBundle) -> None:
        """Eagerly parse & cache — used by the router to surface syntax
        errors on write instead of first-evaluation."""

        program = parse(bundle.source)
        if program.package != bundle.package:
            from cf_policy.errors import PolicyCompileError

            raise PolicyCompileError(
                f"declared package '{bundle.package}' does not match source "
                f"`package {program.package}`"
            )
        self._compiled[bundle.id] = program