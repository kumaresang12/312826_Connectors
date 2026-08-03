import { cn } from "@/lib/utils";

const styles: Record<string, string> = {
  connected: "bg-success/15 text-success ring-success/20",
  success: "bg-success/15 text-success ring-success/20",
  active: "bg-success/15 text-success ring-success/20",
  running: "bg-brand/15 text-brand ring-brand/20 animate-pulse",
  pending: "bg-warning/15 text-warning-foreground ring-warning/25",
  draft: "bg-muted text-muted-foreground ring-border",
  paused: "bg-muted text-muted-foreground ring-border",
  error: "bg-destructive/15 text-destructive ring-destructive/25",
  failed: "bg-destructive/15 text-destructive ring-destructive/25",
};

export function StatusBadge({ status }: { status: string }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset capitalize",
        styles[status] ?? "bg-muted text-muted-foreground ring-border",
      )}
    >
      <span
        className={cn(
          "h-1.5 w-1.5 rounded-full",
          status === "connected" || status === "success" || status === "active" ? "bg-success" :
          status === "error" || status === "failed" ? "bg-destructive" :
          status === "running" ? "bg-brand" :
          status === "pending" ? "bg-warning" : "bg-muted-foreground",
        )}
      />
      {status}
    </span>
  );
}
