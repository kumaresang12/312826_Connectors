/**
 * Route: /health — page 7.4 of the console (Batch C4).
 *
 * Wiring plan reference: docs/web-console/UI.md row 7.4 and Batch C4 plan
 * block ("C4.6"). The plan block explicitly notes that the
 * control plane exposes no aggregate `/v1/health` endpoint —
 * only per-service `/healthz` liveness probes. The best
 * available aggregate is `/v1/system/doctor`, which
 * `admin.system.tsx` (11.4, C2) already renders.
 *
 * Rather than skip the row (Option B in the C4.1 write-up) we
 * ship a thin operator-facing view here: same doctor payload,
 * different audience. Reasons for keeping both:
 *
 *   - `/admin/system` requires the Admin surface and lives
 *     under the Admin sidebar group. On-call responders don't
 *     usually have that surface open.
 *   - `/health` sits in Runtime alongside DLQ and Alerts, so
 *     it's where an on-call operator lands first when a page
 *     fires.
 *   - The two pages are one hook and one card different, so
 *     the maintenance cost is negligible.
 *
 * If a real aggregate `/v1/health` (per-component with build /
 * uptime / degradation reasons) ships later, this route is the
 * place to swap the hook and add richer widgets. The check
 * table itself would stay.
 */

import { createFileRoute, Link } from "@tanstack/react-router";
import {
  Activity,
  CheckCircle2,
  RefreshCw,
  Stethoscope,
  TriangleAlert,
  XCircle,
} from "lucide-react";

import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useDoctor } from "@/lib/api/hooks";
import type { DoctorCheck } from "@/lib/api/schemas";

export const Route = createFileRoute("/health")({
  head: () => ({
    meta: [
      { title: "Health · plumbr" },
      {
        name: "description",
        content:
          "Live control-plane health — the operator-facing view of `cf doctor`.",
      },
    ],
  }),
  component: HealthPage,
});

function statusPresentation(status: DoctorCheck["status"]) {
  switch (status) {
    case "ok":
      return {
        icon: CheckCircle2,
        badgeClass: "border-success/40 bg-success/10 text-success",
        label: "OK",
      };
    case "warn":
      return {
        icon: TriangleAlert,
        badgeClass: "border-warning/40 bg-warning/10 text-warning",
        label: "Warn",
      };
    case "fail":
      return {
        icon: XCircle,
        badgeClass: "border-destructive/40 bg-destructive/10 text-destructive",
        label: "Fail",
      };
  }
}

function StatusBadge({ status }: { status: DoctorCheck["status"] }) {
  const { icon: Icon, badgeClass, label } = statusPresentation(status);
  return (
    <Badge variant="outline" className={`gap-1 ${badgeClass}`}>
      <Icon className="h-3 w-3" />
      {label}
    </Badge>
  );
}

function HealthPage() {
  const doctorQ = useDoctor();

  return (
    <div className="mx-auto max-w-5xl space-y-6 p-6 lg:p-8">
      <PageHeader
        eyebrow="Runtime"
        title="Health"
        description={
          <span className="inline-flex items-center gap-1.5">
            <Activity className="h-3.5 w-3.5 text-brand" />
            Live rollup of the control-plane self-checks. Polls every
            30&nbsp;s. Deeper build metadata lives on{" "}
            <Link
              to="/admin/system"
              className="text-brand hover:underline"
            >
              /admin/system
            </Link>
            .
          </span>
        }
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={() => doctorQ.refetch()}
            disabled={doctorQ.isFetching}
          >
            <RefreshCw
              className={
                doctorQ.isFetching
                  ? "mr-2 h-4 w-4 animate-spin"
                  : "mr-2 h-4 w-4"
              }
            />
            Refresh
          </Button>
        }
      />

      <Card>
        <CardHeader>
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <Stethoscope className="h-4 w-4 text-brand" />
              <CardTitle>Control plane</CardTitle>
            </div>
            {doctorQ.data && <StatusBadge status={doctorQ.data.status} />}
          </div>
          <CardDescription>
            Reported by{" "}
            <code className="text-[11px]">GET /v1/system/doctor</code>.
            Overall is <em>fail</em> if any clause fails, <em>warn</em>{" "}
            if any is warn, else <em>ok</em>.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {doctorQ.isError ? (
            <Alert variant="destructive">
              <AlertTitle>Could not run doctor</AlertTitle>
              <AlertDescription>
                {doctorQ.error?.message ?? "Unknown error."}
              </AlertDescription>
            </Alert>
          ) : doctorQ.data ? (
            doctorQ.data.checks.length === 0 ? (
              <Alert>
                <AlertTitle>No clauses reported</AlertTitle>
                <AlertDescription>
                  The doctor endpoint returned zero checks. This usually
                  means the running control-plane build predates the
                  Phase-16 doctor clause library.
                </AlertDescription>
              </Alert>
            ) : (
              <ul className="divide-y divide-border rounded-md border">
                {doctorQ.data.checks.map((c) => (
                  <li
                    key={c.name}
                    className="flex flex-col gap-1 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
                  >
                    <div className="flex items-center gap-3">
                      <StatusBadge status={c.status} />
                      <span className="font-mono text-sm">{c.name}</span>
                    </div>
                    {c.detail && (
                      <span className="text-xs text-muted-foreground sm:max-w-[60%] sm:text-right">
                        {c.detail}
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            )
          ) : (
            <p className="text-sm text-muted-foreground">Running checks&hellip;</p>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
