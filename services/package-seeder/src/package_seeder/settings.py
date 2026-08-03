"""Environment-driven settings for the seeder.

Kept as a `BaseSettings` subclass so the settings surface matches the
rest of the workspace's services (uniform ``CF_<PREFIX>_...`` env vars,
readable defaults, easy override in tests).
"""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration read from ``CF_SEEDER_*`` environment vars."""

    model_config = SettingsConfigDict(
        env_prefix="CF_SEEDER_",
        env_file=None,
        extra="ignore",
    )

    control_plane_url: str = Field(
        default="http://control-plane-api:8080",
        description="Base URL of the control-plane-api service.",
    )
    principal: str = Field(
        default="spiffe://local/package-seeder",
        description="Value for the X-CF-Principal header on every request.",
    )
    control_token: str = Field(
        default="",
        description=(
            "Optional bearer token (PAT) presented to a Keycloak-mode "
            "control plane. Empty ⇒ no Authorization header (dev / "
            "header-trust mode). Reads ``CF_SEEDER_CONTROL_TOKEN``."
        ),
    )
    max_attempts: int = Field(
        default=30,
        ge=1,
        description="Max retry attempts against transient failures.",
    )
    backoff_seconds: float = Field(
        default=1.0,
        gt=0.0,
        description="Base delay between retries (jittered).",
    )
    timeout_seconds: float = Field(
        default=10.0,
        gt=0.0,
        description="Per-request HTTP timeout.",
    )
    default_tenant_id: str = Field(
        default="dev",
        description=(
            "Id of a tenant the seeder ensures exists so the console's "
            "'New connection' wizard has somewhere to write to on a fresh "
            "compose stack. Matches AllowAllVerifier.default_tenant."
        ),
    )
    default_tenant_display_name: str = Field(
        default="Local dev",
        description="Display name paired with ``default_tenant_id``.",
    )
    seed_postgres_cdc: bool = Field(
        default=False,
        description=(
            "When true, also publish the postgres-cdc reference connector "
            "package (Part C / I1 demo). Gated + defaulted off so the "
            "existing single-package seed golden does not drift. Reads "
            "``CF_SEEDER_SEED_POSTGRES_CDC``; the entrypoint additionally "
            "honours the bare ``CF_SEED_POSTGRES_CDC`` knob used in the "
            "demo runbook."
        ),
    )
    seed_github: bool = Field(
        default=False,
        description=(
            "When true, also publish the github reference connector "
            "package (top-priority API-tool lane). Gated + defaulted off "
            "so the existing seed golden does not drift. Reads "
            "``CF_SEEDER_SEED_GITHUB``; the entrypoint additionally honours "
            "the bare ``CF_SEED_GITHUB`` knob used in compose."
        ),
    )
    seed_s3: bool = Field(
        default=False,
        description=(
            "When true, also publish the s3 reference connector package "
            "(top-priority cloud-SDK batch lane). Gated + defaulted off so "
            "the existing seed golden does not drift. Reads "
            "``CF_SEEDER_SEED_S3``; the entrypoint additionally honours the "
            "bare ``CF_SEED_S3`` knob used in compose."
        ),
    )
    seed_servicenow: bool = Field(
        default=False,
        description=(
            "When true, also publish the servicenow reference connector "
            "package (top-priority API-tool lane). Same gating shape as the "
            "others: reads ``CF_SEEDER_SEED_SERVICENOW``; the entrypoint "
            "also honours the bare ``CF_SEED_SERVICENOW`` knob."
        ),
    )
    seed_sharepoint: bool = Field(
        default=False,
        description=(
            "When true, also publish the sharepoint reference connector "
            "package (top-priority document batch lane). Same gating shape: "
            "reads ``CF_SEEDER_SEED_SHAREPOINT``; the entrypoint also "
            "honours the bare ``CF_SEED_SHAREPOINT`` knob."
        ),
    )
    seed_confluence: bool = Field(
        default=False,
        description=(
            "When true, also publish the confluence reference connector "
            "package (Foundation knowledge-corpus lane). Same gating shape: "
            "reads ``CF_SEEDER_SEED_CONFLUENCE``; the entrypoint also honours "
            "the bare ``CF_SEED_CONFLUENCE`` knob."
        ),
    )
    seed_entra_id: bool = Field(
        default=False,
        description=(
            "When true, also publish the entra-id reference connector package "
            "(Foundation identity-context / directory-read lane). Same gating "
            "shape: reads ``CF_SEEDER_SEED_ENTRA_ID``; the entrypoint also "
            "honours the bare ``CF_SEED_ENTRA_ID`` knob."
        ),
    )
    seed_aws_compute: bool = Field(
        default=False,
        description=(
            "When true, also publish the aws-compute reference connector "
            "package (Foundation cloud/infra lane: EC2 + EventBridge). Same "
            "gating shape: reads ``CF_SEEDER_SEED_AWS_COMPUTE``; the entrypoint "
            "also honours the bare ``CF_SEED_AWS_COMPUTE`` knob."
        ),
    )
    seed_slack: bool = Field(
        default=False,
        description=(
            "When true, also publish the slack reference connector package "
            "(Wave 1 collaboration lane). Same gating shape: reads "
            "``CF_SEEDER_SEED_SLACK``; the entrypoint also honours the bare "
            "``CF_SEED_SLACK`` knob used in compose."
        ),
    )
    seed_microsoft_teams: bool = Field(
        default=False,
        description=(
            "When true, also publish the microsoft-teams reference connector "
            "package (Wave 1 collaboration lane). Same gating shape: reads "
            "``CF_SEEDER_SEED_MICROSOFT_TEAMS``; the entrypoint also honours "
            "the bare ``CF_SEED_MICROSOFT_TEAMS`` knob."
        ),
    )
    seed_email_smtp: bool = Field(
        default=False,
        description=(
            "When true, also publish the email-smtp reference connector "
            "package (Wave 1 notification lane). Same gating shape: reads "
            "``CF_SEEDER_SEED_EMAIL_SMTP``; the entrypoint also honours the "
            "bare ``CF_SEED_EMAIL_SMTP`` knob."
        ),
    )
    seed_monitoring_apm: bool = Field(
        default=False,
        description=(
            "When true, also publish the monitoring-apm reference connector "
            "package (Wave 1 observability lane). Same gating shape: reads "
            "``CF_SEEDER_SEED_MONITORING_APM``; the entrypoint also honours the "
            "bare ``CF_SEED_MONITORING_APM`` knob."
        ),
    )
    seed_mulesoft: bool = Field(
        default=False,
        description=(
            "When true, also publish the mulesoft reference connector package "
            "(Wave 1 iPaaS lane). Same gating shape: reads "
            "``CF_SEEDER_SEED_MULESOFT``; the entrypoint also honours the bare "
            "``CF_SEED_MULESOFT`` knob."
        ),
    )
    seed_tidal_scheduler: bool = Field(
        default=False,
        description=(
            "When true, also publish the tidal-scheduler reference connector "
            "package (Wave 1 batch-ops lane). Same gating shape: reads "
            "``CF_SEEDER_SEED_TIDAL_SCHEDULER``; the entrypoint also honours "
            "the bare ``CF_SEED_TIDAL_SCHEDULER`` knob."
        ),
    )
    seed_mft: bool = Field(
        default=False,
        description=(
            "When true, also publish the mft reference connector package "
            "(Wave 1 file-handling lane). Same gating shape: reads "
            "``CF_SEEDER_SEED_MFT``; the entrypoint also honours the bare "
            "``CF_SEED_MFT`` knob."
        ),
    )
    seed_aws_cost: bool = Field(
        default=False,
        description=(
            "When true, also publish the aws-cost reference connector package "
            "(Wave 2 FinOps lane: Cost Explorer / CUR). Same gating shape: "
            "reads ``CF_SEEDER_SEED_AWS_COST``; the entrypoint also honours the "
            "bare ``CF_SEED_AWS_COST`` knob."
        ),
    )
    seed_jde: bool = Field(
        default=False,
        description=(
            "When true, also publish the jde reference connector package "
            "(Wave 2 ERP lane: JD Edwards AIS). Same gating shape: reads "
            "``CF_SEEDER_SEED_JDE``; the entrypoint also honours the bare "
            "``CF_SEED_JDE`` knob."
        ),
    )
    seed_pki_acme: bool = Field(
        default=False,
        description=(
            "When true, also publish the pki-acme reference connector package "
            "(Wave 2 PKI/identity lane: certificate lifecycle). Same gating "
            "shape: reads ``CF_SEEDER_SEED_PKI_ACME``; the entrypoint also "
            "honours the bare ``CF_SEED_PKI_ACME`` knob."
        ),
    )
    seed_aws_workspaces: bool = Field(
        default=False,
        description=(
            "When true, also publish the aws-workspaces reference connector "
            "package (Wave 2 VDI/EUC lane: WorkSpaces). Same gating shape: "
            "reads ``CF_SEEDER_SEED_AWS_WORKSPACES``; the entrypoint also "
            "honours the bare ``CF_SEED_AWS_WORKSPACES`` knob."
        ),
    )
    seed_genesys: bool = Field(
        default=False,
        description=(
            "When true, also publish the genesys reference connector package "
            "(Wave 2 CCaaS lane: Genesys Cloud CX). Same gating shape: reads "
            "``CF_SEEDER_SEED_GENESYS``; the entrypoint also honours the bare "
            "``CF_SEED_GENESYS`` knob."
        ),
    )
    seed_intune: bool = Field(
        default=False,
        description=(
            "When true, also publish the intune reference connector package "
            "(Wave 2 endpoint/EUC lane: Microsoft Intune). Same gating shape: "
            "reads ``CF_SEEDER_SEED_INTUNE``; the entrypoint also honours the "
            "bare ``CF_SEED_INTUNE`` knob."
        ),
    )
    seed_sap: bool = Field(
        default=False,
        description=(
            "When true, also publish the sap reference connector package "
            "(Wave 2 ERP lane: SAP over OData). Same gating shape: reads "
            "``CF_SEEDER_SEED_SAP``; the entrypoint also honours the bare "
            "``CF_SEED_SAP`` knob."
        ),
    )
    seed_backup: bool = Field(
        default=False,
        description=(
            "When true, also publish the backup reference connector package "
            "(Wave 2 data-protection lane). Same gating shape: reads "
            "``CF_SEEDER_SEED_BACKUP``; the entrypoint also honours the bare "
            "``CF_SEED_BACKUP`` knob."
        ),
    )
    seed_mdm: bool = Field(
        default=False,
        description=(
            "When true, also publish the mdm reference connector package "
            "(Wave 2 endpoint/MDM lane). Same gating shape: reads "
            "``CF_SEEDER_SEED_MDM``; the entrypoint also honours the bare "
            "``CF_SEED_MDM`` knob."
        ),
    )
    seed_mssql: bool = Field(
        default=False,
        description=(
            "When true, also publish the mssql reference connector package "
            "(Wave 2 database lane: MS SQL Server, read-only). Same gating "
            "shape: reads ``CF_SEEDER_SEED_MSSQL``; the entrypoint also honours "
            "the bare ``CF_SEED_MSSQL`` knob."
        ),
    )
    seed_oracle: bool = Field(
        default=False,
        description=(
            "When true, also publish the oracle reference connector package "
            "(Wave 2 database lane: Oracle, read-only). Same gating shape: "
            "reads ``CF_SEEDER_SEED_ORACLE``; the entrypoint also honours the "
            "bare ``CF_SEED_ORACLE`` knob."
        ),
    )
    seed_rpa: bool = Field(
        default=False,
        description=(
            "When true, also publish the rpa reference connector package "
            "(Wave 2 automation legacy-bridge lane). Same gating shape: reads "
            "``CF_SEEDER_SEED_RPA``; the entrypoint also honours the bare "
            "``CF_SEED_RPA`` knob."
        ),
    )
    seed_software_dist: bool = Field(
        default=False,
        description=(
            "When true, also publish the software-dist reference connector "
            "package (Wave 2 endpoint/EUC lane: software distribution / "
            "imaging). Same gating shape: reads ``CF_SEEDER_SEED_SOFTWARE_DIST``; "
            "the entrypoint also honours the bare ``CF_SEED_SOFTWARE_DIST`` knob."
        ),
    )
    seed_sap_pi: bool = Field(
        default=False,
        description=(
            "When true, also publish the sap-pi reference connector package "
            "(Wave 2 ERP integration lane: SAP PI/PO message monitoring). Same "
            "gating shape: reads ``CF_SEEDER_SEED_SAP_PI``; the entrypoint also "
            "honours the bare ``CF_SEED_SAP_PI`` knob."
        ),
    )
    seed_log_pipeline: bool = Field(
        default=False,
        description=(
            "When true, also publish the log-pipeline reference connector "
            "package (Wave 2 observability lane: log / event pipeline query). "
            "Same gating shape: reads ``CF_SEEDER_SEED_LOG_PIPELINE``; the "
            "entrypoint also honours the bare ``CF_SEED_LOG_PIPELINE`` knob."
        ),
    )
    seed_terraform: bool = Field(
        default=False,
        description=(
            "When true, also publish the terraform reference connector package "
            "(Wave 3 cloud/infra lane: IaC control API). Same gating shape: "
            "reads ``CF_SEEDER_SEED_TERRAFORM``; the entrypoint also honours the "
            "bare ``CF_SEED_TERRAFORM`` knob."
        ),
    )
    seed_network_controller: bool = Field(
        default=False,
        description=(
            "When true, also publish the network-controller reference connector "
            "package (Wave 3 network lane: controller API — highest blast "
            "radius). Same gating shape: reads "
            "``CF_SEEDER_SEED_NETWORK_CONTROLLER``; the entrypoint also honours "
            "the bare ``CF_SEED_NETWORK_CONTROLLER`` knob."
        ),
    )
    seed_firewall: bool = Field(
        default=False,
        description=(
            "When true, also publish the firewall reference connector package "
            "(Wave 3 network lane: firewall / secure access). Same gating "
            "shape: reads ``CF_SEEDER_SEED_FIREWALL``; the entrypoint also "
            "honours the bare ``CF_SEED_FIREWALL`` knob."
        ),
    )
    seed_nac_swg: bool = Field(
        default=False,
        description=(
            "When true, also publish the nac-swg reference connector package "
            "(Wave 3 network lane: NAC / secure web gateway, read-only). Same "
            "gating shape: reads ``CF_SEEDER_SEED_NAC_SWG``; the entrypoint also "
            "honours the bare ``CF_SEED_NAC_SWG`` knob."
        ),
    )
