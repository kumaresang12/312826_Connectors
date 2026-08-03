import { cn } from "@/lib/utils";

type IconProps = { className?: string };

const S = ({ children, className }: { children: React.ReactNode; className?: string }) => (
  <svg
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth={1.75}
    strokeLinecap="round"
    strokeLinejoin="round"
    className={cn("h-5 w-5", className)}
    aria-hidden="true"
  >
    {children}
  </svg>
);

// Each icon is a hand-drawn, monochrome, stroke-based glyph in the Lucide style —
// abstract geometric marks rather than real brand logos.

const Stripe = ({ className }: IconProps) => (
  <S className={className}>
    <path d="M7 8.5c0-1.1 1-1.8 2.5-1.8 1.6 0 3.2.6 4.2 1.1" />
    <path d="M15 12c-.8-.6-2.2-1.1-3.5-1.1-1.6 0-2.6.7-2.6 1.7 0 2.7 6.6 1.4 6.6 4.6 0 1.3-1.2 2.3-3.2 2.3-1.9 0-3.7-.7-4.8-1.4" />
  </S>
);

const Salesforce = ({ className }: IconProps) => (
  <S className={className}>
    <path d="M6 15a3 3 0 0 1 .6-5.9A4.5 4.5 0 0 1 15 8.2 3.5 3.5 0 0 1 20 12a3.5 3.5 0 0 1-3.5 3.5H7A3 3 0 0 1 6 15z" />
  </S>
);

const Zendesk = ({ className }: IconProps) => (
  <S className={className}>
    <path d="M4 6h7v11z" />
    <path d="M20 18h-7a7 7 0 0 1 7-7z" />
  </S>
);

const HubSpot = ({ className }: IconProps) => (
  <S className={className}>
    <circle cx="14" cy="14" r="4" />
    <circle cx="6" cy="6" r="2" />
    <path d="M14 10V6" />
    <path d="M7.4 7.4 11 11" />
  </S>
);

const Snowflake = ({ className }: IconProps) => (
  <S className={className}>
    <path d="M12 3v18" />
    <path d="m4.5 7.5 15 9" />
    <path d="m4.5 16.5 15-9" />
    <path d="M9 4.5 12 6l3-1.5" />
    <path d="M9 19.5 12 18l3 1.5" />
  </S>
);

const PagerDuty = ({ className }: IconProps) => (
  <S className={className}>
    <path d="M7 4h6a5 5 0 0 1 0 10H7z" />
    <path d="M7 14v6" />
  </S>
);

const Amplitude = ({ className }: IconProps) => (
  <S className={className}>
    <path d="M3 18c2 0 3-12 5-12s3 12 5 12 2-7 3.5-7S18 18 21 18" />
  </S>
);

const Slack = ({ className }: IconProps) => (
  <S className={className}>
    <rect x="4" y="10" width="8" height="4" rx="2" />
    <rect x="12" y="10" width="8" height="4" rx="2" />
    <rect x="10" y="4" width="4" height="8" rx="2" />
    <rect x="10" y="12" width="4" height="8" rx="2" />
  </S>
);

const GitHub = ({ className }: IconProps) => (
  <S className={className}>
    <path d="M9 19c-4 1.2-4-2-6-2" />
    <path d="M15 21v-3.3a3 3 0 0 0-.8-2.2c2.6-.3 5.3-1.3 5.3-5.8a4.5 4.5 0 0 0-1.3-3.2 4.2 4.2 0 0 0-.1-3.2s-1-.3-3.4 1.3a11.7 11.7 0 0 0-6 0C6.3 2 5.3 2.3 5.3 2.3a4.2 4.2 0 0 0-.1 3.2A4.5 4.5 0 0 0 4 8.7c0 4.5 2.7 5.5 5.3 5.8a3 3 0 0 0-.8 2.2V21" />
  </S>
);

const Linear = ({ className }: IconProps) => (
  <S className={className}>
    <path d="M3 13a9 9 0 0 1 8-8" />
    <path d="M3 17a13 13 0 0 1 12-12" />
    <path d="M6 20a13 13 0 0 1 13-13" />
    <path d="M11 20a8 8 0 0 1 8-8" />
  </S>
);

const Notion = ({ className }: IconProps) => (
  <S className={className}>
    <rect x="4" y="4" width="16" height="16" rx="2" />
    <path d="M9 8v8" />
    <path d="M9 8l6 8" />
    <path d="M15 8v8" />
  </S>
);

const Custom = ({ className }: IconProps) => (
  <S className={className}>
    <path d="M9 4v5" />
    <path d="M15 4v5" />
    <path d="M6 9h12v3a6 6 0 0 1-6 6 6 6 0 0 1-6-6z" />
    <path d="M12 18v3" />
  </S>
);

const map: Record<string, (p: IconProps) => React.ReactElement> = {
  stripe: Stripe,
  salesforce: Salesforce,
  zendesk: Zendesk,
  hubspot: HubSpot,
  snowflake: Snowflake,
  pagerduty: PagerDuty,
  amplitude: Amplitude,
  slack: Slack,
  github: GitHub,
  linear: Linear,
  notion: Notion,
  custom: Custom,
};

const keyFor = (provider: string) => provider.toLowerCase().replace(/\s+/g, "");

export function ProviderIcon({
  provider,
  className,
  fallback: Fallback = Custom,
}: {
  /**
   * Name to look a glyph up by. A list is tried in order, so a caller can say
   * "the package name, or failing that the vendor" without knowing which keys
   * this module happens to carry.
   */
  provider: string | string[];
  className?: string;
  /**
   * Rendered when nothing matches. Defaults to the generic plug, which reads
   * fine alone but turns a grid into rows of identical marks — so the catalog
   * passes the package's category glyph instead (see `PackageIcon`).
   */
  fallback?: React.ComponentType<IconProps>;
}) {
  const keys = Array.isArray(provider) ? provider : [provider];
  const Cmp = keys.map((k) => map[keyFor(k)]).find(Boolean) ?? Fallback;
  return <Cmp className={className} />;
}
