"""Settings parsing tests."""

from __future__ import annotations

from retry_orchestrator.settings import Settings


def test_connector_names_split_and_dedup() -> None:
    s = Settings(connectors="github, aws-s3  github\tservicenow")
    assert s.connector_names == ("github", "aws-s3", "servicenow")


def test_empty_connectors_is_empty_tuple() -> None:
    assert Settings(connectors="").connector_names == ()


def test_empty_database_url_is_none() -> None:
    assert Settings(database_url="").database_url is None
    assert Settings(database_url="   ").database_url is None


def test_group_ids_are_distinct() -> None:
    s = Settings(group_prefix="cf-retry-orchestrator")
    assert s.runs_group_id == "cf-retry-orchestrator-runs"
    assert s.results_group_id == "cf-retry-orchestrator-results"
    assert s.runs_group_id != s.results_group_id


def test_composition_builds_in_memory_without_kafka() -> None:
    from retry_orchestrator.composition import build_composition

    comp = build_composition(Settings())
    assert comp.in_memory is True
    assert comp._runs_consumer is None
    assert comp._results_consumer is None
