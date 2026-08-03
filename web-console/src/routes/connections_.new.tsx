/**
 * Create-connection wizard (Phase 5.6.2).
 *
 * Four live gateway calls, no mock data:
 *   1. Pick a PUBLISHED package version    (GET  /v1/packages, GET /v1/packages/{name}/versions)
 *   2. Fill config + credentials           (client-side only)
 *   3. Store credentials, save the instance (POST /v1/secrets/material,
 *                                            POST /v1/connectors)
 *   4. Validate + discover the instance    (POST /v1/connectors/{id}:validate, :discover)
 *
 * Credentials never have to leave the wizard as the user's problem: the
 * secret fields the manifest declares are collected as plaintext, POSTed
 * once to `/v1/secrets/material`, and it is the returned `vault://` refs
 * (not the values) that get merged into the connection config. Operators
 * who already manage their own Vault entries can switch the Credentials
 * block to "Use a reference" instead — which is also where the wizard
 * lands automatically if the deployment gives the control plane no Vault
 * write token.
 *
 * The instance is created BEFORE validate/discover because those two
 * endpoints operate on a persisted row (see
 * `services/control-plane-api/src/control_plane_api/routers/connectors.py`).
 * If validate or discover fail after save, the row still exists and the
 * user can retry from the detail page or delete it manually.
 *
 * When the northbound-rest URL isn't configured, validate/discover
 * return 503 with a ProblemDetail; we surface that as an inline banner
 * so the wizard's "instance created" outcome still stands.
 *
 * Config editing is a raw JSON textarea. RJSF wiring against the
 * connector's `config_schema` waits until the control plane exposes
 * the manifest on `GET /v1/packages/{name}/versions/{version}` (see
 * `docs/planning/phase-5.6-plan.md` §3.2 and §6).
 */

import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useMemo, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  Check,
  Globe,
  KeyRound,
  Lock,
  Plus,
  Search,
  Shield,
  Sparkles,
  Loader2,
  AlertTriangle,
  CheckCircle2,
  Info,
} from "lucide-react";
import { toast } from "sonner";

import {
  canonicalVaultRef,
  CredentialFields,
  CredentialModeHint,
  type CredentialMode,
} from "@/components/credential-fields";
import { DiscoveredAssets } from "@/components/discovered-assets";
import { PackageIcon } from "@/components/package-icon";
import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  isVaultWriteUnavailable,
  useConnectorPackages,
  useConnectorVersions,
  useCreateConnectorInstance,
  useDiscoverConnectorInstance,
  useStoreSecretMaterial,
  useValidateConnectorInstance,
} from "@/lib/api/hooks";
import type { ApiError } from "@/lib/api/client";
import { getActiveTenant } from "@/lib/api/client";
import { isOidcConfigured } from "@/lib/auth/session";
import type { ConfigField, ConnectorVersion } from "@/lib/api/schemas";
import { CATEGORY_ORDER, categoryFor } from "@/lib/connector-catalog";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/connections_/new")({
  head: () => ({
    meta: [
      { title: "New connection · plumbr" },
      {
        name: "description",
        content: "Wire a live connector instance against a published package.",
      },
    ],
  }),
  component: NewConnection,
});

/** Fallback tenant matches package-seeder's default (see settings.py). */
const DEFAULT_TENANT_ID = "dev";

/**
 * The active tenant for a create. In a real (OIDC) session it comes from
 * the token's `cf_tenant` claim via `getActiveTenant()`; the `"dev"`
 * fallback is only used in local dev where OIDC isn't configured.
 */
function resolveTenantId(): string {
  return getActiveTenant() ?? (isOidcConfigured() ? "" : DEFAULT_TENANT_ID);
}

type WizardStep = 1 | 2 | 3 | 4;

interface StepMeta {
  n: WizardStep;
  label: string;
}
const STEPS: readonly StepMeta[] = [
  { n: 1, label: "Package" },
  { n: 2, label: "Configure" },
  { n: 3, label: "Save" },
  { n: 4, label: "Verify" },
] as const;

/** A typed placeholder value for a non-secret field's JSON template. */
function placeholderForType(type: string): unknown {
  switch (type) {
    case "integer":
    case "number":
      return 0;
    case "boolean":
      return false;
    case "object":
      return {};
    case "array":
      return [];
    default:
      return "";
  }
}

/**
 * Build a per-connector config template from the manifest's field list.
 *
 * The point is discoverability: the user sees exactly which keys the
 * connector expects instead of an empty `{}`. Rules:
 *   - secret fields → OMITTED. The Credentials section owns them and
 *     their `vault://` refs are merged in at save time, so a secret
 *     never has to be typed into (or read out of) this JSON box.
 *   - required non-secret fields → their default, or a typed blank,
 *   - optional non-secret fields → omitted from the JSON (still listed
 *     in the reference table below the box) to keep the starting point
 *     minimal.
 *
 * Returns `"{}"` when the server didn't ship a schema (older manifest)
 * so the generic placeholder still applies.
 */
function buildConfigTemplate(fields: ConfigField[]): string {
  if (!fields || fields.length === 0) return "{}";
  const obj: Record<string, unknown> = {};
  for (const f of fields) {
    if (f.secret) continue;
    if (f.required) obj[f.name] = f.default ?? placeholderForType(f.type);
  }
  if (Object.keys(obj).length === 0) return "{}";
  return JSON.stringify(obj, null, 2);
}

/**
 * The instance-name shape the server enforces
 * (`schemas.ConnectorInstanceCreate.name`): lowercase, leading letter,
 * 3–64 chars of letters/digits/`_`/`-`.
 *
 * Checked client-side because the wizard's *first* write is the
 * credential call, whose `connection` field carries this same name — so
 * an unacceptable name surfaces as a bewildering "could not store
 * credentials" pointing at `body.connection`, and the credential looks
 * like the culprit when it was never examined.
 */
const INSTANCE_NAME_RE = /^[a-z][a-z0-9_-]{1,62}[a-z0-9]$/;

/** Coerce a typed name toward the accepted shape, for a one-click fix. */
function slugifyInstanceName(raw: string): string {
  const slug = raw
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/-{2,}/g, "-")
    .replace(/^[^a-z]+/, "")
    .replace(/[^a-z0-9]+$/, "");
  return slug.length >= 3 ? slug.slice(0, 64) : "";
}

/** Why `name` would be rejected, phrased for the field. `null` when fine. */
function instanceNameProblem(name: string): string | null {
  if (name === "") return null; // Empty is "incomplete", not "wrong".
  if (INSTANCE_NAME_RE.test(name)) return null;
  if (/[A-Z]/.test(name)) return "Uppercase letters aren't allowed.";
  if (!/^[a-z]/.test(name)) return "Must start with a letter.";
  if (name.length < 3) return "Must be at least 3 characters.";
  if (name.length > 64) return "Must be at most 64 characters.";
  if (/[^a-z0-9_-]/.test(name))
    return "Only letters, digits, hyphens, and underscores are allowed.";
  return "Must end with a letter or digit.";
}

/** Human-readable summary of an ApiError for inline banners. */
function errorLine(err: ApiError | null): string {
  if (!err) return "";
  const upstream = err.extra?.upstream as { detail?: string } | undefined;
  if (upstream?.detail) return `${err.status}: ${upstream.detail}`;
  return `${err.status} ${err.title}: ${err.detail}`;
}

function NewConnection() {
  const nav = useNavigate();
  const [step, setStep] = useState<WizardStep>(1);

  // Step 1 state.
  const [packageName, setPackageName] = useState<string | null>(null);
  const [packageVersion, setPackageVersion] = useState<string | null>(null);

  // Step 2 state.
  const [instanceName, setInstanceName] = useState("");
  const [configText, setConfigText] = useState<string>("{}");
  const [configError, setConfigError] = useState<string | null>(null);
  // The last auto-generated template. Lets us prefill the config box
  // from the connector's schema without clobbering edits the user has
  // actually typed (we only overwrite an untouched box or a prior
  // template).
  const [lastTemplate, setLastTemplate] = useState<string>("{}");

  // Credentials (step 2). `secretInputs` holds one entry per secret field
  // the manifest declares; what's IN it depends on the mode:
  //   - "store"     → the plaintext credential, POSTed once to
  //                   /v1/secrets/material and immediately forgotten,
  //   - "reference" → a vault:// URI the operator already owns.
  // Either way the wizard ends up merging `{field: "vault://…"}` into the
  // config, which is what the runtime resolves per-run.
  const [credentialMode, setCredentialMode] = useState<CredentialMode>("store");
  const [secretInputs, setSecretInputs] = useState<Record<string, string>>({});
  const [secretError, setSecretError] = useState<string | null>(null);

  // Step 4 state — populated after save.
  const [createdInstanceId, setCreatedInstanceId] = useState<string | null>(null);

  // ---------------------------------------------------------------------
  // Data.
  // ---------------------------------------------------------------------

  const packagesQ = useConnectorPackages();
  const packages = packagesQ.data ?? [];

  // Only fetch versions once a package is picked.
  const versionsQ = useConnectorVersions(packageName ?? "");
  const publishedVersions = useMemo(
    () => (versionsQ.data ?? []).filter((v) => v.lifecycle === "published"),
    [versionsQ.data],
  );

  const selectedPackage = packages.find((p) => p.name === packageName) ?? null;
  const selectedVersion: ConnectorVersion | null =
    publishedVersions.find((v) => v.version === packageVersion) ?? null;
  const configFields: ConfigField[] = selectedVersion?.config_schema ?? [];
  const secretFields = useMemo(
    () => configFields.filter((f) => f.secret),
    [configFields],
  );

  // ---------------------------------------------------------------------
  // Mutations.
  // ---------------------------------------------------------------------

  const createM = useCreateConnectorInstance({
    onSuccess: (instance) => {
      // Just record the id + advance. We DON'T call validateM.mutate()
      // here: at this point `createdInstanceId` state hasn't committed,
      // so the validate hook would still be bound to the empty-string id
      // and POST to `/v1/connectors/:validate` (→ 405). The useEffect
      // below fires validate once the id is actually in state.
      setCreatedInstanceId(instance.id);
      setStep(4);
    },
    onError: (err) => {
      toast.error("Could not create connection", { description: errorLine(err) });
    },
  });

  const storeM = useStoreSecretMaterial();
  const validateM = useValidateConnectorInstance(createdInstanceId ?? "");
  const discoverM = useDiscoverConnectorInstance(createdInstanceId ?? "");

  // Kick off validate only after the new instance id has been committed
  // to state (so the hook is bound to the real id, not ""). The wizard's
  // promise is "save + verify" in one gesture; the instance row is
  // already durable regardless of the verify outcome.
  useEffect(() => {
    if (createdInstanceId) validateM.mutate();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [createdInstanceId]);

  // ---------------------------------------------------------------------
  // Step transitions.
  // ---------------------------------------------------------------------

  function goToConfigure(name: string, version: string) {
    setPackageName(name);
    setPackageVersion(version);
    // Seed a sensible default instance name once the user picks a
    // package — they can override it in step 2.
    if (!instanceName) setInstanceName(name);
    // Prefill the config box with a template derived from THIS version's
    // schema, so the user sees the exact keys the connector expects
    // (secrets as vault:// refs). Only overwrite an untouched box or a
    // previously-generated template — never edits the user made.
    const versionObj =
      (versionsQ.data ?? []).find(
        (v) => v.version === version && v.lifecycle === "published",
      ) ?? null;
    const tpl = buildConfigTemplate(versionObj?.config_schema ?? []);
    const untouched =
      configText.trim() === "" ||
      configText.trim() === "{}" ||
      configText === lastTemplate;
    if (untouched) {
      setConfigText(tpl);
      setConfigError(null);
    }
    setLastTemplate(tpl);
    // Credentials belong to the package that was just picked; carrying
    // them across a package switch would silently store the wrong thing.
    setSecretInputs({});
    setSecretError(null);
    setStep(2);
  }

  /** Non-empty credential inputs, keyed by config field name. */
  function filledSecrets(): Record<string, string> {
    return Object.fromEntries(
      Object.entries(secretInputs)
        .map(([k, v]) => [k, v.trim()] as const)
        .filter(([, v]) => v !== ""),
    );
  }

  function goToSave() {
    // The name is written to Vault's path and to the instance row, so a
    // rejectable name has to stop here rather than mid-save.
    if (instanceNameProblem(instanceName) !== null) return;
    // Parse the JSON textarea; the create call will reject a
    // malformed body anyway but a client-side check keeps the error
    // close to the field.
    try {
      JSON.parse(configText || "{}");
      setConfigError(null);
    } catch (e) {
      setConfigError((e as Error).message);
      return;
    }

    // Every required secret needs a value (or a ref) before we can save —
    // a connection missing one fails at validate with a less obvious
    // error, so catch it here where the field is.
    const filled = filledSecrets();
    const missing = secretFields
      .filter((f) => f.required && !filled[f.name])
      .map((f) => f.name);
    if (missing.length > 0) {
      setSecretError(
        credentialMode === "store"
          ? `Enter a value for: ${missing.join(", ")}`
          : `Enter a vault:// reference for: ${missing.join(", ")}`,
      );
      return;
    }
    if (credentialMode === "reference") {
      const bad = Object.entries(filled)
        .filter(([, v]) => !v.startsWith("vault://"))
        .map(([k]) => k);
      if (bad.length > 0) {
        setSecretError(`Not a vault:// reference: ${bad.join(", ")}`);
        return;
      }
    }
    setSecretError(null);
    setStep(3);
  }

  /**
   * Persist the connection, storing credentials first when asked to.
   *
   * Order matters: the refs have to exist in the config we POST, so the
   * Vault write happens before the instance row is created. If the write
   * fails the connection is never created — better than a half-wired row
   * whose secret resolves to nothing.
   */
  async function save() {
    if (!packageName || !packageVersion) return;
    let config: Record<string, unknown>;
    try {
      config = JSON.parse(configText || "{}") as Record<string, unknown>;
    } catch (e) {
      setConfigError((e as Error).message);
      setStep(2);
      return;
    }
    const tenantId = resolveTenantId();
    const filled = filledSecrets();

    let refs: Record<string, string> = {};
    if (credentialMode === "reference") {
      refs = filled;
    } else if (Object.keys(filled).length > 0) {
      try {
        const stored = await storeM.mutateAsync({
          tenant_id: tenantId,
          connector: packageName,
          connection: instanceName,
          values: filled,
        });
        refs = stored.refs;
      } catch (e) {
        const err = e as ApiError;
        if (isVaultWriteUnavailable(err)) {
          // The deployment can't write to Vault for us. Fall back to the
          // bring-your-own-reference path with the canonical paths
          // prefilled, so the user knows exactly what to create.
          setCredentialMode("reference");
          setSecretInputs(
            Object.fromEntries(
              secretFields.map((f) => [
                f.name,
                canonicalVaultRef(tenantId, packageName, instanceName, f.name),
              ]),
            ),
          );
          setSecretError(
            "This deployment doesn't store credentials for you. Create these in Vault and reference them here.",
          );
          setStep(2);
          toast.error("Vault write is not available", {
            description: errorLine(err),
          });
          return;
        }
        toast.error("Could not store credentials", { description: errorLine(err) });
        return;
      }
    }

    createM.mutate({
      tenant_id: tenantId,
      name: instanceName,
      package_name: packageName,
      package_version: packageVersion,
      // Refs last: a stored credential always wins over a stale hand-typed
      // key of the same name left in the JSON box.
      config: { ...config, ...refs },
    });
  }

  // ---------------------------------------------------------------------
  // Render.
  // ---------------------------------------------------------------------

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6 lg:p-8">
      <Link
        to="/connections"
        className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="h-4 w-4" /> Back to connections
      </Link>

      <PageHeader
        eyebrow={`Step ${step} of 4`}
        title="New connection"
        description="Wire an instance of a published connector package. Config is stored on the control plane; secrets stay in Vault."
      />

      <div className="flex items-center gap-2 text-xs">
        {STEPS.map((s, i) => (
          <div key={s.n} className="flex flex-1 items-center gap-2">
            <div
              className={cn(
                "flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-[11px] font-medium ring-1 ring-inset",
                step >= s.n
                  ? "bg-brand text-brand-foreground ring-brand"
                  : "bg-muted text-muted-foreground ring-border",
              )}
            >
              {step > s.n ? <Check className="h-3 w-3" /> : s.n}
            </div>
            <div
              className={cn(
                "text-xs font-medium",
                step >= s.n ? "text-foreground" : "text-muted-foreground",
              )}
            >
              {s.label}
            </div>
            {i < STEPS.length - 1 && (
              <div className={cn("h-px flex-1", step > s.n ? "bg-brand" : "bg-border")} />
            )}
          </div>
        ))}
      </div>

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_320px]">
        <div className="min-w-0 space-y-6">
          {step === 1 && (
            <Step1PickPackage
              packages={packages}
              loading={packagesQ.isLoading}
              error={packagesQ.error}
              versions={publishedVersions}
              versionsLoading={versionsQ.isLoading}
              selectedName={packageName}
              onPick={(name) => {
                setPackageName(name);
                setPackageVersion(null);
              }}
              onContinue={(name, version) => goToConfigure(name, version)}
            />
          )}
          {step === 2 && selectedPackage && (
            <Step2Configure
              packageName={selectedPackage.name}
              packageVersion={packageVersion!}
              fields={configFields}
              instanceName={instanceName}
              onInstanceNameChange={setInstanceName}
              configText={configText}
              onConfigTextChange={(t) => {
                setConfigText(t);
                setConfigError(null);
              }}
              configError={configError}
              secretFields={secretFields}
              credentialMode={credentialMode}
              onCredentialModeChange={(mode) => {
                setCredentialMode(mode);
                setSecretError(null);
                // Switching modes changes what the inputs MEAN, so never
                // carry a value across: a plaintext password left in a
                // "reference" box would be stored as a literal config
                // value (and a ref typed as a password would be written
                // into Vault verbatim).
                setSecretInputs(
                  mode === "reference"
                    ? Object.fromEntries(
                        secretFields.map((f) => [
                          f.name,
                          canonicalVaultRef(
                            resolveTenantId(),
                            selectedPackage.name,
                            instanceName,
                            f.name,
                          ),
                        ]),
                      )
                    : {},
                );
              }}
              secretInputs={secretInputs}
              onSecretInputChange={(field, value) => {
                setSecretInputs((prev) => ({ ...prev, [field]: value }));
                setSecretError(null);
              }}
              secretError={secretError}
              onBack={() => setStep(1)}
              onContinue={goToSave}
            />
          )}
          {step === 3 && selectedPackage && (
            <Step3Save
              packageName={selectedPackage.name}
              packageVersion={packageVersion!}
              instanceName={instanceName}
              tenantId={resolveTenantId()}
              configText={configText}
              credentialMode={credentialMode}
              credentialFields={Object.keys(filledSecrets())}
              saving={createM.isPending || storeM.isPending}
              storing={storeM.isPending}
              saveError={createM.error}
              onBack={() => setStep(2)}
              onSave={() => void save()}
            />
          )}
          {step === 4 && createdInstanceId && (
            <Step4Verify
              instanceId={createdInstanceId}
              instanceName={instanceName}
              validate={validateM}
              discover={discoverM}
              onDone={() => nav({ to: "/connections" })}
            />
          )}
        </div>

        <PreviewPanel
          packageName={packageName}
          packageVersion={packageVersion}
          instanceName={instanceName}
          step={step}
        />
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Step 1 — Pick package.
// ---------------------------------------------------------------------------

/**
 * Package picker.
 *
 * Shaped like `/connectors` (search + category rail + a grid of square tiles)
 * rather than inventing a second catalog layout, because it *is* the same
 * catalog — an operator who browsed it five minutes ago should recognise it.
 *
 * Two things the plain grid got wrong at this catalog's size:
 *
 *   - Three dozen packages seeded under one vendor rendered as three dozen
 *     identical plug icons over three dozen identical `connector-framework`
 *     captions, so nothing was scannable and the vendor line was pure noise.
 *     Tiles now carry the package's category glyph (`PackageIcon`) and the
 *     category name, and the rail narrows the grid instead of scrolling it.
 *   - Version choice sat *below* the grid, so picking a package scrolled the
 *     thing you just clicked off-screen and the way forward with it. It is now
 *     a sticky bar pinned to the bottom of the viewport, and since a package
 *     almost always has exactly one published version, that bar usually reads
 *     "Continue" rather than asking a question.
 */
function Step1PickPackage(props: {
  packages: { name: string; vendor: string; display_name: string }[];
  loading: boolean;
  error: ApiError | null;
  versions: { version: string; lifecycle: string }[];
  versionsLoading: boolean;
  selectedName: string | null;
  onPick: (name: string) => void;
  onContinue: (name: string, version: string) => void;
}) {
  const {
    packages,
    loading,
    error,
    versions,
    versionsLoading,
    selectedName,
    onPick,
    onContinue,
  } = props;

  const [q, setQ] = useState("");
  const [cat, setCat] = useState<string>("all");

  // Only categories that actually have a package, in catalog order.
  const categories = useMemo(() => {
    const counts = new Map<string, number>();
    for (const p of packages) {
      const c = categoryFor(p.name);
      counts.set(c, (counts.get(c) ?? 0) + 1);
    }
    return CATEGORY_ORDER.filter((c) => counts.has(c)).map((c) => ({
      key: c as string,
      count: counts.get(c) as number,
    }));
  }, [packages]);

  // A query searches the whole catalog; with no query the rail filters it.
  // Same rule as /connectors, so a search there and here behave alike.
  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return packages.filter((p) => {
      if (needle) {
        return (
          p.display_name.toLowerCase().includes(needle) ||
          p.name.toLowerCase().includes(needle) ||
          categoryFor(p.name).toLowerCase().includes(needle)
        );
      }
      return cat === "all" || categoryFor(p.name) === cat;
    });
  }, [packages, q, cat]);

  const selected = packages.find((p) => p.name === selectedName) ?? null;

  return (
    <div className="space-y-4">
      <Card>
        <CardContent className="space-y-5 p-6">
          <div className="flex items-start justify-between gap-4">
            <div>
              <h2 className="font-display text-xl">Choose a package</h2>
              <p className="text-sm text-muted-foreground">
                Only <em>published</em> package versions can back a new
                connection.
              </p>
            </div>
            <div className="hidden shrink-0 items-center gap-1.5 rounded-full border border-border/60 bg-muted/40 px-2.5 py-1 text-[11px] text-muted-foreground sm:flex">
              <Sparkles className="h-3 w-3 text-brand" /> {packages.length}{" "}
              packages
            </div>
          </div>

          {error && (
            <Alert variant="destructive">
              <AlertTriangle className="h-4 w-4" />
              <AlertTitle>Could not load packages</AlertTitle>
              <AlertDescription>{errorLine(error)}</AlertDescription>
            </Alert>
          )}

          {loading && <PackageGridSkeleton />}

          {!loading && packages.length === 0 && !error && (
            <Alert>
              <AlertTriangle className="h-4 w-4" />
              <AlertTitle>No packages found</AlertTitle>
              <AlertDescription>
                The catalog is empty. On a fresh compose stack the{" "}
                <code className="rounded bg-muted px-1">package-seeder</code>{" "}
                service publishes{" "}
                <code className="rounded bg-muted px-1">salesforce-orders</code>{" "}
                — re-run it with{" "}
                <code className="rounded bg-muted px-1">
                  docker compose run --rm package-seeder
                </code>
                .
              </AlertDescription>
            </Alert>
          )}

          {!loading && packages.length > 0 && (
            <div className="grid grid-cols-1 gap-5 sm:grid-cols-[190px_1fr]">
              <aside className="space-y-3">
                <div className="relative">
                  <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
                  <Input
                    value={q}
                    onChange={(e) => setQ(e.target.value)}
                    placeholder="Search packages…"
                    className="pl-9"
                    aria-label="Search packages"
                  />
                </div>
                {/* Scrolls independently: sixteen categories must not decide
                    how tall the grid beside them is. */}
                <nav className="max-h-[420px] space-y-0.5 overflow-y-auto pr-1">
                  <RailFilter
                    label="All"
                    count={packages.length}
                    active={cat === "all" && !q}
                    onClick={() => {
                      setCat("all");
                      setQ("");
                    }}
                  />
                  {categories.map((c) => (
                    <RailFilter
                      key={c.key}
                      label={c.key}
                      count={c.count}
                      active={cat === c.key && !q}
                      onClick={() => {
                        setCat(c.key);
                        setQ("");
                      }}
                    />
                  ))}
                </nav>
              </aside>

              <div className="min-w-0">
                {/* Three columns at the widest, not four: this column already
                    gives 320px to the preview rail and 190px to the filters,
                    so a fourth tile would clip the longer display names. */}
                <div className="grid grid-cols-2 gap-3 xl:grid-cols-3">
                  {shown.map((p) => (
                    <PackageTile
                      key={p.name}
                      pkg={p}
                      active={selectedName === p.name}
                      onClick={() => onPick(p.name)}
                    />
                  ))}
                </div>

                {shown.length === 0 && (
                  <div className="rounded-lg border border-dashed border-border/60 py-12 text-center text-sm text-muted-foreground">
                    No packages match “{q}”.
                  </div>
                )}
              </div>
            </div>
          )}

          <div className="flex items-center gap-1.5 border-t border-border/60 pt-4 text-xs text-muted-foreground">
            <Lock className="h-3 w-3 shrink-0 text-brand" /> Secrets stay in
            Vault — never in the browser.
          </div>
        </CardContent>
      </Card>

      {selected && (
        <SelectionBar
          pkg={selected}
          versions={versions}
          versionsLoading={versionsLoading}
          onContinue={(version) => onContinue(selected.name, version)}
        />
      )}
    </div>
  );
}

function RailFilter({
  label,
  count,
  active,
  onClick,
}: {
  label: string;
  count: number;
  active: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        "flex w-full items-center justify-between rounded-md px-2.5 py-1.5 text-left text-[13px] transition-colors",
        active
          ? "bg-brand-soft/50 font-medium text-brand"
          : "text-muted-foreground hover:bg-muted/50 hover:text-foreground",
      )}
    >
      <span className="truncate">{label}</span>
      <span className="ml-2 shrink-0 text-xs tabular-nums opacity-70">
        {count}
      </span>
    </button>
  );
}

function PackageTile({
  pkg,
  active,
  onClick,
}: {
  pkg: { name: string; vendor: string; display_name: string };
  active: boolean;
  onClick: () => void;
}) {
  const category = categoryFor(pkg.name);
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      title={pkg.name}
      className={cn(
        // A fixed height keeps the grid on a baseline whether a name wraps to
        // one line or three ("AWS Compute (EC2 + EventBridge)").
        "group relative flex h-[132px] flex-col items-center justify-center gap-2.5 rounded-xl border p-3 text-center transition",
        active
          ? "border-brand bg-brand-soft/50 shadow-[var(--shadow-glow)]"
          : "border-border/60 hover:border-brand/40 hover:bg-muted/30 hover:shadow-[var(--shadow-glow)]",
      )}
    >
      {active && (
        <span className="absolute right-2 top-2 flex h-5 w-5 items-center justify-center rounded-full bg-brand text-brand-foreground">
          <Check className="h-3 w-3" />
        </span>
      )}
      <div
        className={cn(
          "flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border transition",
          active
            ? "border-brand/40 bg-background text-brand"
            : "border-border/60 bg-brand-soft/30 text-brand",
        )}
      >
        <PackageIcon
          packageName={pkg.name}
          vendor={pkg.vendor}
          className="h-[22px] w-[22px]"
        />
      </div>
      <div className="min-w-0 space-y-0.5">
        <div className="line-clamp-2 text-[13px] font-medium leading-tight">
          {pkg.display_name}
        </div>
        {/* The category, not the vendor: every package here reports the same
            vendor, so printing it 35 times said nothing. */}
        <div className="line-clamp-1 text-[10px] text-muted-foreground">
          {category}
        </div>
      </div>
    </button>
  );
}

function PackageGridSkeleton() {
  return (
    <div className="grid grid-cols-2 gap-3 xl:grid-cols-3">
      {Array.from({ length: 6 }).map((_, i) => (
        <div
          key={i}
          className="flex h-[132px] flex-col items-center justify-center gap-2.5 rounded-xl border border-border/60 p-3"
        >
          <div className="h-11 w-11 animate-pulse rounded-xl bg-muted/60" />
          <div className="h-3 w-20 animate-pulse rounded bg-muted/50" />
          <div className="h-2 w-12 animate-pulse rounded bg-muted/40" />
        </div>
      ))}
    </div>
  );
}

/**
 * The pinned "you picked X, here's the way forward" bar.
 *
 * Sticky at the bottom of the viewport so the choice and the button that acts
 * on it stay reachable no matter how far down the grid the click happened —
 * the old layout put the version list under the grid, where selecting a
 * package near the top meant scrolling past everything to proceed.
 *
 * One published version (the common case) collapses to a single Continue
 * button; more than one lists them, since picking is then a real decision.
 */
function SelectionBar(props: {
  pkg: { name: string; vendor: string; display_name: string };
  versions: { version: string; lifecycle: string }[];
  versionsLoading: boolean;
  onContinue: (version: string) => void;
}) {
  const { pkg, versions, versionsLoading, onContinue } = props;
  const only = versions.length === 1 ? versions[0] : null;

  return (
    <div className="sticky bottom-4 z-10">
      <Card className="border-brand/40 bg-card/95 shadow-[var(--shadow-glow)] backdrop-blur supports-[backdrop-filter]:bg-card/80">
        <CardContent className="flex flex-wrap items-center gap-x-4 gap-y-3 p-4">
          <div className="flex min-w-0 flex-1 items-center gap-3">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-brand/40 bg-brand-soft/30 text-brand">
              <PackageIcon
                packageName={pkg.name}
                vendor={pkg.vendor}
                className="h-5 w-5"
              />
            </div>
            <div className="min-w-0">
              <div className="truncate text-sm font-medium leading-tight">
                {pkg.display_name}
              </div>
              <div className="truncate font-mono text-[11px] text-muted-foreground">
                {pkg.name}
                {only ? `@${only.version}` : ""}
              </div>
            </div>
          </div>

          {versionsLoading ? (
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" /> Loading versions…
            </div>
          ) : versions.length === 0 ? (
            <div className="flex items-start gap-2 text-xs text-muted-foreground">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning" />
              <span>
                No <em>published</em> version yet. Publish one via{" "}
                <code className="rounded bg-muted px-1">
                  POST /v1/packages/{pkg.name}/versions/&lt;v&gt;/lifecycle
                </code>
                .
              </span>
            </div>
          ) : only ? (
            <Button
              onClick={() => onContinue(only.version)}
              className="bg-brand text-brand-foreground hover:bg-brand/90"
            >
              Continue
              <ArrowRight className="ml-1 h-4 w-4" />
            </Button>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <Label className="text-[11px] uppercase tracking-wider text-muted-foreground">
                Version
              </Label>
              {versions.map((v) => (
                <button
                  key={v.version}
                  onClick={() => onContinue(v.version)}
                  className="inline-flex items-center gap-1.5 rounded-md border border-border/60 bg-muted/20 px-3 py-1.5 font-mono text-xs transition hover:border-brand hover:bg-brand-soft/40"
                >
                  {v.version}
                  <ArrowRight className="h-3 w-3" />
                </button>
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Step 2 — Configure.
// ---------------------------------------------------------------------------

function Step2Configure(props: {
  packageName: string;
  packageVersion: string;
  fields: ConfigField[];
  instanceName: string;
  onInstanceNameChange: (v: string) => void;
  configText: string;
  onConfigTextChange: (v: string) => void;
  configError: string | null;
  secretFields: ConfigField[];
  credentialMode: CredentialMode;
  onCredentialModeChange: (mode: CredentialMode) => void;
  secretInputs: Record<string, string>;
  onSecretInputChange: (field: string, value: string) => void;
  secretError: string | null;
  onBack: () => void;
  onContinue: () => void;
}) {
  const {
    packageName,
    packageVersion,
    fields,
    instanceName,
    onInstanceNameChange,
    configText,
    onConfigTextChange,
    configError,
    secretFields,
    credentialMode,
    onCredentialModeChange,
    secretInputs,
    onSecretInputChange,
    secretError,
    onBack,
    onContinue,
  } = props;

  const nameProblem = instanceNameProblem(instanceName);
  const nameSuggestion = slugifyInstanceName(instanceName);

  return (
    <Card>
      <CardContent className="space-y-5 p-6">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-md border border-border/60 bg-brand-soft/50 text-brand">
            <PackageIcon packageName={packageName} className="h-5 w-5" />
          </div>
          <div>
            <div className="font-medium">{packageName}</div>
            <div className="font-mono text-xs text-muted-foreground">{packageVersion}</div>
          </div>
        </div>

        <div className="space-y-2">
          <Label htmlFor="name">Instance name</Label>
          <Input
            id="name"
            value={instanceName}
            onChange={(e) => onInstanceNameChange(e.target.value)}
            placeholder="e.g. salesforce-orders-prod"
            aria-invalid={nameProblem !== null}
            className={cn(nameProblem && "border-destructive")}
          />
          {nameProblem ? (
            <p className="flex flex-wrap items-center gap-1.5 text-xs text-destructive">
              {nameProblem}
              {nameSuggestion && (
                <button
                  type="button"
                  onClick={() => onInstanceNameChange(nameSuggestion)}
                  className="font-mono underline decoration-dotted hover:text-foreground"
                >
                  use {nameSuggestion}
                </button>
              )}
            </p>
          ) : (
            <p className="text-xs text-muted-foreground">
              Lowercase, starting with a letter; hyphens and underscores allowed. Used
              as the connection's stable id.
            </p>
          )}
        </div>

        <CredentialsSection
          secretFields={secretFields}
          mode={credentialMode}
          onModeChange={onCredentialModeChange}
          values={secretInputs}
          onChange={onSecretInputChange}
          error={secretError}
        />

        <div className="space-y-2">
          <Label htmlFor="config">Config (JSON)</Label>
          <Textarea
            id="config"
            value={configText}
            onChange={(e) => onConfigTextChange(e.target.value)}
            className="font-mono text-xs"
            rows={10}
            spellCheck={false}
            placeholder='{"base_url": "https://example.my.salesforce.com", "page_size": 100}'
          />
          {configError ? (
            <p className="text-xs text-destructive">JSON error: {configError}</p>
          ) : (
            <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
              <Shield className="h-3 w-3 text-brand" />
              Prefilled from the connector's schema.
              {secretFields.length > 0
                ? " Non-secret settings only — credentials are handled above."
                : " This connector declares no credentials."}
            </p>
          )}
        </div>

        <ConfigFieldReference
          fields={fields}
          configText={configText}
          onConfigTextChange={onConfigTextChange}
        />

        <div className="flex justify-between pt-2">
          <Button variant="ghost" onClick={onBack}>
            Back
          </Button>
          <Button
            disabled={!instanceName || nameProblem !== null}
            onClick={onContinue}
            className="bg-brand text-brand-foreground hover:bg-brand/90"
          >
            Continue
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

/**
 * Credential inputs for every secret field the manifest declares.
 *
 * This is the section that removes "…but where do I put the password?".
 * In `store` mode the user types the credential and the control plane
 * writes it to Vault at the canonical path, handing back the `vault://`
 * ref that actually lands in the connection config — so nobody has to
 * learn Vault's path layout, and the console still never persists a
 * secret. `reference` mode is the escape hatch for operators who already
 * manage their own Vault entries (and the automatic fallback when the
 * deployment gives the control plane no write token).
 *
 * The inputs themselves (masking, character count, duplicate-value
 * warning) come from the shared `CredentialFields` so the detail page's
 * "Update credentials" card behaves identically.
 */
function CredentialsSection(props: {
  secretFields: ConfigField[];
  mode: CredentialMode;
  onModeChange: (mode: CredentialMode) => void;
  values: Record<string, string>;
  onChange: (field: string, value: string) => void;
  error: string | null;
}) {
  const { secretFields, mode, onModeChange, values, onChange, error } = props;

  if (secretFields.length === 0) return null;
  const storing = mode === "store";

  return (
    <div className="space-y-3 rounded-lg border border-border/60 bg-muted/20 p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-1.5 text-sm font-medium">
            <KeyRound className="h-3.5 w-3.5 text-brand" /> Credentials
          </div>
          <p className="text-xs text-muted-foreground">
            {storing
              ? "Entered once, written straight to Vault. The connection stores only a reference."
              : "Paste references you already manage. Nothing is written to Vault."}
          </p>
        </div>
        <div className="flex shrink-0 rounded-md border border-border/60 bg-background p-0.5 text-xs">
          <button
            type="button"
            onClick={() => onModeChange("store")}
            className={cn(
              "rounded px-2 py-1",
              storing
                ? "bg-brand text-brand-foreground"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            Store for me
          </button>
          <button
            type="button"
            onClick={() => onModeChange("reference")}
            className={cn(
              "rounded px-2 py-1",
              !storing
                ? "bg-brand text-brand-foreground"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            Use a reference
          </button>
        </div>
      </div>

      <CredentialFields
        fields={secretFields}
        values={values}
        onChange={onChange}
        mode={mode}
      />

      {error ? (
        <p className="text-xs text-destructive">{error}</p>
      ) : (
        <CredentialModeHint mode={mode} />
      )}
    </div>
  );
}

/**
 * Per-connector field reference rendered under the config box.
 *
 * This is the "what needs to be stored" table: every field the manifest
 * declares, with its type and whether it's required / a secret. Gives
 * the user ground truth without leaving the wizard. Hidden when the
 * server shipped no schema (older manifest) — the generic placeholder
 * covers that case.
 */
function ConfigFieldReference({
  fields,
  configText,
  onConfigTextChange,
}: {
  fields: ConfigField[];
  configText: string;
  onConfigTextChange: (v: string) => void;
}) {
  if (!fields || fields.length === 0) return null;

  // Keys already in the JSON box, so we only offer what's missing.
  // Unparseable JSON means we can't insert without destroying whatever
  // the user is mid-way through typing, so we offer nothing instead.
  let present: Set<string> | null = null;
  try {
    present = new Set(
      Object.keys(JSON.parse(configText || "{}") as Record<string, unknown>),
    );
  } catch {
    present = null;
  }

  /**
   * Append a field to the config with its manifest default.
   *
   * Optional fields are deliberately absent from the template to keep the
   * starting point minimal, but that hides genuinely important ones —
   * `role_arn` on aws-s3 being the case in point, where its absence turns
   * into an AccessDenied at run time rather than anything the wizard
   * could say. This makes them one click away without cluttering the box.
   */
  function addField(f: ConfigField) {
    let parsed: Record<string, unknown>;
    try {
      parsed = JSON.parse(configText || "{}") as Record<string, unknown>;
    } catch {
      return;
    }
    parsed[f.name] = f.default ?? placeholderForType(f.type);
    onConfigTextChange(JSON.stringify(parsed, null, 2));
  }

  return (
    <div className="rounded-lg border border-border/60 bg-muted/20 p-3">
      <div className="mb-2 flex items-center gap-1.5 text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
        <Shield className="h-3 w-3 text-brand" /> Fields this connector expects
      </div>
      <ul className="space-y-1.5">
        {fields.map((f) => {
          // Secrets are owned by the Credentials section — their refs are
          // merged in at save time, so adding them here would collide.
          const addable = !f.secret && present !== null && !present.has(f.name);
          return (
            <li key={f.name} className="flex items-start gap-2 text-xs">
              <code className="rounded bg-background px-1 py-0.5 font-mono">
                {f.name}
              </code>
              <span className="text-muted-foreground">{f.type}</span>
              {f.secret ? (
                <Badge variant="secondary" className="text-[10px]">
                  <Lock className="mr-1 h-2.5 w-2.5" /> secret · vault://
                </Badge>
              ) : f.required ? (
                <Badge variant="secondary" className="text-[10px]">
                  required
                </Badge>
              ) : (
                <Badge variant="outline" className="text-[10px]">
                  optional
                </Badge>
              )}
              {addable && (
                <button
                  type="button"
                  onClick={() => addField(f)}
                  className="inline-flex shrink-0 items-center gap-0.5 rounded border border-brand/40 px-1 text-[10px] text-brand hover:bg-brand/10"
                >
                  <Plus className="h-2.5 w-2.5" /> add
                </button>
              )}
              {f.description && (
                <span className="min-w-0 flex-1 text-muted-foreground">
                  — {f.description}
                </span>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Step 3 — Confirm + save.
// ---------------------------------------------------------------------------

function Step3Save(props: {
  packageName: string;
  packageVersion: string;
  instanceName: string;
  tenantId: string;
  configText: string;
  credentialMode: CredentialMode;
  credentialFields: string[];
  saving: boolean;
  storing: boolean;
  saveError: ApiError | null;
  onBack: () => void;
  onSave: () => void;
}) {
  const {
    packageName,
    packageVersion,
    instanceName,
    tenantId,
    configText,
    credentialMode,
    credentialFields,
    saving,
    storing,
    saveError,
    onBack,
    onSave,
  } = props;

  return (
    <Card>
      <CardContent className="space-y-5 p-6">
        <div>
          <h2 className="font-display text-xl">Review &amp; save</h2>
          <p className="text-sm text-muted-foreground">
            The instance row is persisted on the control plane. Validate + discover run in the next step.
          </p>
        </div>

        <div className="rounded-lg border border-border/60 bg-muted/30 p-4 text-xs">
          <div className="grid grid-cols-2 gap-2">
            <div>
              <span className="text-muted-foreground">Tenant</span>
              <div className="font-mono">{tenantId}</div>
            </div>
            <div>
              <span className="text-muted-foreground">Name</span>
              <div className="font-mono">{instanceName}</div>
            </div>
            <div>
              <span className="text-muted-foreground">Package</span>
              <div className="font-mono">{packageName}</div>
            </div>
            <div>
              <span className="text-muted-foreground">Version</span>
              <div className="font-mono">{packageVersion}</div>
            </div>
          </div>
          <div className="mt-3">
            <span className="text-muted-foreground">Config</span>
            <pre className="mt-1 max-h-40 overflow-auto rounded bg-background p-2 font-mono text-[11px]">
              {configText || "{}"}
            </pre>
          </div>
          {credentialFields.length > 0 && (
            <div className="mt-3">
              <span className="text-muted-foreground">Credentials</span>
              <div className="mt-1 flex items-start gap-1.5 rounded bg-background p-2">
                <Lock className="mt-0.5 h-3 w-3 shrink-0 text-brand" />
                <span>
                  {credentialMode === "store" ? (
                    <>
                      <span className="font-mono">{credentialFields.join(", ")}</span>{" "}
                      will be written to Vault, and the resulting{" "}
                      <code>vault://</code> references merged into the config above.
                    </>
                  ) : (
                    <>
                      <span className="font-mono">{credentialFields.join(", ")}</span>{" "}
                      will be merged into the config above as existing{" "}
                      <code>vault://</code> references.
                    </>
                  )}
                </span>
              </div>
            </div>
          )}
        </div>

        {saveError && (
          <Alert variant="destructive">
            <AlertTriangle className="h-4 w-4" />
            <AlertTitle>Save failed</AlertTitle>
            <AlertDescription>{errorLine(saveError)}</AlertDescription>
          </Alert>
        )}

        <div className="flex justify-between pt-2">
          <Button variant="ghost" onClick={onBack} disabled={saving}>
            Back
          </Button>
          <Button
            onClick={onSave}
            disabled={saving}
            className="bg-brand text-brand-foreground hover:bg-brand/90"
          >
            {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
            {storing ? "Storing credentials…" : "Save connection"}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// Step 4 — Verify (validate + discover).
// ---------------------------------------------------------------------------

interface VerifyMutationLike {
  isPending: boolean;
  isSuccess: boolean;
  isError: boolean;
  data: Record<string, unknown> | undefined;
  error: ApiError | null;
  mutate: () => void;
}

function Step4Verify(props: {
  instanceId: string;
  instanceName: string;
  validate: VerifyMutationLike;
  discover: VerifyMutationLike;
  onDone: () => void;
}) {
  const { instanceId, instanceName, validate, discover, onDone } = props;

  return (
    <Card>
      <CardContent className="space-y-5 p-6">
        <div className="flex items-start gap-3">
          <CheckCircle2 className="mt-0.5 h-5 w-5 text-success" />
          <div>
            <h2 className="font-display text-xl">Saved</h2>
            <p className="text-sm text-muted-foreground">
              Instance{" "}
              <span className="font-mono">{instanceName}</span> is persisted (
              <span className="font-mono text-xs">{instanceId}</span>). Verifying it now.
            </p>
          </div>
        </div>

        <VerifyRow
          label="Validate config"
          description="Runs the connector's validate() hook via the runtime plane. No side effects."
          state={validate}
          onRetry={() => validate.mutate()}
        />

        <VerifyRow
          label="Discover catalog"
          description="Probes the target for its discoverable catalog (streams, tables, endpoints)."
          state={discover}
          onRetry={() => discover.mutate()}
          disabled={!validate.isSuccess}
          renderData={(data) => <DiscoveredAssets data={data} />}
        />

        <div className="flex flex-wrap items-center justify-between gap-2 pt-2">
          <div className="text-xs text-muted-foreground">
            You can run the connection now from the detail page, or come back later.
          </div>
          <div className="flex gap-2">
            <Button variant="outline" onClick={onDone}>
              Done
            </Button>
            <Button
              onClick={onDone}
              className="bg-brand text-brand-foreground hover:bg-brand/90"
            >
              Go to connections
            </Button>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}

function VerifyRow(props: {
  label: string;
  description: string;
  state: VerifyMutationLike;
  onRetry: () => void;
  disabled?: boolean;
  /**
   * Optional pretty-renderer for the mutation's success payload.
   * When provided we use it instead of the raw JSON dump. Falls
   * back to <pre> when omitted so all rows keep working.
   */
  renderData?: (data: Record<string, unknown>) => React.ReactNode;
}) {
  const { label, description, state, onRetry, disabled, renderData } = props;
  // A failed validate/discover where the runtime hook simply isn't wired
  // in this deployment (northbound-rest exposes no validate/discover
  // route → 404/405, or the plane is unconfigured → 501/503) is NOT a
  // real failure: the instance is already persisted and usable. Surface
  // it as a neutral "skipped" note rather than a red error so a
  // successful create never looks broken.
  const HOOK_UNAVAILABLE = new Set([404, 405, 501, 503]);
  const skipped =
    state.isError && !!state.error && HOOK_UNAVAILABLE.has(state.error.status);
  const status: "idle" | "running" | "ok" | "error" | "skipped" = state.isPending
    ? "running"
    : state.isSuccess
    ? "ok"
    : skipped
    ? "skipped"
    : state.isError
    ? "error"
    : "idle";

  return (
    <div className="rounded-lg border border-border/60 p-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 text-sm font-medium">
            {status === "running" && <Loader2 className="h-4 w-4 animate-spin" />}
            {status === "ok" && <CheckCircle2 className="h-4 w-4 text-success" />}
            {status === "skipped" && <Info className="h-4 w-4 text-muted-foreground" />}
            {status === "error" && <AlertTriangle className="h-4 w-4 text-destructive" />}
            {label}
          </div>
          <p className="mt-0.5 text-xs text-muted-foreground">{description}</p>
        </div>
        <Button
          size="sm"
          variant="ghost"
          onClick={onRetry}
          disabled={disabled || status === "running"}
        >
          {status === "idle" ? "Run" : "Retry"}
        </Button>
      </div>

      {status === "skipped" && (
        <Alert className="mt-3">
          <Info className="h-4 w-4" />
          <AlertTitle>Skipped — hook not available here</AlertTitle>
          <AlertDescription>
            This runtime hook isn't wired in this deployment, so it was
            skipped. Your connection is <strong>saved and usable</strong> —
            click <strong>Done</strong> and run it from the detail page or the
            Playground.
          </AlertDescription>
        </Alert>
      )}

      {status === "error" && state.error && (
        <Alert variant="destructive" className="mt-3">
          <AlertTriangle className="h-4 w-4" />
          <AlertTitle>{state.error.status === 503 ? "Runtime unavailable" : "Failed"}</AlertTitle>
          <AlertDescription>{errorLine(state.error)}</AlertDescription>
        </Alert>
      )}

      {status === "ok" && state.data && (
        <div className="mt-3">
          {renderData ? (
            renderData(state.data)
          ) : (
            <pre className="max-h-40 overflow-auto rounded bg-muted/40 p-2 font-mono text-[11px]">
              {JSON.stringify(state.data, null, 2)}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Preview panel (right rail).
// ---------------------------------------------------------------------------

function PreviewPanel(props: {
  packageName: string | null;
  packageVersion: string | null;
  instanceName: string;
  step: WizardStep;
}) {
  const { packageName, packageVersion, instanceName, step } = props;
  return (
    <aside className="h-fit space-y-3 lg:sticky lg:top-6">
      <div className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
        Preview
      </div>
      <Card className="overflow-hidden border-border/60">
        <div className="border-b border-border/60 bg-muted/30 px-4 py-2 text-[11px] uppercase tracking-wider text-muted-foreground">
          How it will appear
        </div>
        <div className="space-y-3 p-4">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-md border border-border/60 bg-brand-soft/50 text-brand">
              {packageName ? (
                <PackageIcon packageName={packageName} className="h-5 w-5" />
              ) : (
                <Globe className="h-5 w-5 opacity-40" />
              )}
            </div>
            <div className="min-w-0">
              <div className="truncate text-sm font-medium">
                {instanceName || packageName || "Untitled connection"}
              </div>
              <div className="truncate font-mono text-[11px] text-muted-foreground">
                {packageName ?? "—"}
                {packageVersion ? `@${packageVersion}` : ""}
              </div>
            </div>
          </div>
          <div className="grid grid-cols-2 gap-2 text-[11px]">
            <div className="rounded-md border border-border/60 bg-muted/20 p-2">
              <div className="text-muted-foreground">Package</div>
              <div className="font-medium">{packageName ?? "—"}</div>
            </div>
            <div className="rounded-md border border-border/60 bg-muted/20 p-2">
              <div className="text-muted-foreground">Version</div>
              <div className="font-medium">{packageVersion ?? "—"}</div>
            </div>
            <div className="rounded-md border border-border/60 bg-muted/20 p-2">
              <div className="text-muted-foreground">Step</div>
              <div className="font-medium">{STEPS.find((s) => s.n === step)?.label ?? "—"}</div>
            </div>
            <div className="rounded-md border border-border/60 bg-muted/20 p-2">
              <div className="text-muted-foreground">Status</div>
              <div className="flex items-center gap-1.5 font-medium">
                <span
                  className={cn(
                    "h-1.5 w-1.5 rounded-full",
                    step === 4 ? "bg-success" : "bg-muted-foreground/50",
                  )}
                />
                {step === 4 ? "Live" : "Pending"}
              </div>
            </div>
          </div>
          <div className="flex items-start gap-1.5 rounded-md border border-dashed border-border/70 p-2 text-[11px] text-muted-foreground">
            <Shield className="mt-0.5 h-3 w-3 shrink-0 text-brand" />
            <span>
              Config is persisted verbatim. Secrets referenced via <code>vault://</code>{" "}
              URIs are resolved by the runtime at call time.
            </span>
          </div>
        </div>
      </Card>

      <div className="rounded-lg border border-border/60 bg-brand-soft/30 p-3 text-[11px]">
        <div className="flex items-center gap-1.5 font-medium text-foreground">
          <Sparkles className="h-3 w-3 text-brand" /> Tip
        </div>
        <p className="mt-1 text-muted-foreground">
          One connection = one authenticated link. Reuse it across integrations and workflows.
        </p>
      </div>
    </aside>
  );
}

