/**
 * Route: /schedules — page 3.6 of the console (Batch C7.1).
 *
 * Wiring plan reference: docs/web-console/UI.md row 3.6 ("Schedule editor —
 * BLOCKED-5.5, tab on 2.5, `useConnectorSchedule`,
 * `useSetConnectorSchedule`, needs `GET/PUT /v1/connectors/{id}/schedule`,
 * P4") and docs/web-console/UI.md Batch C7 plan block.
 *
 * Why a standalone route instead of a tab on 2.5?
 * -----------------------------------------------
 * The row calls out "tab on 2.5" but `connections_.$id.tsx` is a
 * 1100-line detail page that today has no Tabs primitive; wedging
 * one in for a blocked stub is out of scope for C7.1. Shipping a
 * standalone `schedules.tsx` overview instead has two virtues:
 *
 *   1. The operator sees every schedule in one place — the natural
 *      cross-instance view that a per-detail tab can never give.
 *   2. When `GET/PUT /v1/connectors/{id}/schedule` lands (Phase 5.5),
 *      the same page turns green with zero UI churn.
 *
 * Backend status
 * --------------
 * The endpoint is BLOCKED-5.5. The read hook will error with `404`
 * (route missing) or `503 upstream_not_configured` (proxy row not
 * filled in). We detect either case and render a friendly banner
 * rather than a red error card.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
  AlertTriangle,
  Calendar,
  CalendarClock,
  Info,
  Pencil,
  RefreshCw,
} from "lucide-react";
import { useMemo, useState } from "react";

import { PageHeader } from "@/components/page-header";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import {
  useConnectorInstances,
  useConnectorSchedule,
  useSetConnectorSchedule,
} from "@/lib/api/hooks";
import type { ConnectorInstance } from "@/lib/api/schemas";
import type { ApiError } from "@/lib/api/client";

export const Route = createFileRoute("/schedules")({
  head: () => ({
    meta: [
      { title: "Schedules \u00b7 plumbr" },
      {
        name: "description",
        content:
          "Configure cron or interval schedules per connector instance. Endpoint deployment lands in Phase 5.5.",
      },
    ],
  }),
  component: SchedulesPage,
});


// ---------------------------------------------------------------------------
// Blocked-backend detection
// ---------------------------------------------------------------------------
//
// Matches the pattern established by traces.tsx / alerts.tsx: a 503
// with a stable ProblemDetail code, or a 404 for a route the gateway
// simply hasn't mounted yet.

function isEndpointMissing(err: ApiError | null | undefined): boolean {
  if (!err) return false;
  if (err.status === 404) return true;
  if (err.status === 503 && err.code === "upstream_not_configured") return true;
  return false;
}

function SchedulesPage() {
  const instancesQ = useConnectorInstances();

  return (
    <TooltipProvider delayDuration={200}>
      <div className="mx-auto max-w-7xl space-y-6 p-6 lg:p-8">
        <PageHeader
          eyebrow="Runtime"
          title="Schedules"
          description="Cron and interval schedules for connector runs. Endpoint lands in Phase 5.5; this page previews the layout and lights up the moment the backend is mounted."
          actions={
            <Button
              variant="outline"
              size="sm"
              onClick={() => instancesQ.refetch()}
              disabled={instancesQ.isFetching}
            >
              <RefreshCw
                className={
                  instancesQ.isFetching
                    ? "mr-1.5 h-3.5 w-3.5 animate-spin"
                    : "mr-1.5 h-3.5 w-3.5"
                }
              />
              Refresh
            </Button>
          }
        />

        <BlockedBanner />

        {instancesQ.isError ? (
          <Alert variant="destructive">
            <AlertTriangle className="h-4 w-4" />
            <AlertTitle>Could not load connector instances</AlertTitle>
            <AlertDescription>{instancesQ.error?.message}</AlertDescription>
          </Alert>
        ) : (
          <Card className="overflow-hidden">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Instance</TableHead>
                  <TableHead>Type</TableHead>
                  <TableHead>Current schedule</TableHead>
                  <TableHead>Next run</TableHead>
                  <TableHead className="w-[7rem] text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {instancesQ.isLoading ? (
                  <TableRow>
                    <TableCell colSpan={5} className="text-muted-foreground">
                      Loading…
                    </TableCell>
                  </TableRow>
                ) : (instancesQ.data?.length ?? 0) === 0 ? (
                  <TableRow>
                    <TableCell colSpan={5} className="text-muted-foreground">
                      No connector instances found. Create one from
                      Connections first, then come back here.
                    </TableCell>
                  </TableRow>
                ) : (
                  instancesQ.data!.map((inst) => (
                    <ScheduleRow key={inst.id} instance={inst} />
                  ))
                )}
              </TableBody>
            </Table>
          </Card>
        )}
      </div>
    </TooltipProvider>
  );
}


// ---------------------------------------------------------------------------
// Blocked banner
// ---------------------------------------------------------------------------

function BlockedBanner() {
  return (
    <Alert>
      <Info className="h-4 w-4" />
      <AlertTitle>Endpoint not deployed yet</AlertTitle>
      <AlertDescription className="space-y-1">
        <p>
          The scheduler endpoint (<span className="font-mono">
            GET/PUT /v1/connectors/{"{id}"}/schedule
          </span>
          ) lands in Phase 5.5. Rows below render for shape, but the
          "Edit schedule" action stays disabled until the gateway
          mounts the route.
        </p>
        <p className="text-xs text-muted-foreground">
          Tracked in{" "}
          <span className="font-mono">docs/planning/phased_implementation.md</span>{" "}
          Phase 5.5 backlog &middot; row 3.6.
        </p>
      </AlertDescription>
    </Alert>
  );
}

// ---------------------------------------------------------------------------
// One row + its lazy schedule fetch
// ---------------------------------------------------------------------------

function ScheduleRow({ instance }: { instance: ConnectorInstance }) {
  const scheduleQ = useConnectorSchedule(instance.id);
  const [open, setOpen] = useState(false);

  const missing = isEndpointMissing(scheduleQ.error);
  const sched = scheduleQ.data;

  return (
    <TableRow>
      <TableCell className="font-medium">
        {instance.display_name || instance.name || instance.id}
      </TableCell>
      <TableCell className="text-muted-foreground">
        {instance.package_name ?? "\u2014"}
      </TableCell>
      <TableCell>
        {scheduleQ.isLoading ? (
          <span className="text-muted-foreground">Loading&hellip;</span>
        ) : missing ? (
          <Badge variant="secondary" className="gap-1">
            <CalendarClock className="h-3 w-3" />
            Pending backend
          </Badge>
        ) : sched?.enabled ? (
          <span className="font-mono text-xs">
            {sched.cron
              ? sched.cron
              : sched.interval_seconds
                ? `every ${sched.interval_seconds}s`
                : "\u2014"}
          </span>
        ) : (
          <Badge variant="outline">Disabled</Badge>
        )}
      </TableCell>
      <TableCell className="text-muted-foreground">
        {sched?.next_run_at
          ? new Date(sched.next_run_at).toLocaleString()
          : "\u2014"}
      </TableCell>
      <TableCell className="text-right">
        <Tooltip>
          <TooltipTrigger asChild>
            <span>
              <Button
                variant="outline"
                size="sm"
                onClick={() => setOpen(true)}
                disabled={missing}
                aria-disabled={missing}
              >
                <Pencil className="mr-1.5 h-3.5 w-3.5" />
                Edit
              </Button>
            </span>
          </TooltipTrigger>
          {missing ? (
            <TooltipContent>
              Endpoint not deployed yet &mdash; Phase 5.5.
            </TooltipContent>
          ) : null}
        </Tooltip>

        {open ? (
          <EditScheduleDialog
            instance={instance}
            open={open}
            onOpenChange={setOpen}
          />
        ) : null}
      </TableCell>
    </TableRow>
  );
}


// ---------------------------------------------------------------------------
// Edit dialog — client-side XOR validation on cron / interval.
// ---------------------------------------------------------------------------

function EditScheduleDialog({
  instance,
  open,
  onOpenChange,
}: {
  instance: ConnectorInstance;
  open: boolean;
  onOpenChange: (next: boolean) => void;
}) {
  const scheduleQ = useConnectorSchedule(instance.id);
  const setScheduleM = useSetConnectorSchedule(instance.id);

  const [mode, setMode] = useState<"cron" | "interval">(
    scheduleQ.data?.cron ? "cron" : "interval",
  );
  const [cron, setCron] = useState(scheduleQ.data?.cron ?? "");
  const [intervalSec, setIntervalSec] = useState(
    String(scheduleQ.data?.interval_seconds ?? 300),
  );
  const [enabled, setEnabled] = useState<boolean>(
    scheduleQ.data?.enabled ?? true,
  );

  const missing = isEndpointMissing(scheduleQ.error);

  const validationError = useMemo(() => {
    if (mode === "cron") {
      if (cron.trim().length === 0) return "Cron expression is required.";
      if (cron.length > 120) return "Cron expression is too long.";
      return null;
    }
    const n = Number(intervalSec);
    if (!Number.isFinite(n) || !Number.isInteger(n) || n < 1) {
      return "Interval must be a positive integer number of seconds.";
    }
    if (n > 86_400 * 30) {
      return "Interval must be at most 30 days (2,592,000 s).";
    }
    return null;
  }, [mode, cron, intervalSec]);

  const canSubmit =
    !missing && validationError === null && !setScheduleM.isPending;

  const onSubmit = () => {
    if (!canSubmit) return;
    setScheduleM.mutate(
      {
        enabled,
        cron: mode === "cron" ? cron.trim() : null,
        interval_seconds: mode === "interval" ? Number(intervalSec) : null,
      },
      { onSuccess: () => onOpenChange(false) },
    );
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>
            Schedule &middot;{" "}
            {instance.display_name || instance.name || instance.id}
          </DialogTitle>
          <DialogDescription>
            Cron and interval are mutually exclusive. The server enforces this
            too.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          <div className="flex items-center gap-2">
            <Calendar className="h-4 w-4 text-muted-foreground" />
            <Label htmlFor="sched-mode">Trigger</Label>
            <Select
              value={mode}
              onValueChange={(v) => setMode(v as "cron" | "interval")}
            >
              <SelectTrigger id="sched-mode" className="h-8 w-40">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="cron">Cron</SelectItem>
                <SelectItem value="interval">Interval</SelectItem>
              </SelectContent>
            </Select>
          </div>

          {mode === "cron" ? (
            <div className="space-y-1">
              <Label htmlFor="sched-cron">Cron expression</Label>
              <Input
                id="sched-cron"
                placeholder="0 */6 * * *"
                value={cron}
                onChange={(e) => setCron(e.target.value)}
                className="font-mono"
                maxLength={120}
              />
            </div>
          ) : (
            <div className="space-y-1">
              <Label htmlFor="sched-int">Interval (seconds)</Label>
              <Input
                id="sched-int"
                type="number"
                inputMode="numeric"
                min={1}
                max={86_400 * 30}
                value={intervalSec}
                onChange={(e) => setIntervalSec(e.target.value)}
              />
            </div>
          )}

          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
            />
            <span>Enabled</span>
          </label>

          {validationError ? (
            <p className="text-xs text-destructive">{validationError}</p>
          ) : null}

          {setScheduleM.isError ? (
            <Alert variant="destructive">
              <AlertTriangle className="h-4 w-4" />
              <AlertTitle>Could not update schedule</AlertTitle>
              <AlertDescription>
                {setScheduleM.error?.message}
              </AlertDescription>
            </Alert>
          ) : null}
        </div>

        <DialogFooter>
          <DialogClose asChild>
            <Button variant="outline">Cancel</Button>
          </DialogClose>
          <Button onClick={onSubmit} disabled={!canSubmit}>
            {setScheduleM.isPending ? "Saving\u2026" : "Save schedule"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
