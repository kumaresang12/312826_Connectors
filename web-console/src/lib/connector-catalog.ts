/**
 * Presentational categories for the connector catalog, and the icon each one
 * gets.
 *
 * The server's `ConnectorPackage` carries no `category` field, so we derive one
 * from the package name. This is purely cosmetic — it groups the catalog into
 * titled sections and picks a glyph — and never affects behaviour. When the
 * server grows a real `category`, swap {@link categoryFor} to read it and
 * everything downstream keeps working.
 *
 * This lives in `lib/` rather than beside `/connectors` because two surfaces
 * render the same catalog: the browse page and step 1 of the create-connection
 * wizard. A package that reads as "Storage & Files" in one and "Other" in the
 * other would make them look like different catalogs.
 */

import {
  Activity,
  Archive,
  BookOpen,
  Briefcase,
  Cloud,
  Code2,
  Database,
  Factory,
  Fingerprint,
  HardDrive,
  Headset,
  MessagesSquare,
  MonitorSmartphone,
  Network,
  Plug,
  Workflow,
  type LucideIcon,
} from "lucide-react";

/** Section order in the catalog. "Other" is last by construction. */
export const CATEGORY_ORDER = [
  "Databases & CDC",
  "Cloud & Infrastructure",
  "Storage & Files",
  "Data Protection",
  "Knowledge & Content",
  "Business Apps & ITSM",
  "ERP",
  "Service Desk & CCaaS",
  "Collaboration & Messaging",
  "Observability & Monitoring",
  "Identity & Security",
  "Network & Security",
  "Endpoint & EUC",
  "Integration & Automation",
  "Developer",
  "Other",
] as const;

export type ConnectorCategory = (typeof CATEGORY_ORDER)[number];

// Names mirror the domains in docs/connectors/integration-landscape.md so the
// catalog lines up with the roadmap. Keep this in sync as connectors are
// seeded; anything unmapped falls into "Other".
const CATEGORY_BY_PACKAGE: Record<string, ConnectorCategory> = {
  // Databases & CDC
  "postgres-cdc": "Databases & CDC",
  mssql: "Databases & CDC",
  oracle: "Databases & CDC",
  // Cloud & Infrastructure
  "aws-compute": "Cloud & Infrastructure",
  "aws-cost": "Cloud & Infrastructure",
  terraform: "Cloud & Infrastructure",
  // Storage & Files
  "aws-s3": "Storage & Files",
  mft: "Storage & Files",
  // Data Protection (backup / recovery)
  backup: "Data Protection",
  // Knowledge & Content (corpus/ingestion sources)
  sharepoint: "Knowledge & Content",
  confluence: "Knowledge & Content",
  // Business Apps & ITSM
  "salesforce-orders": "Business Apps & ITSM",
  servicenow: "Business Apps & ITSM",
  jde: "Business Apps & ITSM",
  // ERP
  sap: "ERP",
  "sap-pi": "ERP",
  // Service Desk & CCaaS
  genesys: "Service Desk & CCaaS",
  // Collaboration & Messaging
  slack: "Collaboration & Messaging",
  "microsoft-teams": "Collaboration & Messaging",
  "email-smtp": "Collaboration & Messaging",
  // Observability & Monitoring
  "monitoring-apm": "Observability & Monitoring",
  "log-pipeline": "Observability & Monitoring",
  // Identity & Security
  "entra-id": "Identity & Security",
  "pki-acme": "Identity & Security",
  // Network & Security (controllers, firewalls, NAC/SWG)
  "network-controller": "Network & Security",
  firewall: "Network & Security",
  "nac-swg": "Network & Security",
  // Endpoint & EUC (device management + VDI)
  intune: "Endpoint & EUC",
  "aws-workspaces": "Endpoint & EUC",
  mdm: "Endpoint & EUC",
  "software-dist": "Endpoint & EUC",
  // Integration & Automation (iPaaS, schedulers, RPA)
  mulesoft: "Integration & Automation",
  "tidal-scheduler": "Integration & Automation",
  rpa: "Integration & Automation",
  // Developer
  github: "Developer",
};

/** The category for a package name. Unmapped names are "Other". */
export function categoryFor(packageName: string): ConnectorCategory {
  return CATEGORY_BY_PACKAGE[packageName] ?? "Other";
}

/**
 * One glyph per category.
 *
 * This exists because every package in this deployment reports the same vendor
 * (`connector-framework`), and only a handful have a hand-drawn brand-ish mark
 * in `ProviderIcon` — so an unqualified fallback renders the catalog as three
 * dozen identical plugs, which is unreadable at a glance. Falling back to the
 * *category* keeps the grid scannable: storage looks like storage, a database
 * looks like a database.
 */
const CATEGORY_ICON: Record<ConnectorCategory, LucideIcon> = {
  "Databases & CDC": Database,
  "Cloud & Infrastructure": Cloud,
  "Storage & Files": HardDrive,
  "Data Protection": Archive,
  "Knowledge & Content": BookOpen,
  "Business Apps & ITSM": Briefcase,
  ERP: Factory,
  "Service Desk & CCaaS": Headset,
  "Collaboration & Messaging": MessagesSquare,
  "Observability & Monitoring": Activity,
  "Identity & Security": Fingerprint,
  "Network & Security": Network,
  "Endpoint & EUC": MonitorSmartphone,
  "Integration & Automation": Workflow,
  Developer: Code2,
  Other: Plug,
};

export function categoryIcon(category: ConnectorCategory): LucideIcon {
  return CATEGORY_ICON[category];
}
