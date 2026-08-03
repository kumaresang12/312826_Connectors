"""Runtime settings for the control-plane API."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-driven settings.

    All variables are prefixed with `CF_CONTROL_` so they don't collide
    with the runtime worker's environment.
    """

    model_config = SettingsConfigDict(
        env_prefix="CF_CONTROL_",
        env_file=".env",
        extra="ignore",
    )

    # If set, the control plane forwards policy queries to this OPA
    # HTTP endpoint (e.g. http://opa:8181). Otherwise the in-process
    # `AllowAllOPAClient` is used — suitable for tests and local dev.
    opa_url: str | None = None

    # Reported by /healthz and used as an OTel service.name.
    service_name: str = "control-plane-api"

    # ------------------------------------------------------------------
    # Phase 1 auth (docs/architecture/auth_pcid_like_flow.md §10) — verify inbound
    # tokens instead of blindly trusting ``X-CF-Principal``.
    # ------------------------------------------------------------------
    #
    # - ``dev`` (default): permissive. Uses ``cf_auth.AllowAllVerifier``;
    #   the tenant comes from ``X-Tenant-Id``/``X-CF-Tenant`` (falling
    #   back to ``dev``) and the actor from ``X-CF-Principal`` (falling
    #   back to ``anonymous``). No token is required, so existing tests
    #   and the local console keep working unchanged.
    # - ``keycloak``: production. Every ``/v1/*`` request must carry a
    #   valid ``Authorization: Bearer <jwt>``; the tenant is taken from
    #   the token's ``cf_tenant`` claim and a ``X-Tenant-Id`` header, if
    #   present, must match it.
    auth_mode: Literal["dev", "keycloak"] = "dev"

    # Keycloak realm — only consulted when ``auth_mode == "keycloak"``.
    # ``keycloak_issuer`` is the exact ``iss`` claim expected on tokens
    # (usually ``{server_url}/realms/{realm}``); ``keycloak_audience`` is
    # the client id this control plane is registered as. ``jwks_uri`` is
    # derived from the issuer when left blank.
    keycloak_issuer: str = ""
    keycloak_audience: str = ""
    keycloak_tenant_claim: str = "cf_tenant"
    keycloak_jwks_uri: str = ""
    keycloak_leeway_seconds: int = 60

    # ------------------------------------------------------------------
    # Phase 4 — /v1/auth/token broker. The console runs an OIDC
    # authorization-code + PKCE flow but never talks to Keycloak's token
    # endpoint directly: it POSTs the code here and the control plane does
    # the exchange server-side, keeping the confidential client secret off
    # the browser. Only consulted when ``auth_mode == "keycloak"``.
    # ------------------------------------------------------------------
    #: Keycloak's token endpoint. Derived from ``keycloak_issuer`` as
    #: ``{issuer}/protocol/openid-connect/token`` when left blank.
    keycloak_token_endpoint: str = ""
    #: The *console* client id registered in the realm. May differ from
    #: ``keycloak_audience`` (which is this API's own client id).
    keycloak_client_id: str = ""
    #: Confidential client secret for the console client. Empty ⇒ the
    #: client is public (PKCE-only) and no secret is sent.
    keycloak_client_secret: str = ""

    # SQLAlchemy database URL. If unset, the app runs with the
    # in-memory repository. Any recognised sync driver (e.g.
    # `postgresql://`, `sqlite://`) is auto-mapped to its async
    # equivalent by `db.session.normalize_url`.
    #
    # An empty string (a common accident in docker-compose files that
    # declare the var but leave the value blank) is treated as
    # "unset" — otherwise the empty URL would flow into SQLAlchemy and
    # raise ``ValueError: database url missing scheme: ''`` at boot.
    database_url: str | None = None

    @field_validator("database_url", "opa_url", mode="before")
    @classmethod
    def _empty_string_is_none(cls, value: object) -> object:
        if isinstance(value, str) and value.strip() == "":
            return None
        return value

    # Where uploaded wheel/signature artifacts are persisted. The
    # default local store writes under `.artifacts/` in the working
    # directory — production overrides this via the settings env.
    artifact_dir: str = ".artifacts"

    # Signature verification mode for `POST /v1/packages`:
    #
    # - ``permissive`` (default): accept any wheel; record whether a
    #   bundle was attached. Suitable for local dev and tests.
    # - ``strict``: refuse uploads that arrive without a bundle.
    # - ``verify``: cryptographically verify the bundle (requires the
    #   ``[signing]`` extra). Falls back to ``strict`` if the extra is
    #   not installed.
    signature_mode: str = "permissive"

    # Browser origins allowed to hit this API directly. The web-console
    # SPA served from ``http://localhost:8091`` (docker) and a local
    # ``vite dev`` on ``http://localhost:5173`` both need to be listed
    # here or the browser will refuse the response (CORS).
    #
    # Stored as a raw string so pydantic-settings doesn't try to JSON-
    # decode the env value (it treats ``list[str]`` as "complex" and
    # calls ``json.loads`` *before* any validator runs, which blows up
    # on a plain CSV). ``cors_allow_origins_list`` below is the parsed
    # view the app code should use. Empty means "no CORS middleware
    # installed" — same-origin deployments (SPA served from the same
    # host:port as the API) don't need it.
    cors_allow_origins: str = ""

    @property
    def cors_allow_origins_list(self) -> list[str]:
        """Parsed CORS origin allow-list.

        Accepts a bare CSV (``http://a,http://b``) or a JSON array
        (``["http://a","http://b"]``). Empty string -> ``[]``.
        """

        value = self.cors_allow_origins.strip()
        if not value:
            return []
        if value.startswith("["):
            import json

            try:
                decoded = json.loads(value)
            except json.JSONDecodeError:
                return []
            if isinstance(decoded, list):
                return [str(item).strip() for item in decoded if str(item).strip()]
            return []
        return [item.strip() for item in value.split(",") if item.strip()]

    # ------------------------------------------------------------------
    # Console gateway (Phase A) — upstream URLs for the reverse-proxy router.
    # ------------------------------------------------------------------
    #
    # The console SPA hits a single origin (this service). Every
    # ``/v1/dlq/*``, ``/v1/approvals/*``, ``/v1/schemas/*``, etc. path is
    # forwarded to the appropriate satellite service by ``routers.proxy``.
    # Any target left as ``None`` disables its route(s) at boot; the
    # gateway still starts, and the SPA gets a clean 503 with a
    # ``ProblemDetail`` body from that path so operators know which
    # satellite is missing rather than a mysterious 404.
    #
    # Trailing slashes are normalised by the proxy so ``http://host:port``
    # and ``http://host:port/`` are equivalent.

    #: DLQ browser + replay backend (``dlq-replay`` service).
    dlq_replay_url: str | None = None

    #: Human approval + JIT gate backend (``approvals`` service).
    approvals_url: str | None = None

    #: Schema registry proxy backend (``schema-registry-proxy`` service).
    #: The gateway rewrites ``/v1/schemas/*`` -> ``/v1/subjects/*`` here.
    schema_proxy_url: str | None = None

    #: Outbound webhook subscriptions backend (``northbound-webhooks``).
    #: The gateway rewrites ``/v1/subscriptions/*`` -> ``/v1/webhooks/subscriptions/*``.
    webhooks_url: str | None = None

    #: DLP scan surface (``dlp`` service). Console “scan preview” hits
    #: ``POST /v1/dlp/scan`` which the proxy rewrites to ``POST /v1/scan``.
    dlp_url: str | None = None

    #: Synchronous action-dispatch surface (``northbound-rest``). Used
    #: by the ``/v1/connectors/{id}:execute`` console alias.
    northbound_rest_url: str | None = None

    #: On-demand ingestion trigger surface (``ingestion`` worker's
    #: in-process HTTP API, ``CF_INGEST_HTTP_PORT`` default 8092). Used by
    #: the ``/v1/ingestion/*`` router so the console can start a corpus
    #: backfill/delta (the Temporal ingestion lane). ``None`` ⇒ the router
    #: returns a clean 503.
    ingestion_url: str | None = None

    #: Governed memory receiver for pipeline **memory sinks**
    #: (``ingestion-webhook-sink``, ``CF_INGEST_SINK_PORT`` default 8093).
    #: A pipeline's ``cognee`` / ``inmemory`` / ``webhook-memory`` sink is
    #: delivered here as a signed ``EventEnvelope`` so the write runs the
    #: same governed pipeline as the ingestion lane (Pipeline plane P2).
    #: Distinct from ``ingestion_url``, which is the *pull*-side trigger
    #: API on the ingestion worker. ``None`` ⇒ sink fan-out stays disabled.
    memory_sink_url: str | None = None

    #: Shared secret for signing those deliveries. Must equal the
    #: receiver's ``CF_INGEST_SINK_SECRET`` — it refuses unsigned requests,
    #: since an endpoint that ingests whatever is POSTed at it is an
    #: injection path straight into a tenant's memory.
    memory_sink_secret: str | None = None

    # --- Pipeline plane P3: automatic triggers ---------------------------

    #: Master switch for the schedule loop + event consumer
    #: (``docs/connectors/pipelines.md`` §3.1). On by default: a pipeline
    #: whose trigger says ``schedule`` should fire without extra
    #: configuration, and both runtimes are no-ops when nothing matches.
    #: Set false to run the API with manual ``:run`` only.
    pipeline_triggers_enabled: bool = True

    #: How often the schedule loop asks the store for due pipelines. Not the
    #: schedule resolution — that is per pipeline; this only bounds how late
    #: a run may start.
    pipeline_tick_seconds: float = 5.0

    #: Consumer group for the pipeline event trigger. Distinct from
    #: ``kafka_group_id`` (the run-results consumer) so the two read their
    #: topics independently and neither can starve the other.
    pipeline_events_group_id: str = "cf-control-pipeline-events"

    #: Bearer token scheduled runs present to northbound-rest. A scheduled
    #: run has no caller whose ``Authorization`` could be forwarded, so it
    #: needs a service credential of its own — mirrors the ingestion
    #: worker's ``CF_INGEST_CONTROL_TOKEN`` (a long-lived platform-admin
    #: PAT). Unset ⇒ calls go out unauthenticated, which the permissive
    #: local runtime plane accepts.
    pipeline_runtime_token: str | None = None

    # --- Pipeline plane P4: the connection.write sink --------------------

    #: Default ceiling on writes one pipeline run may perform. Deliberately
    #: small: this sink causes *irreversible* side effects on a trigger, so an
    #: event carrying thousands of records must not be able to fan out into
    #: thousands of vendor calls because a pipeline was wired optimistically.
    #: A sink may raise its own limit up to
    #: :data:`~control_plane_api.pipeline_write.MAX_WRITES_CEILING`.
    pipeline_max_writes: int = 25

    #: How long to wait for one write's run to reach a terminal state before
    #: reporting it unconfirmed. Bounds a fan-out's total duration, since
    #: writes are sequential — and an unconfirmed write is reported, never
    #: counted as success.
    pipeline_write_timeout_seconds: float = 60.0

    #: Require a human grant before *every* ``connection.write``, regardless of
    #: what the sink or the capability's manifest asks for. The blunt
    #: instrument for an operator who wants no automated writes at all;
    #: per-capability ``gate`` metadata is the precise one.
    pipeline_require_approval_for_writes: bool = False

    #: How often the approval reconciler asks whether parked writes may now
    #: proceed. Slower than the schedule tick because it is bounded by human
    #: response time, not by a cron resolution — a few seconds of extra latency
    #: on a decision that took minutes costs nothing, while a tight loop would
    #: poll the approvals service pointlessly.
    pipeline_approval_tick_seconds: float = 10.0

    #: Recover pipeline runs left at ``running`` by an interrupted fan-out (see
    #: :mod:`control_plane_api.pipeline_stalls`). Off only for an operator who
    #: wants stalled runs preserved exactly as they are for inspection; with it
    #: off, such runs never complete.
    pipeline_stall_reconcile_enabled: bool = True

    #: How often to sweep for stalled runs. Much slower than the schedule tick:
    #: the sweep exists for an exceptional case, and every tick is a query
    #: against the fastest-growing table in the schema.
    pipeline_stall_tick_seconds: float = 30.0

    #: How long a run may sit at ``running`` before the reconciler will even
    #: consider it. Must comfortably exceed the normal round trip of "dispatch,
    #: execute, publish result, consume result", because inside that window a
    #: ``running`` run is simply healthy.
    pipeline_stall_grace_seconds: float = 120.0

    #: How long to wait for a source run to reach *any* terminal state before
    #: concluding it was never dispatched and failing the pipeline run. Hours,
    #: not minutes: it has to exceed the slowest legitimate capability run,
    #: since wrongly failing a healthy run is worse than recovering a dead one
    #: late.
    pipeline_stall_dispatch_deadline_seconds: float = 6 * 3600.0

    #: How many times to re-drive one run's fan-out before giving up and marking
    #: it ``failed``. Bounded so a permanently broken sink surfaces to an
    #: operator instead of being retried forever.
    pipeline_stall_max_attempts: int = 5

    @field_validator(
        "ingestion_url",
        "northbound_rest_url",
        "memory_sink_url",
        "memory_sink_secret",
        "pipeline_runtime_token",
        mode="before",
    )
    @classmethod
    def _url_empty_is_none(cls, value: object) -> object:
        if isinstance(value, str) and value.strip() == "":
            return None
        return value

    # ------------------------------------------------------------------
    # Console gateway (Phase C) — external observability & security
    # backends surfaced through thin proxy routers.
    # ------------------------------------------------------------------
    #
    # These are *not* satellite services owned by the framework; they
    # are third-party systems the console consumes read-only through
    # narrow adapters. Left as ``None`` in dev / test so the routers
    # degrade to a clean 503 with a ``ProblemDetail`` body instead of
    # bombing out at import.

    #: Alertmanager v2 base URL, e.g. ``http://alertmanager:9093``.
    #: Consumed by ``routers/alerts.py`` → ``GET /v1/alerts[/active]``.
    alertmanager_url: str | None = None

    #: Tempo (or Jaeger) query API base URL, e.g. ``http://tempo:3200``.
    #: Consumed by ``routers/traces.py`` → ``GET /v1/traces?run=…``.
    #: The trace backend is expected to speak Tempo's HTTP API
    #: (``/api/search`` + ``/api/traces/{id}``); a Jaeger-compat proxy
    #: (e.g. Grafana Tempo) works out of the box.
    tempo_url: str | None = None

    #: Vault base URL, e.g. ``http://vault:8200``. Consumed by
    #: ``routers/secret_rotation.py`` for lease introspection
    #: (``sys/leases/lookup``) and by ``routers/secret_material.py`` for
    #: the write-through path. For lease lookups the gateway forwards the
    #: operator's Vault token verbatim via ``X-Vault-Token``.
    vault_url: str | None = None

    #: Vault token the control plane uses when the caller does NOT supply
    #: an ``X-Vault-Token``. This is what lets the create-connection
    #: wizard store credentials on the user's behalf — the user never has
    #: to know Vault exists. Leave unset to require a caller-supplied
    #: token (the stricter posture: the framework then never holds
    #: write credentials for the tenant secret tree).
    #:
    #: In production this should be an AppRole-issued token whose policy
    #: only permits writes under ``<mount>/data/tenants/*/connectors/*``.
    vault_token: str | None = None

    #: KV v2 mount that connection credentials are written to. Must match
    #: the mount the runtime/ingestion workers read from (their
    #: ``vault://<mount>/data/...`` refs).
    vault_kv_mount: str = "secret"

    # ------------------------------------------------------------------
    # Run-results consumer (#1b) — bridge cf.results.* back into the runs
    # table so console-triggered runs flip pending -> succeeded/failed.
    # ------------------------------------------------------------------
    #: Kafka bootstrap servers. Empty ⇒ the results consumer is disabled
    #: (the default; offline tests and the in-memory dev loop don't run a
    #: broker). Set to e.g. ``kafka:9092`` to enable.
    kafka_bootstrap_servers: str = ""

    #: Consumer group id for the results consumer. A distinct group from
    #: the runtime worker's so both planes see every result.
    kafka_group_id: str = "cf-control-runs"

    #: Comma-/space-separated connector names whose ``cf.results.{name}``
    #: topics to consume. Empty ⇒ consumer disabled even if a broker is
    #: set (nothing to subscribe to).
    kafka_connectors: str = ""

    @property
    def kafka_connectors_list(self) -> list[str]:
        """Parsed connector names for the results consumer."""

        raw = self.kafka_connectors.replace(",", " ").split()
        return [name.strip() for name in raw if name.strip()]

    # ------------------------------------------------------------------
    # MCP registry auto-seed — keeps the platform's own MCP gateway
    # visible in the console after a restart.
    # ------------------------------------------------------------------
    #
    # The console MCP registry (routers/mcp_admin.py) is in-process, so
    # it is wiped whenever this service restarts. When a name is set here
    # the app registers one server record at startup (idempotent), so the
    # platform's ``northbound-mcp`` gateway — and its live ``tools/list``
    # discovery — survive restarts without a manual re-registration.
    #
    #: Short slug the seed server is addressed by. Empty ⇒ no auto-seed.
    mcp_seed_server_name: str = ""
    #: Base URL the control plane uses for live ``tools/list`` discovery,
    #: e.g. ``http://northbound-mcp:8084`` (in-cluster service name).
    mcp_seed_server_url: str | None = None
    #: Human-facing label; defaults to the name when blank.
    mcp_seed_server_display_name: str = ""
    #: Description shown on the MCP servers page.
    mcp_seed_server_description: str = ""
    #: Comma-/space-separated tool-name snapshot used as a fallback when
    #: live discovery is unavailable. Optional — live discovery wins.
    mcp_seed_server_tools: str = ""

    @field_validator("mcp_seed_server_url", mode="before")
    @classmethod
    def _seed_url_empty_is_none(cls, value: object) -> object:
        if isinstance(value, str) and value.strip() == "":
            return None
        return value

    @property
    def mcp_seed_server_tools_list(self) -> list[str]:
        """Parsed snapshot tool names for the seeded MCP server."""

        raw = self.mcp_seed_server_tools.replace(",", " ").split()
        return [name.strip() for name in raw if name.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings accessor (safe to call from anywhere)."""

    return Settings()