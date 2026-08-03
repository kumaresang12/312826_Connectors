"""Tests for the `.fga` DSL parser."""

from __future__ import annotations

import pytest
from cf_authz.errors import AuthorizationModelError
from cf_authz.model import parse_fga_model

# Reference model — the one the roadmap describes and Phase 9 ships.
REFERENCE_MODEL = """\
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


def test_parse_reference_model_produces_all_types_and_relations() -> None:
    model = parse_fga_model(REFERENCE_MODEL)

    assert model.schema_version == "1.1"
    assert [t.name for t in model.types] == ["caller", "tenant", "connector", "tool"]

    tenant = model.type("tenant")
    assert tenant is not None
    member = tenant.relation("member")
    assert member is not None
    assert member.form == "this"
    assert member.direct_types == ("caller",)


def test_parse_computed_userset_form() -> None:
    model = parse_fga_model(REFERENCE_MODEL)
    connector = model.type("connector")
    assert connector is not None
    can_read = connector.relation("can_read")
    assert can_read is not None
    assert can_read.form == "tuple_to_userset"
    assert can_read.computed == "member"
    assert can_read.tupleset == "tenant"


def test_parse_union_form_carries_both_branches() -> None:
    model = parse_fga_model(REFERENCE_MODEL)
    tool = model.type("tool")
    assert tool is not None
    can_invoke = tool.relation("can_invoke")
    assert can_invoke is not None
    assert can_invoke.form == "union"
    assert can_invoke.direct_types == ("caller", "tenant#member")
    assert can_invoke.computed == "can_read"


def test_parse_rejects_unknown_construct() -> None:
    with pytest.raises(AuthorizationModelError, match="unsupported"):
        parse_fga_model(
            """
            model
              schema 1.1
            type document
              relations
                define viewer: editor and admin
            """
        )


def test_parse_rejects_missing_schema() -> None:
    with pytest.raises(AuthorizationModelError, match="schema"):
        parse_fga_model("model\n\ntype caller\n")


def test_parse_rejects_missing_model_header() -> None:
    with pytest.raises(AuthorizationModelError, match="model"):
        parse_fga_model("schema 1.1\n\ntype caller\n")


def test_parse_rejects_duplicate_type() -> None:
    with pytest.raises(AuthorizationModelError, match="duplicate type"):
        parse_fga_model(
            "model\n  schema 1.1\n\ntype caller\n\ntype caller\n"
        )


def test_parse_rejects_duplicate_relation() -> None:
    with pytest.raises(AuthorizationModelError, match="duplicate relation"):
        parse_fga_model(
            """
            model
              schema 1.1
            type tenant
              relations
                define member: [caller]
                define member: [caller]
            """
        )


def test_parse_rejects_empty_direct_types() -> None:
    with pytest.raises(AuthorizationModelError, match="empty direct-types"):
        parse_fga_model(
            "model\n  schema 1.1\n\ntype tenant\n  relations\n    define member: []\n"
        )


def test_parse_ignores_comments_and_blank_lines() -> None:
    model = parse_fga_model(
        """
        # top-level comment
        model
          schema 1.1

        # a type follows
        type caller  # trailing comment

        type tenant
          relations
            define member: [caller]  # direct
        """
    )
    assert [t.name for t in model.types] == ["caller", "tenant"]
