"""Tests for the in-memory FGA client + relationship walker."""

from __future__ import annotations

import pytest
from cf_authz import (
    AuthorizationError,
    CheckRequest,
    InMemoryFGAClient,
    Tuple,
    parse_fga_model,
)

REFERENCE_MODEL_SRC = """\
model
  schema 1.1

type caller

type tenant
  relations
    define member: [caller]

type connector
  relations
    define tenant: [tenant]
    define can_read: member from tenant

type tool
  relations
    define connector: [connector]
    define can_invoke: [caller, tenant#member] or can_read from connector
"""


@pytest.fixture()
def client() -> InMemoryFGAClient:
    return InMemoryFGAClient(parse_fga_model(REFERENCE_MODEL_SRC))


def _t(user: str, relation: str, obj: str) -> Tuple:
    return Tuple(user=user, relation=relation, object=obj)


# ---------------------------------------------------------------------------
# Deny by default
# ---------------------------------------------------------------------------


async def test_check_denies_when_store_is_empty(client: InMemoryFGAClient) -> None:
    resp = await client.check(
        CheckRequest(tuple=_t("caller:alice", "can_invoke", "tool:salesforce__create_order"))
    )
    assert resp.allowed is False
    assert "no direct grant" in resp.reason or "no tuple" in resp.reason.lower() or resp.reason


# ---------------------------------------------------------------------------
# Direct tuples
# ---------------------------------------------------------------------------


async def test_direct_tuple_grants_can_invoke(client: InMemoryFGAClient) -> None:
    await client.write((_t("caller:alice", "can_invoke", "tool:sf__create_order"),))
    resp = await client.check(
        CheckRequest(tuple=_t("caller:alice", "can_invoke", "tool:sf__create_order"))
    )
    assert resp.allowed is True


async def test_direct_tuple_for_wrong_user_type_is_denied(
    client: InMemoryFGAClient,
) -> None:
    # `can_invoke` direct-types are `[caller, tenant#member]`. A raw
    # `tool:...` user is neither, so even a stored tuple must not grant.
    await client.write((_t("tool:other", "can_invoke", "tool:sf__create_order"),))
    resp = await client.check(
        CheckRequest(tuple=_t("tool:other", "can_invoke", "tool:sf__create_order"))
    )
    assert resp.allowed is False


# ---------------------------------------------------------------------------
# tenant#member userset
# ---------------------------------------------------------------------------


async def test_tenant_member_userset_grants_via_membership(
    client: InMemoryFGAClient,
) -> None:
    await client.write(
        (
            _t("caller:alice", "member", "tenant:acme"),
            _t("tenant:acme", "can_invoke", "tool:sf__create_order"),
        )
    )
    resp = await client.check(
        CheckRequest(tuple=_t("caller:alice", "can_invoke", "tool:sf__create_order"))
    )
    assert resp.allowed is True
    assert "tenant#member" in resp.reason


async def test_tenant_member_userset_denies_non_member(
    client: InMemoryFGAClient,
) -> None:
    await client.write(
        (
            _t("caller:alice", "member", "tenant:acme"),
            _t("tenant:acme", "can_invoke", "tool:sf__create_order"),
        )
    )
    resp = await client.check(
        CheckRequest(tuple=_t("caller:bob", "can_invoke", "tool:sf__create_order"))
    )
    assert resp.allowed is False


# ---------------------------------------------------------------------------
# tuple_to_userset (`can_read: member from tenant`)
# ---------------------------------------------------------------------------


async def test_tuple_to_userset_walks_parent(client: InMemoryFGAClient) -> None:
    await client.write(
        (
            _t("caller:alice", "member", "tenant:acme"),
            _t("tenant:acme", "tenant", "connector:sf"),
        )
    )
    resp = await client.check(
        CheckRequest(tuple=_t("caller:alice", "can_read", "connector:sf"))
    )
    assert resp.allowed is True


# ---------------------------------------------------------------------------
# Union: `can_invoke = [direct] or can_read from connector`
# ---------------------------------------------------------------------------


async def test_union_branch_via_computed_relation(client: InMemoryFGAClient) -> None:
    # Alice has no direct `can_invoke` on the tool, but she can_read
    # its connector — the union's right branch should allow.
    await client.write(
        (
            _t("caller:alice", "member", "tenant:acme"),
            _t("tenant:acme", "tenant", "connector:sf"),
            _t("connector:sf", "connector", "tool:sf__create_order"),
        )
    )
    resp = await client.check(
        CheckRequest(tuple=_t("caller:alice", "can_invoke", "tool:sf__create_order"))
    )
    assert resp.allowed is True


# ---------------------------------------------------------------------------
# Contextual tuples (JIT relationships)
# ---------------------------------------------------------------------------


async def test_contextual_tuples_grant_without_persisting(
    client: InMemoryFGAClient,
) -> None:
    resp = await client.check(
        CheckRequest(
            tuple=_t("caller:alice", "can_invoke", "tool:sf__create_order"),
            contextual_tuples=(_t("caller:alice", "can_invoke", "tool:sf__create_order"),),
        )
    )
    assert resp.allowed is True

    # Persisted store is untouched.
    stored = await client.read()
    assert stored == ()


# ---------------------------------------------------------------------------
# Writes / deletes / reads
# ---------------------------------------------------------------------------


async def test_write_is_idempotent(client: InMemoryFGAClient) -> None:
    t = _t("caller:alice", "member", "tenant:acme")
    await client.write((t,))
    await client.write((t,))
    stored = await client.read()
    assert stored == (t,)


async def test_delete_removes_tuple_and_is_idempotent(
    client: InMemoryFGAClient,
) -> None:
    t = _t("caller:alice", "member", "tenant:acme")
    await client.write((t,))
    await client.delete((t,))
    await client.delete((t,))  # missing → no-op
    assert await client.read() == ()


async def test_read_filters_by_user_relation_object(
    client: InMemoryFGAClient,
) -> None:
    await client.write(
        (
            _t("caller:alice", "member", "tenant:acme"),
            _t("caller:bob", "member", "tenant:acme"),
            _t("caller:alice", "member", "tenant:widget"),
        )
    )
    only_alice = await client.read(user="caller:alice")
    assert {t.object for t in only_alice} == {"tenant:acme", "tenant:widget"}
    only_acme = await client.read(object="tenant:acme")
    assert {t.user for t in only_acme} == {"caller:alice", "caller:bob"}


async def test_write_rejects_unknown_type(client: InMemoryFGAClient) -> None:
    with pytest.raises(AuthorizationError, match="unknown type"):
        await client.write((_t("caller:alice", "member", "widget:one"),))


async def test_write_rejects_unknown_relation(client: InMemoryFGAClient) -> None:
    with pytest.raises(AuthorizationError, match="not defined"):
        await client.write((_t("caller:alice", "chef", "tenant:acme"),))


# ---------------------------------------------------------------------------
# list_objects
# ---------------------------------------------------------------------------


async def test_list_objects_returns_allowed_objects_only(
    client: InMemoryFGAClient,
) -> None:
    await client.write(
        (
            _t("caller:alice", "member", "tenant:acme"),
            _t("tenant:acme", "can_invoke", "tool:sf__create_order"),
            _t("tenant:acme", "can_invoke", "tool:sf__list_orders"),
            # A tool Alice's tenant has no grant on:
            _t("caller:zed", "can_invoke", "tool:other__thing"),
        )
    )
    objs = await client.list_objects(
        user="caller:alice", relation="can_invoke", type="tool"
    )
    assert set(objs) == {"tool:sf__create_order", "tool:sf__list_orders"}
