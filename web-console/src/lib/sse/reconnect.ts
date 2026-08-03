/**
 * Reconnect policy for SSE streams — pure, framework-free, unit-tested.
 *
 * The browser's built-in `EventSource` retry has two properties that
 * are unacceptable for us:
 *
 *   1. The retry delay is unbounded and unjittered — a whole tenant of
 *      consoles that lost their connection at the same moment will
 *      reconnect in lockstep and hammer the gateway.
 *   2. There is no failure counter — a permanently broken stream
 *      (server gone, auth expired, tenant switched) reconnects
 *      forever, quietly burning battery on a laptop closed in a bag.
 *
 * This module owns the policy so the hook that owns the socket can
 * stay small. Given the number of consecutive failures we've observed,
 * `nextDelayMs` returns either the number of milliseconds to wait
 * before the next attempt or `null` to signal "give up and fall back
 * to polling" — the latter is what the runs detail page does after 10
 * strikes (see docs/planning/phase-5.6-plan.md §6).
 *
 * The delay curve is "full jitter" exponential backoff, capped at
 * `MAX_DELAY_MS`:
 *
 *     cap  = min(MAX_DELAY_MS, BASE_DELAY_MS * 2 ** (attempt - 1))
 *     wait = random() * cap        // uniform in [0, cap)
 *
 * This is the "Full Jitter" strategy from the AWS Architecture Blog's
 * "Exponential Backoff And Jitter" post — it minimises contention
 * without needing coordination between clients.
 */

/** First retry waits somewhere in [0, BASE_DELAY_MS). */
export const BASE_DELAY_MS = 250;

/** Cap for a single retry wait. Matches phase-5.6-plan.md §6. */
export const MAX_DELAY_MS = 5_000;

/** Consecutive failures after which we abandon the stream. */
export const MAX_CONSECUTIVE_FAILURES = 10;

/** Minimal RNG contract so tests can inject a deterministic source. */
export type Rng = () => number;

/**
 * Milliseconds to wait before the `failures`-th reconnect attempt, or
 * `null` if we've hit `MAX_CONSECUTIVE_FAILURES` and the caller should
 * stop retrying.
 *
 * `failures` is 1-based: pass `1` after the first failure, `2` after
 * the second, and so on. Passing `0` returns `0` (no wait); this
 * matches "reset on success" semantics.
 *
 * `rng` is injectable so tests can pin the jitter; defaults to
 * `Math.random`.
 */
export function nextDelayMs(
  failures: number,
  rng: Rng = Math.random,
): number | null {
  if (failures <= 0) return 0;
  if (failures >= MAX_CONSECUTIVE_FAILURES) return null;

  // Exponent is `failures - 1` so the first retry has cap = BASE_DELAY_MS.
  const uncapped = BASE_DELAY_MS * 2 ** (failures - 1);
  const cap = Math.min(MAX_DELAY_MS, uncapped);
  // Full jitter: uniform in [0, cap).
  return Math.floor(rng() * cap);
}

/**
 * Convenience predicate — has this many consecutive failures earned a
 * cutover to poll-mode? Kept as a named function so callers don't
 * open-code the `>=` comparison and drift from the constant.
 */
export function shouldFallBackToPolling(failures: number): boolean {
  return failures >= MAX_CONSECUTIVE_FAILURES;
}
