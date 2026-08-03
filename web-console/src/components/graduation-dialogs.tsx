/**
 * Shared graduation-decision dialogs (Batch C4, slice C4.5).
 *
 * Mirrors the shape of `dlq-dialogs.tsx`: each dialog takes an
 * already-instantiated mutation (so the caller can invalidate its
 * local caches / show toasts consistently) and a plain
 * `GraduationRecord` payload. All three destructive-ish actions
 * confirm through Radix `AlertDialog` before firing.
 *
 * The four graduation mutations are:
 *   - Apply    → approve a proposal          (reason optional)
 *   - Reject   → reject with operator reason (reason required)
 *   - Rollback → reverse an APPROVED record  (reason required)
 *   - Propose  → not surfaced here; propose is a scorecard-driven
 *                CLI flow, not a browser flow (mint-a-scorecard
 *                UX doesn't live in the console)
 *
 * The wave detail page opens exactly one dialog at a time by
 * rendering the relevant component with the target record bound
 * to `open`. Each dialog resets its typed reason on close so a
 * subsequent open starts clean.
 */

import { useState } from "react";

import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import type { ApiError } from "@/lib/api/client";
import type {
  GraduationDecisionRequest,
  GraduationRecord,
} from "@/lib/api/schemas";
import type { UseMutationResult } from "@tanstack/react-query";

type DecisionMutation = UseMutationResult<
  GraduationRecord,
  ApiError,
  { id: string; body: GraduationDecisionRequest }
>;

// Small pill for the current state — mirrors the one on
// admin.packages.tsx to keep the visual language consistent.
function stateTone(v: string): string {
  switch (v.toUpperCase()) {
    case "APPROVED":
      return "border-success/40 bg-success/10 text-success";
    case "PROPOSED":
      return "border-brand/40 bg-brand-soft text-brand";
    case "REJECTED":
      return "border-destructive/40 bg-destructive/10 text-destructive";
    case "ROLLED_BACK":
      return "border-warning/40 bg-warning/10 text-warning";
    default:
      return "border-border bg-muted text-muted-foreground";
  }
}

// ---------------------------------------------------------------------------
// Common frame — reduces boilerplate across the three action dialogs.
// ---------------------------------------------------------------------------

interface FrameProps {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  record: GraduationRecord;
  title: string;
  intro: React.ReactNode;
  reasonRequired: boolean;
  confirmLabel: string;
  confirmVariant?: "default" | "destructive";
  mutation: DecisionMutation;
  onDone?: (rec: GraduationRecord) => void;
}

function DecisionFrame({
  open,
  onOpenChange,
  record,
  title,
  intro,
  reasonRequired,
  confirmLabel,
  confirmVariant = "default",
  mutation,
  onDone,
}: FrameProps) {
  const [reason, setReason] = useState("");
  const trimmed = reason.trim();
  const canConfirm =
    !mutation.isPending && (!reasonRequired || trimmed.length > 0);

  function handleOpenChange(next: boolean) {
    if (!next) {
      mutation.reset();
      setReason("");
    }
    onOpenChange(next);
  }

  const submit = () => {
    if (!canConfirm) return;
    mutation.mutate(
      {
        id: record.id,
        body: { reasons: trimmed ? [trimmed] : [] },
      },
      {
        onSuccess: (rec) => {
          onDone?.(rec);
          onOpenChange(false);
          setReason("");
        },
      },
    );
  };

  return (
    <AlertDialog open={open} onOpenChange={handleOpenChange}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          <AlertDialogDescription asChild>
            <div className="space-y-2 text-sm text-muted-foreground">
              {intro}
              <div>
                Record:{" "}
                <code className="font-mono text-xs text-foreground">
                  {record.package}/{record.capability}@{record.version}
                </code>{" "}
                (
                <Badge variant="outline" className={stateTone(record.state)}>
                  {record.state}
                </Badge>{" "}
                → {record.target_wave})
              </div>
            </div>
          </AlertDialogDescription>
        </AlertDialogHeader>

        <div className="space-y-1.5">
          <Label htmlFor="grad-reason" className="text-xs">
            {reasonRequired
              ? "Reason (required, recorded on the audit row)"
              : "Reason (optional)"}
          </Label>
          <Textarea
            id="grad-reason"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder={
              reasonRequired
                ? "e.g. Blast-radius drifted after re-scoring; revert to W1."
                : "Optional context, e.g. approver name or ticket id."
            }
            rows={3}
            disabled={mutation.isPending}
          />
        </div>

        {mutation.isError && (
          <Alert variant="destructive">
            <AlertTitle>Failed</AlertTitle>
            <AlertDescription>
              {mutation.error?.message ?? "Unknown error."}
            </AlertDescription>
          </Alert>
        )}

        <AlertDialogFooter>
          <AlertDialogCancel disabled={mutation.isPending}>
            Cancel
          </AlertDialogCancel>
          <Button
            type="button"
            variant={confirmVariant}
            onClick={submit}
            disabled={!canConfirm}
          >
            {mutation.isPending ? "Working…" : confirmLabel}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

// ---------------------------------------------------------------------------
// Apply
// ---------------------------------------------------------------------------

export interface ApplyGraduationDialogProps {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  record: GraduationRecord;
  mutation: DecisionMutation;
  onDone?: (rec: GraduationRecord) => void;
}

export function ApplyGraduationDialog(props: ApplyGraduationDialogProps) {
  return (
    <DecisionFrame
      {...props}
      title="Approve this graduation?"
      reasonRequired={false}
      confirmLabel="Approve"
      intro={
        <p>
          Approving moves this record to <strong>APPROVED</strong>. The
          wheel gate then treats the capability as graduated for its
          target wave; downstream publishes at that wave are allowed.
        </p>
      }
    />
  );
}

// ---------------------------------------------------------------------------
// Reject
// ---------------------------------------------------------------------------

export interface RejectGraduationDialogProps {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  record: GraduationRecord;
  mutation: DecisionMutation;
  onDone?: (rec: GraduationRecord) => void;
}

export function RejectGraduationDialog(props: RejectGraduationDialogProps) {
  return (
    <DecisionFrame
      {...props}
      title="Reject this graduation?"
      reasonRequired={true}
      confirmLabel="Reject"
      confirmVariant="destructive"
      intro={
        <p>
          Rejecting sets the record to <strong>REJECTED</strong>. The
          reason is appended to any automatic verdict already logged
          and appears in the audit trail.
        </p>
      }
    />
  );
}

// ---------------------------------------------------------------------------
// Rollback
// ---------------------------------------------------------------------------

export interface RollbackGraduationDialogProps {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  record: GraduationRecord;
  mutation: DecisionMutation;
  onDone?: (rec: GraduationRecord) => void;
}

export function RollbackGraduationDialog(
  props: RollbackGraduationDialogProps,
) {
  return (
    <DecisionFrame
      {...props}
      title="Roll back this graduation?"
      reasonRequired={true}
      confirmLabel="Roll back"
      confirmVariant="destructive"
      intro={
        <p>
          Rolling back reverses a previously-APPROVED record: the wheel
          gate immediately treats the capability as <em>not</em>{" "}
          graduated for its target wave, and new publishes at that
          wave fail closed until it's re-graduated.
        </p>
      }
    />
  );
}
