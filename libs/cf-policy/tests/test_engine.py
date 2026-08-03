"""Parser + evaluator tests for the safe Rego subset."""

from __future__ import annotations

import pytest
from cf_policy import (
    Decision,
    InMemoryBundleStore,
    PolicyBundle,
    PolicyCompileError,
    PolicyEngine,
    resolve_bundle_id,
)
from cf_policy.parser import parse


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def test_parse_minimal_default_deny_allow_rule() -> None:
    src = """
    package cf.egress

    default allow = false

    allow {
        input.host == "api.example.com"
    }
    """
    program = parse(src)
    assert program.package == "cf.egress"
    assert len(program.allow_rules) == 1
    assert program.deny_rules == ()


def test_parse_deny_rule_extracts_message() -> None:
    src = """
    package cf.egress

    deny[msg] {
        msg := "host not allowed"
        input.host == "evil.example.com"
    }
    """
    program = parse(src)
    assert len(program.deny_rules) == 1
    assert program.deny_rules[0].message == "host not allowed"


def test_parse_in_set() -> None:
    src = """
    package cf.egress
    allow { input.env in {"prod", "staging"} }
    """
    program = parse(src)
    assert len(program.allow_rules) == 1


def test_parse_startswith() -> None:
    src = """
    package cf.egress
    allow { startswith(input.host, "api.") }
    """
    program = parse(src)
    assert len(program.allow_rules) == 1


def test_parse_rejects_unknown_construct() -> None:
    src = """
    package cf.egress
    allow { some_unknown_function(input.host) }
    """
    with pytest.raises(PolicyCompileError):
        parse(src)


def test_parse_rejects_bare_input() -> None:
    src = """
    package cf.egress
    allow { input == "x" }
    """
    with pytest.raises(PolicyCompileError):
        parse(src)


def test_parse_rejects_missing_deny_message() -> None:
    src = """
    package cf.egress
    deny[m] {
        input.host == "x"
    }
    """
    with pytest.raises(PolicyCompileError):
        parse(src)


# ---------------------------------------------------------------------------
# Evaluator — via PolicyEngine so we exercise the full path.
# ---------------------------------------------------------------------------


async def _put(store: InMemoryBundleStore, **kw: object) -> None:
    await store.put(PolicyBundle(**kw))  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_engine_deny_by_default_when_no_bundle() -> None:
    engine = PolicyEngine(InMemoryBundleStore())
    d = await engine.evaluate(
        tenant_id="acme", bundle="egress", package="cf.egress", payload={"host": "x"}
    )
    assert isinstance(d, Decision)
    assert d.allow is False
    assert d.reasons  # non-empty


@pytest.mark.asyncio
async def test_engine_allow_matching_rule() -> None:
    store = InMemoryBundleStore()
    await _put(
        store,
        id=resolve_bundle_id("acme", "egress"),
        tenant_id="acme",
        package="cf.egress",
        source="""
        package cf.egress
        default allow = false
        allow { input.host == "api.example.com" }
        """,
    )
    engine = PolicyEngine(store)
    d = await engine.evaluate(
        tenant_id="acme",
        bundle="egress",
        package="cf.egress",
        payload={"host": "api.example.com"},
    )
    assert d.allow is True


@pytest.mark.asyncio
async def test_engine_deny_wins_over_allow() -> None:
    store = InMemoryBundleStore()
    await _put(
        store,
        id=resolve_bundle_id(None, "egress"),
        tenant_id=None,
        package="cf.egress",
        source="""
        package cf.egress
        allow { input.host == "api.example.com" }
        deny[m] {
            m := "wrong tenant"
            input.tenant == "banned"
        }
        """,
    )
    engine = PolicyEngine(store)
    d = await engine.evaluate(
        tenant_id=None,
        bundle="egress",
        package="cf.egress",
        payload={"host": "api.example.com", "tenant": "banned"},
    )
    assert d.allow is False
    assert "wrong tenant" in d.reasons


@pytest.mark.asyncio
async def test_engine_tenant_bundle_shadows_global() -> None:
    store = InMemoryBundleStore()
    await _put(
        store,
        id=resolve_bundle_id(None, "egress"),
        tenant_id=None,
        package="cf.egress",
        source="""
        package cf.egress
        allow { input.host == "public.example.com" }
        """,
    )
    await _put(
        store,
        id=resolve_bundle_id("acme", "egress"),
        tenant_id="acme",
        package="cf.egress",
        source="""
        package cf.egress
        allow { input.host == "internal.acme.corp" }
        """,
    )
    engine = PolicyEngine(store)

    # ACME's private allowlist should NOT admit the public host.
    d = await engine.evaluate(
        tenant_id="acme",
        bundle="egress",
        package="cf.egress",
        payload={"host": "public.example.com"},
    )
    assert d.allow is False

    d2 = await engine.evaluate(
        tenant_id="acme",
        bundle="egress",
        package="cf.egress",
        payload={"host": "internal.acme.corp"},
    )
    assert d2.allow is True


@pytest.mark.asyncio
async def test_engine_falls_back_to_global_when_tenant_missing() -> None:
    store = InMemoryBundleStore()
    await _put(
        store,
        id=resolve_bundle_id(None, "egress"),
        tenant_id=None,
        package="cf.egress",
        source="""
        package cf.egress
        allow { input.host in {"api.example.com", "cdn.example.com"} }
        """,
    )
    engine = PolicyEngine(store)
    d = await engine.evaluate(
        tenant_id="acme",  # no acme-scoped bundle exists
        bundle="egress",
        package="cf.egress",
        payload={"host": "cdn.example.com"},
    )
    assert d.allow is True


@pytest.mark.asyncio
async def test_engine_package_mismatch_is_deny() -> None:
    store = InMemoryBundleStore()
    await _put(
        store,
        id=resolve_bundle_id(None, "egress"),
        tenant_id=None,
        package="cf.egress",
        source="package cf.egress\nallow { true }",
    )
    engine = PolicyEngine(store)
    d = await engine.evaluate(
        tenant_id=None,
        bundle="egress",
        package="cf.ingress",  # different package
        payload={},
    )
    assert d.allow is False


@pytest.mark.asyncio
async def test_engine_compile_bundle_surfaces_syntax_errors() -> None:
    engine = PolicyEngine(InMemoryBundleStore())
    bad = PolicyBundle(
        id="_global/bad",
        package="cf.egress",
        source="package cf.egress\nallow { input.host === \"x\" }",
    )
    with pytest.raises(PolicyCompileError):
        await engine.compile_bundle(bad)


@pytest.mark.asyncio
async def test_engine_compile_bundle_checks_package_matches_declared() -> None:
    engine = PolicyEngine(InMemoryBundleStore())
    mismatched = PolicyBundle(
        id="_global/x",
        package="cf.egress",
        source="package cf.ingress\nallow { true }",
    )
    with pytest.raises(PolicyCompileError):
        await engine.compile_bundle(mismatched)


@pytest.mark.asyncio
async def test_engine_startswith_and_negation() -> None:
    store = InMemoryBundleStore()
    await _put(
        store,
        id=resolve_bundle_id(None, "egress"),
        tenant_id=None,
        package="cf.egress",
        source="""
        package cf.egress
        allow {
            startswith(input.host, "api.")
            input.env != "banned"
        }
        """,
    )
    engine = PolicyEngine(store)

    d1 = await engine.evaluate(
        tenant_id=None,
        bundle="egress",
        package="cf.egress",
        payload={"host": "api.example.com", "env": "prod"},
    )
    assert d1.allow is True

    d2 = await engine.evaluate(
        tenant_id=None,
        bundle="egress",
        package="cf.egress",
        payload={"host": "api.example.com", "env": "banned"},
    )
    assert d2.allow is False


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_store_list_filters_by_tenant_with_global_fallback() -> None:
    store = InMemoryBundleStore()
    await _put(
        store,
        id="_global/egress",
        tenant_id=None,
        package="cf.egress",
        source="package cf.egress\nallow { true }",
    )
    await _put(
        store,
        id="acme/egress",
        tenant_id="acme",
        package="cf.egress",
        source="package cf.egress\nallow { true }",
    )
    await _put(
        store,
        id="beta/egress",
        tenant_id="beta",
        package="cf.egress",
        source="package cf.egress\nallow { true }",
    )

    listed = await store.list(tenant_id="acme")
    ids = {b.id for b in listed}
    assert ids == {"_global/egress", "acme/egress"}

    listed_no_global = await store.list(tenant_id="acme", include_global=False)
    assert {b.id for b in listed_no_global} == {"acme/egress"}


@pytest.mark.asyncio
async def test_store_delete_returns_bool() -> None:
    store = InMemoryBundleStore()
    await _put(
        store,
        id="_global/x",
        tenant_id=None,
        package="cf.egress",
        source="package cf.egress\nallow { true }",
    )
    assert await store.delete("_global/x") is True
    assert await store.delete("_global/x") is False
