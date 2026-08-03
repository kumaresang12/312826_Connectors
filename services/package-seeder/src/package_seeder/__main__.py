"""Runnable entry point for ``python -m package_seeder``.

Contract match with the shared services.Dockerfile:

- ``--check`` returns 0 without touching the network (healthcheck).
- ``--help`` returns 0 via argparse.
- Any other invocation runs the seed sequence against the control
  plane at ``$CF_SEEDER_CONTROL_PLANE_URL`` and exits 0 on success,
  non-zero on unrecoverable failure.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from collections.abc import Awaitable, Callable, Sequence

import httpx
from cf_core import ConnectorPackage

from package_seeder.seeder import (
    SeedOutcome,
    SeedResult,
    build_aws_compute_manifest,
    build_aws_cost_manifest,
    build_aws_workspaces_manifest,
    build_backup_manifest,
    build_confluence_manifest,
    build_email_smtp_manifest,
    build_entra_id_manifest,
    build_firewall_manifest,
    build_genesys_manifest,
    build_github_manifest,
    build_intune_manifest,
    build_jde_manifest,
    build_log_pipeline_manifest,
    build_mdm_manifest,
    build_mft_manifest,
    build_microsoft_teams_manifest,
    build_monitoring_apm_manifest,
    build_mssql_manifest,
    build_mulesoft_manifest,
    build_nac_swg_manifest,
    build_network_controller_manifest,
    build_oracle_manifest,
    build_pki_acme_manifest,
    build_rpa_manifest,
    build_sap_manifest,
    build_sap_pi_manifest,
    build_software_dist_manifest,
    build_terraform_manifest,
    build_postgres_cdc_manifest,
    build_s3_manifest,
    build_servicenow_manifest,
    build_sharepoint_manifest,
    build_slack_manifest,
    build_tidal_scheduler_manifest,
    ensure_tenant,
    run_seed,
)
from package_seeder.settings import Settings

logger = logging.getLogger("cf.seeder")


def _env_truthy(name: str) -> bool:
    """Return True when env var ``name`` is set to a truthy token."""
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _gate(setting_flag: bool, env_name: str) -> bool:
    """A connector is seeded when its Settings flag OR its bare env knob is on."""
    return setting_flag or _env_truthy(env_name)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="package-seeder")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Build the composition and exit 0 (Docker healthcheck).",
    )
    parser.add_argument(
        "--log-level",
        default="info",
        help="Root log level (default: info).",
    )
    # The shared Dockerfile's default CMD passes --port; accept + ignore
    # so a one-shot seeder can slot into the same image contract.
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=argparse.SUPPRESS,
    )
    return parser


async def _run(settings: Settings) -> int:
    headers = {"X-CF-Principal": settings.principal}
    # Keycloak-mode control planes reject header-trust; present a bearer PAT
    # when one is configured (CF_SEEDER_CONTROL_TOKEN).
    if settings.control_token.strip():
        headers["Authorization"] = f"Bearer {settings.control_token.strip()}"
    async with httpx.AsyncClient(
        base_url=settings.control_plane_url,
        timeout=settings.timeout_seconds,
        headers=headers,
    ) as client:
        tenant_created = await ensure_tenant(
            client,
            tenant_id=settings.default_tenant_id,
            display_name=settings.default_tenant_display_name,
            max_attempts=settings.max_attempts,
            base_backoff=settings.backoff_seconds,
        )
        result = await run_seed(
            client,
            max_attempts=settings.max_attempts,
            base_backoff=settings.backoff_seconds,
        )
        # Optional connector packages, published only when their gate is on.
        # Each spec is (payload_key, gate, manifest_builder); the base
        # single-package seed above always runs, so the golden holds when every
        # gate is off. Driving this off a table keeps the fan-out flat as Waves
        # add connectors (no per-connector branch here).
        SeedBuilder = Callable[[], Awaitable[ConnectorPackage]]
        optional_specs: list[tuple[str, bool, SeedBuilder]] = [
            # Part C / I1 demo + top-priority lanes.
            (
                "postgres_cdc",
                _gate(settings.seed_postgres_cdc, "CF_SEED_POSTGRES_CDC"),
                build_postgres_cdc_manifest,
            ),
            ("github", _gate(settings.seed_github, "CF_SEED_GITHUB"), build_github_manifest),
            ("s3", _gate(settings.seed_s3, "CF_SEED_S3"), build_s3_manifest),
            (
                "servicenow",
                _gate(settings.seed_servicenow, "CF_SEED_SERVICENOW"),
                build_servicenow_manifest,
            ),
            (
                "sharepoint",
                _gate(settings.seed_sharepoint, "CF_SEED_SHAREPOINT"),
                build_sharepoint_manifest,
            ),
            # Foundation lanes.
            (
                "confluence",
                _gate(settings.seed_confluence, "CF_SEED_CONFLUENCE"),
                build_confluence_manifest,
            ),
            (
                "entra_id",
                _gate(settings.seed_entra_id, "CF_SEED_ENTRA_ID"),
                build_entra_id_manifest,
            ),
            (
                "aws_compute",
                _gate(settings.seed_aws_compute, "CF_SEED_AWS_COMPUTE"),
                build_aws_compute_manifest,
            ),
            # Wave 1 lanes.
            ("slack", _gate(settings.seed_slack, "CF_SEED_SLACK"), build_slack_manifest),
            (
                "microsoft_teams",
                _gate(settings.seed_microsoft_teams, "CF_SEED_MICROSOFT_TEAMS"),
                build_microsoft_teams_manifest,
            ),
            (
                "email_smtp",
                _gate(settings.seed_email_smtp, "CF_SEED_EMAIL_SMTP"),
                build_email_smtp_manifest,
            ),
            (
                "monitoring_apm",
                _gate(settings.seed_monitoring_apm, "CF_SEED_MONITORING_APM"),
                build_monitoring_apm_manifest,
            ),
            (
                "mulesoft",
                _gate(settings.seed_mulesoft, "CF_SEED_MULESOFT"),
                build_mulesoft_manifest,
            ),
            (
                "tidal_scheduler",
                _gate(settings.seed_tidal_scheduler, "CF_SEED_TIDAL_SCHEDULER"),
                build_tidal_scheduler_manifest,
            ),
            ("mft", _gate(settings.seed_mft, "CF_SEED_MFT"), build_mft_manifest),
            # Wave 2 lanes.
            (
                "aws_cost",
                _gate(settings.seed_aws_cost, "CF_SEED_AWS_COST"),
                build_aws_cost_manifest,
            ),
            ("jde", _gate(settings.seed_jde, "CF_SEED_JDE"), build_jde_manifest),
            (
                "pki_acme",
                _gate(settings.seed_pki_acme, "CF_SEED_PKI_ACME"),
                build_pki_acme_manifest,
            ),
            (
                "aws_workspaces",
                _gate(settings.seed_aws_workspaces, "CF_SEED_AWS_WORKSPACES"),
                build_aws_workspaces_manifest,
            ),
            (
                "genesys",
                _gate(settings.seed_genesys, "CF_SEED_GENESYS"),
                build_genesys_manifest,
            ),
            ("intune", _gate(settings.seed_intune, "CF_SEED_INTUNE"), build_intune_manifest),
            ("sap", _gate(settings.seed_sap, "CF_SEED_SAP"), build_sap_manifest),
            ("backup", _gate(settings.seed_backup, "CF_SEED_BACKUP"), build_backup_manifest),
            ("mdm", _gate(settings.seed_mdm, "CF_SEED_MDM"), build_mdm_manifest),
            ("mssql", _gate(settings.seed_mssql, "CF_SEED_MSSQL"), build_mssql_manifest),
            ("oracle", _gate(settings.seed_oracle, "CF_SEED_ORACLE"), build_oracle_manifest),
            ("rpa", _gate(settings.seed_rpa, "CF_SEED_RPA"), build_rpa_manifest),
            (
                "software_dist",
                _gate(settings.seed_software_dist, "CF_SEED_SOFTWARE_DIST"),
                build_software_dist_manifest,
            ),
            (
                "sap_pi",
                _gate(settings.seed_sap_pi, "CF_SEED_SAP_PI"),
                build_sap_pi_manifest,
            ),
            (
                "log_pipeline",
                _gate(settings.seed_log_pipeline, "CF_SEED_LOG_PIPELINE"),
                build_log_pipeline_manifest,
            ),
            # Wave 3 lanes.
            (
                "terraform",
                _gate(settings.seed_terraform, "CF_SEED_TERRAFORM"),
                build_terraform_manifest,
            ),
            (
                "network_controller",
                _gate(
                    settings.seed_network_controller, "CF_SEED_NETWORK_CONTROLLER"
                ),
                build_network_controller_manifest,
            ),
            (
                "firewall",
                _gate(settings.seed_firewall, "CF_SEED_FIREWALL"),
                build_firewall_manifest,
            ),
            (
                "nac_swg",
                _gate(settings.seed_nac_swg, "CF_SEED_NAC_SWG"),
                build_nac_swg_manifest,
            ),
        ]
        optional_results: dict[str, SeedResult] = {}
        for payload_key, gate, build_manifest in optional_specs:
            if gate:
                optional_results[payload_key] = await run_seed(
                    client,
                    manifest=await build_manifest(),
                    max_attempts=settings.max_attempts,
                    base_backoff=settings.backoff_seconds,
                )
    payload: dict[str, object] = {
        "outcome": result.outcome.value,
        "package": result.package_name,
        "version": result.version,
        "attempts": result.attempts,
        "tenant_id": settings.default_tenant_id,
        "tenant_created": tenant_created,
    }
    for payload_key, seed_result in optional_results.items():
        payload[payload_key] = {
            "outcome": seed_result.outcome.value,
            "package": seed_result.package_name,
            "version": seed_result.version,
            "attempts": seed_result.attempts,
        }
    json.dump(payload, sys.stdout, sort_keys=True)
    sys.stdout.write("\n")
    failed = result.outcome == SeedOutcome.FAILED or any(
        seed_result.outcome == SeedOutcome.FAILED
        for seed_result in optional_results.values()
    )
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=args.log_level.upper(),
        format="%(levelname)s %(name)s: %(message)s",
    )
    settings = Settings()
    if args.check:
        # Build the composition (settings + argparse). Deliberately
        # DOES NOT import the connector or open a client — the whole
        # point of --check is a side-effect-free readiness probe.
        assert settings.control_plane_url
        return 0
    try:
        return asyncio.run(_run(settings))
    except Exception as exc:
        logger.error("seeder failed: %s", exc)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())