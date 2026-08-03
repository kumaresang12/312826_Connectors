/**
 * Small, dependency-free formatting helpers shared across console
 * routes. Deliberately not i18n-aware — the console has no locale
 * plumbing yet, and these values are low-precision human affordances,
 * not machine data. Promote further (into a `@/lib/i18n` module) when
 * that changes.
 *
 * Consumers:
 *   - routes/connections.tsx  (§2.4 — updated_at column)
 *   - routes/runs.tsx         (§3.1 — started column, duration column)
 */

/** Coarse "N units ago" formatter for an ISO-8601 timestamp. */
export function formatRelative(iso: string | null | undefined): string {
  if (!iso) return "—";
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return iso;
  const diffMs = Date.now() - then;
  if (diffMs < 0) return "just now";
  const sec = Math.floor(diffMs / 1000);
  if (sec < 45) return `${sec}s ago`;
  const min = Math.floor(sec / 60);
  if (min < 45) return `${min}m ago`;
  const hr = Math.floor(min / 60);
  if (hr < 24) return `${hr}h ago`;
  const day = Math.floor(hr / 24);
  if (day < 30) return `${day}d ago`;
  const mon = Math.floor(day / 30);
  if (mon < 12) return `${mon}mo ago`;
  return `${Math.floor(mon / 12)}y ago`;
}

/**
 * Format the duration between two ISO timestamps, or between `start`
 * and "now" when `end` is null (an in-flight run). Output scales:
 *   < 1s   →  "342ms"
 *   < 60s  →  "1.24s"
 *   < 1h   →  "3m 12s"
 *   >=1h   →  "1h 04m"
 * Returns "—" when start is missing/unparseable.
 */
export function formatDuration(
  start: string | null | undefined,
  end: string | null | undefined,
): string {
  if (!start) return "—";
  const t0 = new Date(start).getTime();
  if (Number.isNaN(t0)) return "—";
  const t1 = end ? new Date(end).getTime() : Date.now();
  if (Number.isNaN(t1)) return "—";
  const ms = Math.max(0, t1 - t0);
  if (ms < 1000) return `${ms}ms`;
  const sec = ms / 1000;
  if (sec < 60) return `${sec.toFixed(2)}s`;
  const totalSec = Math.floor(sec);
  const min = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  if (min < 60) return `${min}m ${String(s).padStart(2, "0")}s`;
  const hr = Math.floor(min / 60);
  const m = min % 60;
  return `${hr}h ${String(m).padStart(2, "0")}m`;
}

/** Absolute wall-clock render for a timestamp column (local tz). */
export function formatAbsolute(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  // yyyy-mm-dd HH:MM:SS — mono-friendly, sortable, no locale surprises.
  const pad = (n: number) => String(n).padStart(2, "0");
  return (
    `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
  );
}
