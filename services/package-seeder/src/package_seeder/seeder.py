"""The seeder core.

Publishes one connector package version end-to-end against the
control-plane-api HTTP surface. Idempotent: a re-run against a stack
that already has the version finds it, checks its current lifecycle
state, and drives forward from there instead of failing.

The public entry point is :func:`run_seed`, which is fully
dependency-injected on the ``httpx.AsyncClient`` so tests can drive
it with an ASGI transport bound to a live control-plane-api app.
"""

from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx
from cf_connector_salesforce_orders import SalesforceOrdersConnector
from cf_core import ConnectorPackage, PackageLifecycle

logger = logging.getLogger("cf.seeder")


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------


class SeedOutcome(StrEnum):
    """Terminal state of a seed run.

    - ``PUBLISHED``: the version now exists and is in state PUBLISHED.
    - ``ALREADY_PUBLISHED``: the version was already published on entry.
    - ``FAILED``: no non-terminal error path returns this; kept so the
      CLI can surface unexpected exceptions with a stable label.
    """

    PUBLISHED = "published"
    ALREADY_PUBLISHED = "already_published"
    FAILED = "failed"


@dataclass(frozen=True)
class SeedResult:
    """What :func:`run_seed` returns to callers and to the CLI."""

    outcome: SeedOutcome
    package_name: str
    version: str
    attempts: int


class TransientHTTPError(RuntimeError):
    """Raised internally to signal a retryable failure."""


# ---------------------------------------------------------------------------
# Manifest source
# ---------------------------------------------------------------------------


async def build_seed_manifest() -> ConnectorPackage:
    """Return the manifest the seeder will publish.

    ``SalesforceOrdersConnector`` is imported at module load; its
    constructor does not open any client so this call has no I/O.
    """
    connector = SalesforceOrdersConnector()
    return await connector.spec()


async def build_postgres_cdc_manifest() -> ConnectorPackage:
    """Return the postgres-cdc package manifest (Part C / I1 demo).

    Imported lazily so package-seeder stays installable/​importable even
    in an environment without the postgres-cdc wheel; the caller only
    reaches this when the ``CF_SEED_POSTGRES_CDC`` gate is on. The
    connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_postgres_cdc import PostgresCDCConnector

    return await PostgresCDCConnector().spec()


async def build_github_manifest() -> ConnectorPackage:
    """Return the github package manifest (top-priority API-tool lane).

    Imported lazily so package-seeder stays installable even without the
    github wheel; the caller only reaches this when the ``CF_SEED_GITHUB``
    gate is on. The connector constructor opens no client, so ``spec()``
    has no I/O.
    """
    from cf_connector_github import GitHubConnector

    return await GitHubConnector().spec()


async def build_s3_manifest() -> ConnectorPackage:
    """Return the s3 package manifest (top-priority cloud-SDK batch lane).

    Imported lazily so package-seeder stays installable even without the
    s3 wheel; the caller only reaches this when the ``CF_SEED_S3`` gate is
    on. The connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_s3 import S3Connector

    return await S3Connector().spec()


async def build_servicenow_manifest() -> ConnectorPackage:
    """Return the servicenow package manifest (top-priority API-tool lane).

    Imported lazily so package-seeder stays installable even without the
    servicenow wheel; the caller only reaches this when the
    ``CF_SEED_SERVICENOW`` gate is on. The connector constructor opens no
    client, so ``spec()`` has no I/O.
    """
    from cf_connector_servicenow import ServiceNowConnector

    return await ServiceNowConnector().spec()


async def build_sharepoint_manifest() -> ConnectorPackage:
    """Return the sharepoint package manifest (top-priority document lane).

    Imported lazily so package-seeder stays installable even without the
    sharepoint wheel; the caller only reaches this when the
    ``CF_SEED_SHAREPOINT`` gate is on. The connector constructor opens no
    client, so ``spec()`` has no I/O.
    """
    from cf_connector_sharepoint import SharePointConnector

    return await SharePointConnector().spec()


async def build_confluence_manifest() -> ConnectorPackage:
    """Return the confluence package manifest (Foundation knowledge lane).

    Imported lazily so package-seeder stays installable even without the
    confluence wheel; the caller only reaches this when the
    ``CF_SEED_CONFLUENCE`` gate is on. The connector constructor opens no
    client, so ``spec()`` has no I/O.
    """
    from cf_connector_confluence import ConfluenceConnector

    return await ConfluenceConnector().spec()


async def build_entra_id_manifest() -> ConnectorPackage:
    """Return the entra-id package manifest (Foundation identity-context lane).

    Imported lazily so package-seeder stays installable even without the
    entra-id wheel; the caller only reaches this when the ``CF_SEED_ENTRA_ID``
    gate is on. The connector constructor opens no client, so ``spec()`` has no
    I/O.
    """
    from cf_connector_entra_id import EntraIdConnector

    return await EntraIdConnector().spec()


async def build_aws_compute_manifest() -> ConnectorPackage:
    """Return the aws-compute package manifest (Foundation cloud/infra lane).

    Imported lazily so package-seeder stays installable even without the
    aws-compute wheel; the caller only reaches this when the
    ``CF_SEED_AWS_COMPUTE`` gate is on. The connector constructor opens no
    client, so ``spec()`` has no I/O.
    """
    from cf_connector_aws_compute import AwsComputeConnector

    return await AwsComputeConnector().spec()


async def build_slack_manifest() -> ConnectorPackage:
    """Return the slack package manifest (Wave 1 collaboration lane).

    Imported lazily so package-seeder stays installable even without the slack
    wheel; the caller only reaches this when the ``CF_SEED_SLACK`` gate is on.
    The connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_slack import SlackConnector

    return await SlackConnector().spec()


async def build_microsoft_teams_manifest() -> ConnectorPackage:
    """Return the microsoft-teams package manifest (Wave 1 collaboration lane).

    Imported lazily so package-seeder stays installable even without the
    microsoft-teams wheel; the caller only reaches this when the
    ``CF_SEED_MICROSOFT_TEAMS`` gate is on. The connector constructor opens no
    client, so ``spec()`` has no I/O.
    """
    from cf_connector_microsoft_teams import MicrosoftTeamsConnector

    return await MicrosoftTeamsConnector().spec()


async def build_email_smtp_manifest() -> ConnectorPackage:
    """Return the email-smtp package manifest (Wave 1 notification lane).

    Imported lazily so package-seeder stays installable even without the
    email-smtp wheel; the caller only reaches this when the
    ``CF_SEED_EMAIL_SMTP`` gate is on. The connector constructor opens no
    client, so ``spec()`` has no I/O.
    """
    from cf_connector_email_smtp import EmailSmtpConnector

    return await EmailSmtpConnector().spec()


async def build_monitoring_apm_manifest() -> ConnectorPackage:
    """Return the monitoring-apm package manifest (Wave 1 observability lane).

    Imported lazily so package-seeder stays installable even without the
    monitoring-apm wheel; the caller only reaches this when the
    ``CF_SEED_MONITORING_APM`` gate is on. The connector constructor opens no
    client, so ``spec()`` has no I/O.
    """
    from cf_connector_monitoring_apm import MonitoringApmConnector

    return await MonitoringApmConnector().spec()


async def build_mulesoft_manifest() -> ConnectorPackage:
    """Return the mulesoft package manifest (Wave 1 iPaaS lane).

    Imported lazily so package-seeder stays installable even without the
    mulesoft wheel; the caller only reaches this when the ``CF_SEED_MULESOFT``
    gate is on. The connector constructor opens no client, so ``spec()`` has no
    I/O.
    """
    from cf_connector_mulesoft import MuleSoftConnector

    return await MuleSoftConnector().spec()


async def build_tidal_scheduler_manifest() -> ConnectorPackage:
    """Return the tidal-scheduler package manifest (Wave 1 batch-ops lane).

    Imported lazily so package-seeder stays installable even without the
    tidal-scheduler wheel; the caller only reaches this when the
    ``CF_SEED_TIDAL_SCHEDULER`` gate is on. The connector constructor opens no
    client, so ``spec()`` has no I/O.
    """
    from cf_connector_tidal_scheduler import TidalSchedulerConnector

    return await TidalSchedulerConnector().spec()


async def build_mft_manifest() -> ConnectorPackage:
    """Return the mft package manifest (Wave 1 file-handling lane).

    Imported lazily so package-seeder stays installable even without the mft
    wheel; the caller only reaches this when the ``CF_SEED_MFT`` gate is on. The
    connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_mft import MftConnector

    return await MftConnector().spec()


async def build_aws_cost_manifest() -> ConnectorPackage:
    """Return the aws-cost package manifest (Wave 2 FinOps lane).

    Imported lazily so package-seeder stays installable even without the
    aws-cost wheel; the caller only reaches this when the ``CF_SEED_AWS_COST``
    gate is on. The connector constructor opens no client, so ``spec()`` has no
    I/O.
    """
    from cf_connector_aws_cost import AwsCostConnector

    return await AwsCostConnector().spec()


async def build_jde_manifest() -> ConnectorPackage:
    """Return the jde package manifest (Wave 2 ERP lane).

    Imported lazily so package-seeder stays installable even without the jde
    wheel; the caller only reaches this when the ``CF_SEED_JDE`` gate is on. The
    connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_jde import JdeConnector

    return await JdeConnector().spec()


async def build_pki_acme_manifest() -> ConnectorPackage:
    """Return the pki-acme package manifest (Wave 2 PKI/identity lane).

    Imported lazily so package-seeder stays installable even without the
    pki-acme wheel; the caller only reaches this when the ``CF_SEED_PKI_ACME``
    gate is on. The connector constructor opens no client, so ``spec()`` has no
    I/O.
    """
    from cf_connector_pki_acme import PkiAcmeConnector

    return await PkiAcmeConnector().spec()


async def build_aws_workspaces_manifest() -> ConnectorPackage:
    """Return the aws-workspaces package manifest (Wave 2 VDI/EUC lane).

    Imported lazily so package-seeder stays installable even without the
    aws-workspaces wheel; the caller only reaches this when the
    ``CF_SEED_AWS_WORKSPACES`` gate is on. The connector constructor opens no
    client, so ``spec()`` has no I/O.
    """
    from cf_connector_aws_workspaces import AwsWorkspacesConnector

    return await AwsWorkspacesConnector().spec()


async def build_genesys_manifest() -> ConnectorPackage:
    """Return the genesys package manifest (Wave 2 CCaaS lane).

    Imported lazily so package-seeder stays installable even without the genesys
    wheel; the caller only reaches this when the ``CF_SEED_GENESYS`` gate is on.
    The connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_genesys import GenesysConnector

    return await GenesysConnector().spec()


async def build_intune_manifest() -> ConnectorPackage:
    """Return the intune package manifest (Wave 2 endpoint/EUC lane).

    Imported lazily so package-seeder stays installable even without the intune
    wheel; the caller only reaches this when the ``CF_SEED_INTUNE`` gate is on.
    The connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_intune import IntuneConnector

    return await IntuneConnector().spec()


async def build_sap_manifest() -> ConnectorPackage:
    """Return the sap package manifest (Wave 2 ERP lane).

    Imported lazily so package-seeder stays installable even without the sap
    wheel; the caller only reaches this when the ``CF_SEED_SAP`` gate is on.
    The connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_sap import SapConnector

    return await SapConnector().spec()


async def build_backup_manifest() -> ConnectorPackage:
    """Return the backup package manifest (Wave 2 data-protection lane).

    Imported lazily so package-seeder stays installable even without the backup
    wheel; the caller only reaches this when the ``CF_SEED_BACKUP`` gate is on.
    The connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_backup import BackupConnector

    return await BackupConnector().spec()


async def build_mdm_manifest() -> ConnectorPackage:
    """Return the mdm package manifest (Wave 2 endpoint/MDM lane).

    Imported lazily so package-seeder stays installable even without the mdm
    wheel; the caller only reaches this when the ``CF_SEED_MDM`` gate is on.
    The connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_mdm import MdmConnector

    return await MdmConnector().spec()


async def build_mssql_manifest() -> ConnectorPackage:
    """Return the mssql package manifest (Wave 2 database lane).

    Imported lazily so package-seeder stays installable even without the mssql
    wheel; the caller only reaches this when the ``CF_SEED_MSSQL`` gate is on.
    The connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_mssql import MssqlConnector

    return await MssqlConnector().spec()


async def build_oracle_manifest() -> ConnectorPackage:
    """Return the oracle package manifest (Wave 2 database lane).

    Imported lazily so package-seeder stays installable even without the oracle
    wheel; the caller only reaches this when the ``CF_SEED_ORACLE`` gate is on.
    The connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_oracle import OracleConnector

    return await OracleConnector().spec()


async def build_rpa_manifest() -> ConnectorPackage:
    """Return the rpa package manifest (Wave 2 automation legacy-bridge lane).

    Imported lazily so package-seeder stays installable even without the rpa
    wheel; the caller only reaches this when the ``CF_SEED_RPA`` gate is on.
    The connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_rpa import RpaConnector

    return await RpaConnector().spec()


async def build_software_dist_manifest() -> ConnectorPackage:
    """Return the software-dist package manifest (Wave 2 endpoint/EUC lane).

    Imported lazily so package-seeder stays installable even without the
    software-dist wheel; the caller only reaches this when the
    ``CF_SEED_SOFTWARE_DIST`` gate is on. The connector constructor opens no
    client, so ``spec()`` has no I/O.
    """
    from cf_connector_software_dist import SoftwareDistConnector

    return await SoftwareDistConnector().spec()


async def build_sap_pi_manifest() -> ConnectorPackage:
    """Return the sap-pi package manifest (Wave 2 ERP integration lane).

    Imported lazily so package-seeder stays installable even without the sap-pi
    wheel; the caller only reaches this when the ``CF_SEED_SAP_PI`` gate is on.
    The connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_sap_pi import SapPiConnector

    return await SapPiConnector().spec()


async def build_log_pipeline_manifest() -> ConnectorPackage:
    """Return the log-pipeline package manifest (Wave 2 observability lane).

    Imported lazily so package-seeder stays installable even without the
    log-pipeline wheel; the caller only reaches this when the
    ``CF_SEED_LOG_PIPELINE`` gate is on. The connector constructor opens no
    client, so ``spec()`` has no I/O.
    """
    from cf_connector_log_pipeline import LogPipelineConnector

    return await LogPipelineConnector().spec()


async def build_terraform_manifest() -> ConnectorPackage:
    """Return the terraform package manifest (Wave 3 cloud/infra lane).

    Imported lazily so package-seeder stays installable even without the
    terraform wheel; the caller only reaches this when the ``CF_SEED_TERRAFORM``
    gate is on. The connector constructor opens no client, so ``spec()`` has no
    I/O.
    """
    from cf_connector_terraform import TerraformConnector

    return await TerraformConnector().spec()


async def build_network_controller_manifest() -> ConnectorPackage:
    """Return the network-controller package manifest (Wave 3 network lane).

    Imported lazily so package-seeder stays installable even without the
    network-controller wheel; the caller only reaches this when the
    ``CF_SEED_NETWORK_CONTROLLER`` gate is on. The connector constructor opens no
    client, so ``spec()`` has no I/O.
    """
    from cf_connector_network_controller import NetworkControllerConnector

    return await NetworkControllerConnector().spec()


async def build_firewall_manifest() -> ConnectorPackage:
    """Return the firewall package manifest (Wave 3 network lane).

    Imported lazily so package-seeder stays installable even without the
    firewall wheel; the caller only reaches this when the ``CF_SEED_FIREWALL``
    gate is on. The connector constructor opens no client, so ``spec()`` has no
    I/O.
    """
    from cf_connector_firewall import FirewallConnector

    return await FirewallConnector().spec()


async def build_nac_swg_manifest() -> ConnectorPackage:
    """Return the nac-swg package manifest (Wave 3 network lane).

    Imported lazily so package-seeder stays installable even without the nac-swg
    wheel; the caller only reaches this when the ``CF_SEED_NAC_SWG`` gate is on.
    The connector constructor opens no client, so ``spec()`` has no I/O.
    """
    from cf_connector_nac_swg import NacSwgConnector

    return await NacSwgConnector().spec()


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


_TRANSIENT_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


def _jittered_delay(base: float, attempt: int) -> float:
    """Exponential-ish backoff with full jitter, capped at 5s.

    ``attempt`` is 1-indexed so the first retry pays roughly ``base``.
    """
    capped = min(base * (2 ** min(attempt - 1, 4)), 5.0)
    return random.uniform(0, capped)


async def _with_retry(
    fn: Any,
    *,
    max_attempts: int,
    base_backoff: float,
    label: str,
) -> httpx.Response:
    """Invoke ``fn()`` repeatedly, retrying transient failures."""
    last_exc: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp: httpx.Response = await fn()
        except (httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError) as e:
            last_exc = e
            logger.info(
                "seeder %s: transport error on attempt %d/%d: %s",
                label, attempt, max_attempts, e,
            )
        else:
            if resp.status_code in _TRANSIENT_STATUS:
                logger.info(
                    "seeder %s: transient %s on attempt %d/%d",
                    label, resp.status_code, attempt, max_attempts,
                )
            else:
                return resp
        if attempt < max_attempts:
            await asyncio.sleep(_jittered_delay(base_backoff, attempt))
    if last_exc is not None:
        raise TransientHTTPError(
            f"{label}: giving up after {max_attempts} attempts"
        ) from last_exc
    raise TransientHTTPError(
        f"{label}: giving up after {max_attempts} attempts "
        "(last status transient)"
    )


# ---------------------------------------------------------------------------
# Sequence primitives
# ---------------------------------------------------------------------------


async def _upload_manifest(
    client: httpx.AsyncClient,
    manifest: ConnectorPackage,
    *,
    max_attempts: int,
    base_backoff: float,
) -> tuple[bool, dict[str, Any]]:
    """POST /v1/packages with the JSON dry-run body.

    Returns ``(created, body)`` where ``created`` is True on the
    201-Created path and False when the server returned 409 because
    the version already exists (the idempotent branch).
    """
    payload = {"manifest": manifest.model_dump(mode="json")}

    async def _do() -> httpx.Response:
        return await client.post("/v1/packages", json=payload)

    resp = await _with_retry(
        _do,
        max_attempts=max_attempts,
        base_backoff=base_backoff,
        label="upload_manifest",
    )
    try:
        body = resp.json()
    except ValueError:
        body = {"raw": resp.text}
    if resp.status_code == httpx.codes.CREATED:
        return True, body
    if resp.status_code == httpx.codes.CONFLICT:
        # Either a duplicate version (idempotent re-run) or a
        # graduation-scorecard rejection. We treat the former as
        # success-so-far; the latter shows up as a state != DRAFT the
        # lifecycle probe below cannot advance from.
        return False, body
    raise RuntimeError(
        f"upload_manifest: unexpected {resp.status_code} — {body!r}"
    )


async def _current_lifecycle(
    client: httpx.AsyncClient,
    *,
    name: str,
    version: str,
    max_attempts: int,
    base_backoff: float,
) -> PackageLifecycle:
    """GET /v1/packages/{name}/versions/{version} — read current state."""

    async def _do() -> httpx.Response:
        return await client.get(f"/v1/packages/{name}/versions/{version}")

    resp = await _with_retry(
        _do,
        max_attempts=max_attempts,
        base_backoff=base_backoff,
        label="get_version",
    )
    if resp.status_code == httpx.codes.OK:
        body = resp.json()
        return PackageLifecycle(body["lifecycle"])
    if resp.status_code == httpx.codes.GONE:
        # RETIRED — terminal, can't advance. Surface as-is.
        return PackageLifecycle.RETIRED
    raise RuntimeError(
        f"get_version: unexpected {resp.status_code} — {resp.text!r}"
    )


async def _transition(
    client: httpx.AsyncClient,
    *,
    name: str,
    version: str,
    target: PackageLifecycle,
    max_attempts: int,
    base_backoff: float,
) -> PackageLifecycle:
    """POST the lifecycle transition. Returns the new state."""

    async def _do() -> httpx.Response:
        return await client.post(
            f"/v1/packages/{name}/versions/{version}/lifecycle",
            json={"target": target.value},
        )

    resp = await _with_retry(
        _do,
        max_attempts=max_attempts,
        base_backoff=base_backoff,
        label=f"transition->{target.value}",
    )
    if resp.status_code == httpx.codes.OK:
        body = resp.json()
        return PackageLifecycle(body["current"])
    raise RuntimeError(
        f"transition->{target.value}: unexpected {resp.status_code} — {resp.text!r}"
    )


# ---------------------------------------------------------------------------
# Tenant bootstrap
# ---------------------------------------------------------------------------


async def ensure_tenant(
    client: httpx.AsyncClient,
    *,
    tenant_id: str,
    display_name: str,
    max_attempts: int = 30,
    base_backoff: float = 1.0,
) -> bool:
    """Idempotently create ``tenant_id`` on the control plane.

    Returns ``True`` when the seeder created the tenant, ``False``
    when it already existed. A 409 from ``POST /v1/tenants`` (
    duplicate id) is treated as success — the seeder is designed to
    be re-runnable against a warm stack.

    This exists so a fresh ``docker compose up`` gives the console a
    tenant to write to when the create-connection wizard POSTs
    ``/v1/connectors`` (which 404s on an unknown ``tenant_id``).
    """

    async def _do() -> httpx.Response:
        return await client.post(
            "/v1/tenants",
            json={"id": tenant_id, "display_name": display_name},
        )

    resp = await _with_retry(
        _do,
        max_attempts=max_attempts,
        base_backoff=base_backoff,
        label=f"ensure_tenant({tenant_id})",
    )
    if resp.status_code == httpx.codes.CREATED:
        return True
    if resp.status_code == httpx.codes.CONFLICT:
        return False
    raise RuntimeError(
        f"ensure_tenant({tenant_id}): unexpected {resp.status_code} — {resp.text!r}"
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


# Forward path from every non-terminal state to PUBLISHED. Absent
# keys mean the caller cannot advance without operator action.
_TO_PUBLISHED: dict[PackageLifecycle, tuple[PackageLifecycle, ...]] = {
    PackageLifecycle.DRAFT: (PackageLifecycle.VERIFIED, PackageLifecycle.PUBLISHED),
    PackageLifecycle.VERIFIED: (PackageLifecycle.PUBLISHED,),
    PackageLifecycle.PUBLISHED: (),
}


async def run_seed(
    client: httpx.AsyncClient,
    *,
    manifest: ConnectorPackage | None = None,
    max_attempts: int = 30,
    base_backoff: float = 1.0,
) -> SeedResult:
    """Publish ``manifest`` (default: salesforce-orders) end-to-end.

    Idempotent: if the version already exists, we resume from its
    current lifecycle state instead of failing on the initial POST.
    """
    if manifest is None:
        manifest = await build_seed_manifest()

    attempts = 0

    # 1. Attempt the upload. `created=False` means the version already
    # exists in the control plane — we treat that as the idempotent
    # branch and move on to the lifecycle probe.
    created, _body = await _upload_manifest(
        client, manifest,
        max_attempts=max_attempts, base_backoff=base_backoff,
    )
    attempts += 1

    # 2. Read the current lifecycle. Fresh uploads land in DRAFT.
    state = await _current_lifecycle(
        client,
        name=manifest.name,
        version=manifest.version,
        max_attempts=max_attempts,
        base_backoff=base_backoff,
    )
    attempts += 1

    if state == PackageLifecycle.PUBLISHED:
        return SeedResult(
            outcome=(
                SeedOutcome.PUBLISHED if created else SeedOutcome.ALREADY_PUBLISHED
            ),
            package_name=manifest.name,
            version=manifest.version,
            attempts=attempts,
        )

    plan = _TO_PUBLISHED.get(state)
    if plan is None:
        raise RuntimeError(
            f"cannot advance {manifest.name}@{manifest.version} from "
            f"{state.value!r} to PUBLISHED"
        )

    # 3. Walk the forward path DRAFT -> VERIFIED -> PUBLISHED.
    for target in plan:
        state = await _transition(
            client,
            name=manifest.name,
            version=manifest.version,
            target=target,
            max_attempts=max_attempts,
            base_backoff=base_backoff,
        )
        attempts += 1

    if state != PackageLifecycle.PUBLISHED:
        raise RuntimeError(
            f"seed ended in unexpected state {state.value!r} for "
            f"{manifest.name}@{manifest.version}"
        )

    return SeedResult(
        outcome=SeedOutcome.PUBLISHED,
        package_name=manifest.name,
        version=manifest.version,
        attempts=attempts,
    )