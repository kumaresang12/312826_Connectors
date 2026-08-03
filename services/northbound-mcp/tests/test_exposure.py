"""Tests for manifest-driven MCP exposure.

Two properties matter more than the rest and most of this file exists to
pin them:

1. **Nothing is exposed that was not named.** The allowlist is the whole
   security model; a bug that widens it hands an LLM a connector the
   operator never approved.
2. **Naming something unsafe does not make it safe.** Modes and
   classifications are rejected even when an operator asks for them, so a
   copy-paste into the exposure policy cannot publish a destructive tool.
"""

from __future__ import annotations

import json

import httpx
import pytest
from northbound_mcp.composition import (
    _version_sort_key,
    build_catalog_async,
    fetch_manifest,
    schema_overrides,
)
from northbound_mcp.exposure import (
    PERMISSIVE_SCHEMA,
    ExposureRule,
    ManifestCapability,
    ManifestVersion,
    build_entries,
    connection_map,
    parse_exposure,
    rejection_reason,
)
from northbound_mcp.settings import Settings
from pydantic import ValidationError


def _cap(
    name: str,
    *,
    mode: str = "batch",
    classification: str | None = None,
    display_name: str | None = None,
    description: str | None = None,
) -> ManifestCapability:
    return ManifestCapability(
        name=name,
        display_name=display_name or f"Display {name}",
        description=description or f"Describes {name}",
        mode=mode,
        classification=classification,
    )


def _exposure_json(*capabilities: str, connector: str = "servicenow") -> str:
    return json.dumps(
        [
            {
                "connector": connector,
                "tenant": "acme-eu",
                "connections": "acme-servicenow-dev",
                "capabilities": list(capabilities) or ["list_incidents"],
            }
        ]
    )


def _rule(*capabilities: str, connector: str = "servicenow") -> ExposureRule:
    return ExposureRule(
        connector=connector,
        tenant="acme-eu",
        connections="acme-servicenow-dev",
        capabilities=tuple(capabilities),
    )


class TestParseExposure:
    def test_blank_yields_no_rules(self) -> None:
        assert parse_exposure("") == ()
        assert parse_exposure("   ") == ()

    def test_parses_a_rule(self) -> None:
        raw = json.dumps(
            [
                {
                    "connector": "servicenow",
                    "tenant": "acme-eu",
                    "connections": "acme-servicenow-dev",
                    "capabilities": ["list_incidents"],
                }
            ]
        )
        (rule,) = parse_exposure(raw)
        assert rule.connector == "servicenow"
        assert rule.capabilities == ("list_incidents",)

    def test_rejects_a_non_array(self) -> None:
        with pytest.raises(ValueError, match="JSON array"):
            parse_exposure('{"connector": "servicenow"}')

    def test_rejects_malformed_json(self) -> None:
        # A typo must stop the process rather than quietly publish a
        # smaller catalog than the operator thinks is live.
        with pytest.raises(json.JSONDecodeError):
            parse_exposure("[{oops}]")

    def test_rejects_a_missing_capability_list(self) -> None:
        raw = json.dumps(
            [
                {
                    "connector": "servicenow",
                    "tenant": "acme-eu",
                    "connections": "acme-servicenow-dev",
                }
            ]
        )
        with pytest.raises(ValidationError):
            parse_exposure(raw)

    def test_rejects_an_empty_capability_list(self) -> None:
        # An empty list is almost certainly a mistake, and "expose the
        # connector with nothing in it" has no useful meaning.
        with pytest.raises(ValidationError):
            _rule()

    def test_rejects_a_bare_string_of_capabilities(self) -> None:
        # ``"list_incidents"`` would otherwise be read as a sequence of
        # characters and expose a tool per letter.
        with pytest.raises(ValidationError):
            ExposureRule(
                connector="servicenow",
                tenant="acme-eu",
                connections="c",
                capabilities="list_incidents",  # type: ignore[arg-type]
            )


class TestPolicy:
    @pytest.mark.parametrize("mode", ["webhook", "stream"])
    def test_rejects_modes_that_are_not_callable(self, mode: str) -> None:
        assert rejection_reason(_cap("x", mode=mode)) is not None

    @pytest.mark.parametrize("classification", ["write", "action", "event"])
    def test_rejects_gated_classifications(self, classification: str) -> None:
        assert rejection_reason(_cap("x", classification=classification)) is not None

    @pytest.mark.parametrize("mode", ["batch", "request_response"])
    def test_allows_callable_modes(self, mode: str) -> None:
        assert rejection_reason(_cap("x", mode=mode)) is None

    def test_allows_an_unclassified_capability(self) -> None:
        # Almost every capability is unclassified today. They are admitted
        # only because they were named explicitly — see the allowlist
        # tests below for the half of the rule that does the real work.
        assert rejection_reason(_cap("x", classification=None)) is None

    def test_allows_an_explicit_read(self) -> None:
        assert rejection_reason(_cap("x", classification="read")) is None


class TestBuildEntries:
    def test_takes_title_and_description_from_the_manifest(self) -> None:
        manifests = {
            "servicenow": ManifestVersion(
                version="0.3.0",
                capabilities=(
                    _cap(
                        "list_incidents",
                        display_name="List incidents",
                        description="Page the incident table.",
                    ),
                ),
            )
        }
        (entry,) = build_entries(rules=[_rule("list_incidents")], manifests=manifests)
        assert entry.tool_name() == "servicenow__list_incidents"
        assert entry.title == "List incidents"
        assert entry.description == "Page the incident table."
        assert entry.connector_version == "0.3.0"

    def test_exposes_only_what_the_rule_names(self) -> None:
        manifests = {
            "servicenow": ManifestVersion(
                version="0.3.0",
                capabilities=(_cap("list_incidents"), _cap("get_record")),
            )
        }
        entries = build_entries(rules=[_rule("list_incidents")], manifests=manifests)
        assert [e.capability for e in entries] == ["list_incidents"]

    def test_skips_an_unsafe_capability_even_when_named(self) -> None:
        manifests = {
            "servicenow": ManifestVersion(
                version="0.3.0",
                capabilities=(_cap("ingest_events", mode="webhook", classification="event"),),
            )
        }
        warnings: list[str] = []
        entries = build_entries(
            rules=[_rule("ingest_events")],
            manifests=manifests,
            on_warning=warnings.append,
        )
        assert entries == ()
        assert any("ingest_events" in w for w in warnings)

    def test_skips_a_capability_the_version_dropped(self) -> None:
        manifests = {
            "servicenow": ManifestVersion(version="0.3.0", capabilities=(_cap("list_incidents"),))
        }
        warnings: list[str] = []
        entries = build_entries(
            rules=[_rule("removed_capability")],
            manifests=manifests,
            on_warning=warnings.append,
        )
        assert entries == ()
        assert any("not present" in w for w in warnings)

    def test_skips_an_unpublished_connector(self) -> None:
        warnings: list[str] = []
        entries = build_entries(
            rules=[_rule("list_incidents")], manifests={}, on_warning=warnings.append
        )
        assert entries == ()
        assert any("no published version" in w for w in warnings)

    def test_one_bad_rule_does_not_sink_the_others(self) -> None:
        manifests = {
            "servicenow": ManifestVersion(version="0.3.0", capabilities=(_cap("list_incidents"),))
        }
        entries = build_entries(rules=[_rule("nope"), _rule("list_incidents")], manifests=manifests)
        assert [e.capability for e in entries] == ["list_incidents"]

    def test_falls_back_to_a_permissive_schema(self) -> None:
        manifests = {
            "servicenow": ManifestVersion(version="0.3.0", capabilities=(_cap("list_incidents"),))
        }
        (entry,) = build_entries(rules=[_rule("list_incidents")], manifests=manifests)
        assert entry.input_schema == PERMISSIVE_SCHEMA

    def test_applies_a_schema_override(self) -> None:
        manifests = {"github": ManifestVersion(version="0.2.0", capabilities=(_cap("get_issue"),))}
        override = {"type": "object", "required": ["number"]}
        (entry,) = build_entries(
            rules=[_rule("get_issue", connector="github")],
            manifests=manifests,
            schema_overrides={("github", "get_issue"): override},
        )
        assert entry.input_schema == override


class TestConnectionMap:
    def test_maps_tenant_and_connector_to_connections(self) -> None:
        rule = ExposureRule(
            connector="github",
            tenant="acme-eu",
            connections="acme-github-eu,acme-github-bmadx",
            capabilities=("get_repo",),
        )
        assert connection_map([rule]) == {("acme-eu", "github"): "acme-github-eu,acme-github-bmadx"}


class TestVersionSelection:
    def test_orders_numerically_not_lexically(self) -> None:
        assert _version_sort_key("0.10.0") > _version_sort_key("0.9.0")

    def test_ignores_a_prerelease_suffix(self) -> None:
        assert _version_sort_key("1.2.3-rc1") == _version_sort_key("1.2.3")

    def test_sorts_an_unparseable_version_lowest(self) -> None:
        assert _version_sort_key("not-a-version") < _version_sort_key("0.0.1")


def _manifest_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://control-plane"
    )


class TestFetchManifest:
    @pytest.mark.anyio
    async def test_picks_the_newest_version(self) -> None:
        # The registry returns oldest-first, so taking items[0] would pin
        # every tool to a connector's first ever release.
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json=[
                    {"version": "0.1.0", "capabilities": []},
                    {
                        "version": "0.3.0",
                        "capabilities": [
                            {
                                "name": "list_incidents",
                                "display_name": "List",
                                "description": "d",
                                "mode": "batch",
                                "classification": None,
                            }
                        ],
                    },
                    {"version": "0.2.0", "capabilities": []},
                ],
            )

        async with _manifest_client(handler) as client:
            manifest = await fetch_manifest(client, "servicenow")
        assert manifest is not None
        assert manifest.version == "0.3.0"
        assert [c.name for c in manifest.capabilities] == ["list_incidents"]

    @pytest.mark.anyio
    async def test_returns_none_on_an_error_status(self) -> None:
        async with _manifest_client(lambda _r: httpx.Response(404, json={})) as client:
            assert await fetch_manifest(client, "nope") is None

    @pytest.mark.anyio
    async def test_returns_none_when_nothing_is_published(self) -> None:
        async with _manifest_client(lambda _r: httpx.Response(200, json=[])) as client:
            assert await fetch_manifest(client, "servicenow") is None


class TestBuildCatalogAsync:
    @pytest.mark.anyio
    async def test_falls_back_to_seeds_without_an_exposure_policy(self) -> None:
        catalog = await build_catalog_async(Settings(seed_github=True))
        assert {e.capability for e in catalog.entries} >= {"list_issues", "get_repo"}

    @pytest.mark.anyio
    async def test_falls_back_when_there_is_no_control_plane_to_read(self) -> None:
        # An exposure policy with nowhere to read manifests from should
        # degrade to the seeded tools, not to an empty server.
        settings = Settings(
            seed_github=True,
            exposure=json.dumps(
                [
                    {
                        "connector": "servicenow",
                        "tenant": "acme-eu",
                        "connections": "acme-servicenow-dev",
                        "capabilities": ["list_incidents"],
                    }
                ]
            ),
        )
        catalog = await build_catalog_async(settings)
        assert {e.connector for e in catalog.entries} == {"github"}

    @pytest.mark.anyio
    async def test_falls_back_to_seeds_when_no_manifest_resolves(self) -> None:
        # A cold boot races the control plane coming up. Ending with an
        # empty catalog would be strictly worse than the seeded one, so
        # exhausting the retries must not cost every tool.
        settings = Settings(
            seed_github=True,
            control_plane_url="http://127.0.0.1:9",
            catalog_fetch_attempts=2,
            catalog_fetch_backoff_seconds=0.0,
            exposure=_exposure_json(),
        )
        catalog = await build_catalog_async(settings)
        assert {e.connector for e in catalog.entries} == {"github"}

    @pytest.mark.anyio
    async def test_builds_from_manifests_when_they_resolve(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def fake_fetch(_client, connector: str, *, token: str = ""):
            assert connector == "servicenow"
            return ManifestVersion(
                version="0.3.0",
                capabilities=(
                    _cap("list_incidents", display_name="List incidents"),
                    # Named by nobody, so it must not appear.
                    _cap("sync_kb"),
                    # Named by nobody *and* unsafe.
                    _cap("ingest_events", mode="webhook", classification="event"),
                ),
            )

        monkeypatch.setattr("northbound_mcp.composition.fetch_manifest", fake_fetch)
        settings = Settings(
            seed_github=True,
            control_plane_url="http://control-plane:8080",
            exposure=_exposure_json(),
        )
        catalog = await build_catalog_async(settings)
        # The seeded github tools are gone: an exposure policy is the whole
        # policy, not an addition to whatever was seeded before it.
        assert [e.tool_name() for e in catalog.entries] == ["servicenow__list_incidents"]
        assert catalog.entries[0].title == "List incidents"
        assert catalog.entries[0].connector_version == "0.3.0"


class TestSchemaOverrides:
    def test_reuses_the_hand_written_github_and_s3_schemas(self) -> None:
        overrides = schema_overrides(Settings())
        assert ("github", "get_issue") in overrides
        assert ("aws-s3", "get_object") in overrides
        # The point of the override table: a manifest cannot express this,
        # so without it the tool would advertise a bare object.
        assert overrides[("github", "get_issue")]["required"] == ["number"]
