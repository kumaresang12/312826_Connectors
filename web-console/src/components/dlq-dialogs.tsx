/**
 * DLQ confirm dialogs — Batch C3.3.
 *
 * Both are destructive: replay re-emits a poisoned envelope onto
 * the runtime bus (may re-fail if the underlying bug is not
 * fixed); discard permanently marks the entry as unactionable.
 * Neither should be a single-click affordance, and both are used
 * from `dlq.tsx` (list rows) AND `dlq_.$id.tsx` (detail page) —
 * so they live in a shared component rather than being duplicated
 * per route.
 *
 * Dialog choice: Radix `AlertDialog` (destructive-confirm
 * primitive), same as the teardown dialog on `connections_.$id.tsx`.
 * A modal that traps focus is deliberately preferred over a
 * dropdown / inline toggle so a stray keypress can't confirm.
 *
 * Contract with the caller:
 *  - Caller owns the mutation object (so tanstack cache
 *    invalidations already registered on the mutation continue
 *    to run). We just render the button that opens the dialog
 *    and drive `.mutate` from the `Confirm` action.
 *  - Caller supplies the DLQEntry so we can echo the connector /
 *    id / error type back to the operator (a bare id is easy to
 *    misclick).
 *  - `onDone` fires after a successful mutation so a detail page
 *    can e.g. navigate back to the list; list rows don't need it.
 */

import { useState } from "react";
import type { UseMutationResult } from "@tanstack/react-query";
import { RotateCw, Trash2 } from "lucide-react";

import type { ApiError } from "@/lib/api/client";
import type { DLQEntry, ReplayOutcome } from "@/lib/api/schemas";
import { Alert, AlertDescription } from "@/components/ui/alert";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { toast } from "sonner";

/** Small helper so callers don't repeat `err.detail ?? err.message`. */
function errorLine(err: ApiError | null): string {
  if (!err) return "";
  return err.detail ?? err.message;
}

function extractErrorType(e: DLQEntry): string {
  const result = e.result as Record<string, unknown>;
  const t = result?.["error_type"] ?? result?.["type"] ?? result?.["reason"];
  return typeof t === "string" && t.length > 0 ? t : "UnknownError";
}

// ---------------------------------------------------------------------------
// Replay
// ---------------------------------------------------------------------------

export interface ReplayDialogProps {
  entry: DLQEntry;
  mutation: UseMutationResult<ReplayOutcome, ApiError, { id: string }>;
  /** Rendered as the button that opens the dialog. */
  trigger?: React.ReactNode;
  /** Fired after a successful replay. */
  onDone?: (out: ReplayOutcome) => void;
  size?: "sm" | "default";
}

export function ReplayDialog({
  entry,
  mutation,
  trigger,
  onDone,
  size = "sm",
}: ReplayDialogProps) {
  const [open, setOpen] = useState(false);

  function onOpenChange(next: boolean) {
    if (!next) mutation.reset();
    setOpen(next);
  }

  const onConfirm = () => {
    mutation.mutate(
      { id: entry.id },
      {
        onSuccess: (data) => {
          toast.success(`Replay queued for ${entry.id}`, {
            description: `New run id ${data.replay_run_id} will appear on /runs shortly.`,
          });
          setOpen(false);
          onDone?.(data);
        },
        // Errors stay in-dialog (see below) so the operator can retry
        // without losing context.
      },
    );
  };

  const busy = mutation.isPending;

  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      {trigger ? (
        <span onClick={() => setOpen(true)}>{trigger}</span>
      ) : (
        <Button
          type="button"
          size={size}
          className="bg-brand hover:bg-brand/90 text-brand-foreground"
          onClick={() => setOpen(true)}
        >
          <RotateCw className="mr-1.5 h-3.5 w-3.5" /> Replay
        </Button>
      )}

      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Replay this DLQ entry?</AlertDialogTitle>
          <AlertDialogDescription asChild>
            <div className="space-y-2 text-sm text-muted-foreground">
              <p>
                This will re-emit the parked envelope onto the runtime
                bus with a fresh run id. Use this only after you have
                addressed the underlying failure — otherwise the
                record will fail again and land back in the DLQ.
              </p>
              <p>
                Entry:{" "}
                <code className="font-mono text-xs text-foreground">
                  {entry.id}
                </code>{" "}
                on{" "}
                <span className="font-medium text-foreground">
                  {entry.connector}
                </span>{" "}
                / {entry.capability}. Terminal error:{" "}
                <span className="font-medium text-foreground">
                  {extractErrorType(entry)}
                </span>
                .
              </p>
            </div>
          </AlertDialogDescription>
        </AlertDialogHeader>

        {mutation.isError ? (
          <Alert variant="destructive">
            <AlertDescription className="text-xs">
              {errorLine(mutation.error)}
            </AlertDescription>
          </Alert>
        ) : null}

        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy}>Cancel</AlertDialogCancel>
          <AlertDialogAction
            className="bg-brand hover:bg-brand/90 text-brand-foreground"
            onClick={(e) => {
              e.preventDefault();
              onConfirm();
            }}
            disabled={busy}
          >
            {busy ? "Replaying…" : "Replay"}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

// ---------------------------------------------------------------------------
// Discard
// ---------------------------------------------------------------------------

export interface DiscardDialogProps {
  entry: DLQEntry;
  mutation: UseMutationResult<
    DLQEntry,
    ApiError,
    { id: string; reason?: string }
  >;
  trigger?: React.ReactNode;
  onDone?: (out: DLQEntry) => void;
  size?: "sm" | "default";
}

export function DiscardDialog({
  entry,
  mutation,
  trigger,
  onDone,
  size = "sm",
}: DiscardDialogProps) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");

  function onOpenChange(next: boolean) {
    if (!next) {
      mutation.reset();
      setReason("");
    }
    setOpen(next);
  }

  const trimmed = reason.trim();
  const canConfirm = trimmed.length > 0 && !mutation.isPending;

  const onConfirm = () => {
    if (!canConfirm) return;
    mutation.mutate(
      { id: entry.id, reason: trimmed },
      {
        onSuccess: (data) => {
          // Toast styling mirrors the pre-C3.3 route-local handler so
          // operators keep the same visual signal for a destructive
          // action (error-styled, id-only).
          toast.error(`Discarded ${entry.id}`);
          setOpen(false);
          onDone?.(data);
        },
      },
    );
  };

  const busy = mutation.isPending;

  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      {trigger ? (
        <span onClick={() => setOpen(true)}>{trigger}</span>
      ) : (
        <Button
          type="button"
          variant="outline"
          size={size}
          onClick={() => setOpen(true)}
        >
          <Trash2 className="mr-1.5 h-3.5 w-3.5" /> Discard
        </Button>
      )}

      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Discard this DLQ entry?</AlertDialogTitle>
          <AlertDialogDescription asChild>
            <div className="space-y-2 text-sm text-muted-foreground">
              <p>
                Discarding marks the entry as permanently unactionable.
                It stays in the DLQ for audit but can no longer be
                replayed. Use this once you have confirmed the record
                is unrecoverable or intentionally out of scope.
              </p>
              <p>
                Entry:{" "}
                <code className="font-mono text-xs text-foreground">
                  {entry.id}
                </code>{" "}
                on{" "}
                <span className="font-medium text-foreground">
                  {entry.connector}
                </span>{" "}
                / {entry.capability}.
              </p>
            </div>
          </AlertDialogDescription>
        </AlertDialogHeader>

        <div className="space-y-1.5">
          <Label htmlFor="dlq-discard-reason" className="text-xs">
            Reason (required, recorded on the entry)
          </Label>
          <Textarea
            id="dlq-discard-reason"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="e.g. Upstream deduplicated the order — safe to drop."
            rows={3}
            disabled={busy}
          />
        </div>

        {mutation.isError ? (
          <Alert variant="destructive">
            <AlertDescription className="text-xs">
              {errorLine(mutation.error)}
            </AlertDescription>
          </Alert>
        ) : null}

        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy}>Cancel</AlertDialogCancel>
          <Button
            type="button"
            variant="destructive"
            onClick={onConfirm}
            disabled={!canConfirm}
          >
            {busy ? "Discarding…" : "Discard"}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}