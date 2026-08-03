/**
 * A small form rendered from a JSON Schema — Pipeline plane P6.
 *
 * Sink types arrive from `GET /v1/sinks/types` carrying a `config_schema`
 * (connector-sink.md §3.1). Rendering that schema, rather than hard-coding a
 * field list per sink, is what lets a sink added server-side become
 * configurable in the console without a frontend change.
 *
 * Deliberately narrow: it handles the flat `{type: object, properties, required}`
 * shape the registry actually emits — string, boolean, integer/number, and
 * object (as raw JSON). Anything else falls back to a JSON textarea rather
 * than pretending. It is not, and should not grow into, a general JSON Schema
 * form library; a sink whose config needs more than this is a sign the sink
 * wants its own inspector panel.
 */

import { useMemo, useState } from "react";

import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";

type Json = Record<string, unknown>;

interface FieldSpec {
  name: string;
  type: string;
  description?: string;
  required: boolean;
  minimum?: number;
  maximum?: number;
  fallback?: unknown;
}

/** Read the flat field list out of a JSON Schema object. */
export function schemaFields(schema: Json | undefined): FieldSpec[] {
  const properties = (schema?.properties ?? {}) as Record<string, Json>;
  const required = new Set(
    Array.isArray(schema?.required) ? (schema.required as string[]) : [],
  );
  return Object.entries(properties).map(([name, spec]) => ({
    name,
    type: typeof spec.type === "string" ? spec.type : "string",
    description:
      typeof spec.description === "string" ? spec.description : undefined,
    required: required.has(name),
    minimum: typeof spec.minimum === "number" ? spec.minimum : undefined,
    maximum: typeof spec.maximum === "number" ? spec.maximum : undefined,
    fallback: spec.default,
  }));
}

/**
 * Names of required fields that are missing or blank.
 *
 * Surfaced next to the Save button so an operator sees what a sink still needs
 * before the server rejects the pipeline — the same check, one round-trip
 * earlier.
 */
export function missingRequired(
  schema: Json | undefined,
  value: Json,
): string[] {
  return schemaFields(schema)
    .filter((f) => f.required)
    .filter((f) => {
      const v = value[f.name];
      return v === undefined || v === null || v === "";
    })
    .map((f) => f.name);
}

export interface SchemaFormProps {
  schema: Json | undefined;
  value: Json;
  onChange: (next: Json) => void;
  /**
   * Fields the server stores in Vault. Rendered with a hint that the value
   * becomes a `vault://` reference rather than being saved on the pipeline.
   */
  secretFields?: string[];
  /** Rendered when the schema has no properties at all. */
  emptyNote?: string;
}

export function SchemaForm({
  schema,
  value,
  onChange,
  secretFields = [],
  emptyNote = "This sink needs no configuration.",
}: SchemaFormProps) {
  const fields = useMemo(() => schemaFields(schema), [schema]);
  const secrets = new Set(secretFields);

  if (fields.length === 0) {
    return <p className="text-sm text-muted-foreground">{emptyNote}</p>;
  }

  const set = (name: string, next: unknown) => {
    const draft = { ...value };
    if (next === "" || next === undefined) delete draft[name];
    else draft[name] = next;
    onChange(draft);
  };

  return (
    <div className="space-y-4">
      {fields.map((field) => (
        <Field
          key={field.name}
          field={field}
          value={value[field.name]}
          secret={secrets.has(field.name)}
          onChange={(next) => set(field.name, next)}
        />
      ))}
    </div>
  );
}

function Field({
  field,
  value,
  secret,
  onChange,
}: {
  field: FieldSpec;
  value: unknown;
  secret: boolean;
  onChange: (next: unknown) => void;
}) {
  const id = `cfg-${field.name}`;
  const hint = field.description ?? (secret ? "Stored in Vault." : undefined);

  return (
    <div className="space-y-1.5">
      <Label htmlFor={id} className="text-xs font-medium">
        {field.name}
        {field.required && <span className="ml-1 text-destructive">*</span>}
      </Label>

      {field.type === "boolean" ? (
        <BooleanField
          id={id}
          checked={Boolean(value ?? field.fallback ?? false)}
          onChange={onChange}
        />
      ) : field.type === "object" ? (
        <JsonField id={id} value={value} onChange={onChange} />
      ) : field.type === "integer" || field.type === "number" ? (
        <Input
          id={id}
          type="number"
          min={field.minimum}
          max={field.maximum}
          value={typeof value === "number" ? value : ""}
          onChange={(e) =>
            onChange(e.target.value === "" ? undefined : Number(e.target.value))
          }
          placeholder={
            field.fallback === undefined ? "" : String(field.fallback)
          }
        />
      ) : (
        <Input
          id={id}
          value={typeof value === "string" ? value : ""}
          onChange={(e) => onChange(e.target.value)}
          placeholder={
            field.fallback === undefined ? "" : String(field.fallback)
          }
        />
      )}

      {hint && <p className="text-[11px] text-muted-foreground">{hint}</p>}
    </div>
  );
}

function BooleanField({
  id,
  checked,
  onChange,
}: {
  id: string;
  checked: boolean;
  onChange: (next: unknown) => void;
}) {
  return (
    <div className="flex items-center gap-2">
      <Switch id={id} checked={checked} onCheckedChange={onChange} />
      <span className="text-xs text-muted-foreground">
        {checked ? "enabled" : "disabled"}
      </span>
    </div>
  );
}

function JsonField({
  id,
  value,
  onChange,
}: {
  id: string;
  value: unknown;
  onChange: (next: unknown) => void;
}) {
  return (
    <JsonTextarea
      id={id}
      initial={value === undefined ? "" : JSON.stringify(value, null, 2)}
      onValid={onChange}
      placeholder={'{\n  "short_description": "{{title}}"\n}'}
    />
  );
}

/**
 * A JSON editor that owns its text.
 *
 * `initial` seeds the first render only. It has to work this way: if the
 * textarea mirrored the parsed value, then every keystroke would round-trip
 * through `JSON.parse` → parent state → `JSON.stringify` and come back
 * reformatted, moving the caret out from under the operator. Callers that need
 * to load a different value (the inspector switching nodes) pass a `key` so
 * React remounts this with fresh text.
 *
 * Unparseable text is kept and reported rather than discarded — a mapping that
 * vanished because a brace was missing is the worst outcome for a
 * `connection.write` sink.
 */
export function JsonTextarea({
  id,
  initial,
  onValid,
  placeholder,
  rows = 5,
}: {
  id?: string;
  initial: string;
  onValid: (parsed: unknown) => void;
  placeholder?: string;
  rows?: number;
}) {
  const [draft, setDraft] = useState(initial);
  const [error, setError] = useState<string | null>(null);

  return (
    <div className="space-y-1">
      <Textarea
        id={id}
        rows={rows}
        value={draft}
        placeholder={placeholder}
        className="font-mono text-xs"
        onChange={(e) => {
          const next = e.target.value;
          setDraft(next);
          if (next.trim() === "") {
            setError(null);
            onValid(undefined);
            return;
          }
          try {
            onValid(JSON.parse(next));
            setError(null);
          } catch (cause) {
            setError(cause instanceof Error ? cause.message : "invalid JSON");
          }
        }}
      />
      {error && <p className="text-[11px] text-destructive">{error}</p>}
    </div>
  );
}
