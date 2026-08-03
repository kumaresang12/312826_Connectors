/**
 * Credential inputs for a connector's secret config fields.
 *
 * Shared by the create-connection wizard and the connection detail
 * page's "Update credentials" card so both get the same affordances —
 * including the two guards below, which exist because a masked input
 * hides exactly the mistake it invites.
 *
 * Guards:
 *   1. **Character count.** A masked field gives no feedback that a
 *      paste landed short. Showing the length lets you catch a 20-char
 *      value in a field that wants 40 without unmasking it.
 *   2. **Duplicate detection.** Pasting the same value into two secret
 *      fields (e.g. an AWS access key id into both `access_key_id` and
 *      `secret_access_key`) is invisible when masked, and surfaces later
 *      as an opaque upstream auth error like `SignatureDoesNotMatch`.
 *      We surface it at the point of entry instead.
 */

import { Eye, EyeOff, Lock, TriangleAlert } from "lucide-react";
import { useState } from "react";

import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { ConfigField } from "@/lib/api/schemas";
import { cn } from "@/lib/utils";

/** How a secret config field's value is sourced. */
export type CredentialMode = "store" | "reference";

/**
 * The `vault://` URI the control plane mints for one field.
 *
 * Mirrors `routers/secret_material.py::secret_path` + `build_ref`. Kept
 * here so the wizard, the detail page, and the "use an existing
 * reference" path all agree on the canonical layout.
 */
export function canonicalVaultRef(
  tenantId: string,
  connector: string,
  connection: string,
  field: string,
): string {
  const conn = connection || "<connection>";
  return `vault://secret/data/tenants/${tenantId}/connectors/${connector}/${conn}#${field}`;
}

/**
 * Field names that were given the same value, grouped.
 *
 * Exported so callers can decide how loud to be about it (the wizard
 * warns and still lets you through — some connectors legitimately reuse
 * a value — but it's nearly always a paste error).
 */
export function duplicateValueGroups(
  values: Record<string, string>,
): string[][] {
  const byValue = new Map<string, string[]>();
  for (const [field, raw] of Object.entries(values)) {
    const value = raw.trim();
    if (value === "") continue;
    byValue.set(value, [...(byValue.get(value) ?? []), field]);
  }
  return [...byValue.values()].filter((fields) => fields.length > 1);
}

export function CredentialFields(props: {
  /** Secret fields from the connector's manifest. */
  fields: ConfigField[];
  values: Record<string, string>;
  onChange: (field: string, value: string) => void;
  mode?: CredentialMode;
  /** Disambiguates DOM ids when two instances share a page. */
  idPrefix?: string;
  disabled?: boolean;
}) {
  const {
    fields,
    values,
    onChange,
    mode = "store",
    idPrefix = "secret",
    disabled = false,
  } = props;
  const [revealed, setRevealed] = useState<Record<string, boolean>>({});

  if (fields.length === 0) return null;
  const storing = mode === "store";
  const duplicates = duplicateValueGroups(values);

  return (
    <div className="space-y-3">
      {fields.map((f) => {
        const value = values[f.name] ?? "";
        // Reference URIs aren't secret, so they're never masked.
        const show = !storing || revealed[f.name] === true;
        const duplicated = duplicates.some((group) => group.includes(f.name));
        return (
          <div key={f.name} className="space-y-1.5">
            <div className="flex items-baseline justify-between gap-2">
              <Label htmlFor={`${idPrefix}-${f.name}`} className="text-xs">
                <code className="font-mono">{f.name}</code>
                {!f.required && (
                  <span className="ml-1.5 text-muted-foreground">(optional)</span>
                )}
              </Label>
              {value !== "" && (
                <span className="text-[11px] tabular-nums text-muted-foreground">
                  {value.length} characters
                </span>
              )}
            </div>
            <div className="relative">
              <Input
                id={`${idPrefix}-${f.name}`}
                type={show ? "text" : "password"}
                value={value}
                onChange={(e) => onChange(f.name, e.target.value)}
                autoComplete="off"
                spellCheck={false}
                disabled={disabled}
                className={cn(
                  "pr-9",
                  !storing && "font-mono text-xs",
                  duplicated && "border-warning",
                )}
                placeholder={
                  storing ? "Paste the credential" : "vault://secret/data/…#field"
                }
              />
              {storing && (
                <button
                  type="button"
                  aria-label={show ? `Hide ${f.name}` : `Show ${f.name}`}
                  onClick={() =>
                    setRevealed((prev) => ({ ...prev, [f.name]: !prev[f.name] }))
                  }
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                >
                  {show ? (
                    <EyeOff className="h-3.5 w-3.5" />
                  ) : (
                    <Eye className="h-3.5 w-3.5" />
                  )}
                </button>
              )}
            </div>
            {f.description && (
              <p className="text-[11px] text-muted-foreground">{f.description}</p>
            )}
          </div>
        );
      })}

      {duplicates.length > 0 && (
        <div className="flex items-start gap-1.5 rounded-md border border-warning/40 bg-warning/10 p-2 text-[11px] text-foreground">
          <TriangleAlert className="mt-0.5 h-3 w-3 shrink-0 text-warning" />
          <span>
            {duplicates.map((group) => group.join(" and ")).join("; ")}{" "}
            {duplicates.length === 1 && duplicates[0].length === 2
              ? "have the same value."
              : "have identical values."}{" "}
            That&apos;s usually a paste error, and it surfaces later as an
            upstream authentication failure.
          </span>
        </div>
      )}
    </div>
  );
}

/** Shared footnote explaining where a stored credential ends up. */
export function CredentialModeHint({ mode }: { mode: CredentialMode }) {
  return (
    <p className="flex items-start gap-1.5 text-[11px] text-muted-foreground">
      <Lock className="mt-0.5 h-3 w-3 shrink-0 text-brand" />
      {mode === "store"
        ? "Sent once over your authenticated session and stored in Vault under this tenant. The control plane keeps the reference, never the value."
        : "Each value must be a vault:// URI. The runtime resolves it per run."}
    </p>
  );
}
