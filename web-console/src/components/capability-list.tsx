/**
 * Capability table shared by the connector detail (2.2) and connection
 * detail (2.5) pages.
 *
 * Capabilities are projected from the per-version manifest onto
 * `GET /v1/packages/{name}/versions`, so both pages already hold this
 * data via `useConnectorVersions` — no extra round-trip.
 *
 * The column that earns its place is **Direction**. A connector's
 * capabilities are not all the same shape: most are the platform calling
 * the vendor, but a `webhook` capability is the vendor pushing to us, and
 * that difference decides whether a connection alone is enough to make it
 * work (see the inbound note below).
 */

import { ArrowDownLeft, ArrowUpRight } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import type { Capability } from "@/lib/api/schemas";
import { cn } from "@/lib/utils";

export type CapabilityDirection = "inbound" | "outbound";

/**
 * Which way data moves for a capability.
 *
 * `cf_core.CapabilityMode.WEBHOOK` is defined as "push from the target;
 * runtime hosts an inbound edge", and `Classification.EVENT` as "inbound;
 * no gate". Either marks a capability the platform does not initiate.
 * Every other mode — `request_response`, `batch`, `stream` — is a pull we
 * drive, so outbound is the safe default for an unrecognised mode.
 */
export function capabilityDirection(cap: Capability): CapabilityDirection {
  return cap.mode === "webhook" || cap.classification === "event"
    ? "inbound"
    : "outbound";
}

export function hasInboundCapability(caps: readonly Capability[]): boolean {
  return caps.some((c) => capabilityDirection(c) === "inbound");
}

function DirectionBadge({ direction }: { direction: CapabilityDirection }) {
  const inbound = direction === "inbound";
  return (
    <Badge
      variant="outline"
      className={cn(
        "gap-1 font-medium",
        inbound
          ? "border-brand/40 text-brand"
          : "border-border/60 text-muted-foreground",
      )}
    >
      {inbound ? (
        <ArrowDownLeft className="h-3 w-3" />
      ) : (
        <ArrowUpRight className="h-3 w-3" />
      )}
      {inbound ? "Inbound" : "Outbound"}
    </Badge>
  );
}

export function CapabilityList({
  capabilities,
  emptyHint,
}: {
  capabilities: readonly Capability[];
  emptyHint?: string;
}) {
  if (capabilities.length === 0) {
    return (
      <div className="rounded-md border border-dashed border-border/60 py-6 text-center text-sm text-muted-foreground">
        {emptyHint ??
          "This version publishes no capabilities. Older servers omit them from the manifest projection."}
      </div>
    );
  }

  return (
    <div className="overflow-hidden rounded-md border border-border/60">
      <table className="w-full text-sm">
        <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
          <tr>
            <th className="px-4 py-2 text-left font-medium">Capability</th>
            <th className="px-4 py-2 text-left font-medium">Direction</th>
            <th className="px-4 py-2 text-left font-medium">Mode</th>
          </tr>
        </thead>
        <tbody>
          {capabilities.map((cap) => (
            <tr key={cap.name} className="border-t border-border/60 align-top">
              <td className="px-4 py-2">
                <code className="font-mono text-xs">{cap.name}</code>
                {cap.display_name ? (
                  <div className="text-xs text-muted-foreground">
                    {cap.display_name}
                  </div>
                ) : null}
              </td>
              <td className="px-4 py-2">
                <DirectionBadge direction={capabilityDirection(cap)} />
              </td>
              <td className="px-4 py-2">
                <code className="font-mono text-xs text-muted-foreground">
                  {cap.mode || "—"}
                </code>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/**
 * Shown wherever inbound capabilities are listed.
 *
 * A connection is necessary but not sufficient for an inbound capability:
 * the vendor has to be configured to push, and something has to be
 * running to receive. Without this note the table implies the console
 * alone can turn the lane on.
 */
export function InboundCapabilityNote() {
  return (
    <p className="text-xs text-muted-foreground">
      Inbound capabilities are pushed to the platform, so they are not triggered
      from here. Beyond this connection they need the vendor configured to emit
      events and a running intake process — see{" "}
      <code className="font-mono">docs/connectors/servicenow-event-intake-design.md</code>.
    </p>
  );
}
