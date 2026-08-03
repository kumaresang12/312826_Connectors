/**
 * Unit tests for the SSE reconnect helper (Phase 5.6.4).
 *
 * These are the promises the runs-detail page relies on:
 *   1. First retry is bounded by BASE_DELAY_MS.
 *   2. Backoff is *capped* at MAX_DELAY_MS \u2014 the curve doesn't grow past
 *      that no matter how many failures we've seen.
 *   3. After MAX_CONSECUTIVE_FAILURES the helper returns `null` so the
 *      caller can cut over to polling instead of retrying forever.
 *   4. `shouldFallBackToPolling` and `nextDelayMs` agree on the cutoff.
 *
 * We inject a deterministic RNG so a "flaky test" here would be a real
 * regression, not an unlucky Math.random draw.
 */

import { describe, expect, it } from "vitest";

import {
  BASE_DELAY_MS,
  MAX_CONSECUTIVE_FAILURES,
  MAX_DELAY_MS,
  nextDelayMs,
  shouldFallBackToPolling,
} from "./reconnect";

/** RNG that always returns its highest legal value (nextafter(1, 0)). */
const rngHigh = () => 0.9999999;
/** RNG that always returns 0 \u2014 the low end of the [0, cap) jitter window. */
const rngLow = () => 0;

describe("nextDelayMs", () => {
  it("returns 0 when there have been no failures yet", () => {
    expect(nextDelayMs(0, rngHigh)).toBe(0);
  });

  it("caps the first retry at BASE_DELAY_MS (full-jitter upper bound)", () => {
    // With rng \u2192 ~1, floor(rng * BASE_DELAY_MS) is BASE_DELAY_MS - 1.
    // With rng \u2192 0, the delay is exactly 0.
    expect(nextDelayMs(1, rngHigh)).toBe(BASE_DELAY_MS - 1);
    expect(nextDelayMs(1, rngLow)).toBe(0);
  });

  it("respects the MAX_DELAY_MS cap for late retries", () => {
    // By failure 9 the uncapped delay would be BASE * 2**8 = 64_000ms.
    // The cap must clamp it to MAX_DELAY_MS.
    const late = nextDelayMs(9, rngHigh);
    expect(late).not.toBeNull();
    expect(late as number).toBeLessThan(MAX_DELAY_MS);
    expect(late as number).toBeGreaterThanOrEqual(MAX_DELAY_MS - 1);
  });

  it("never returns a delay above MAX_DELAY_MS across the whole retry ladder", () => {
    for (let f = 1; f < MAX_CONSECUTIVE_FAILURES; f += 1) {
      const d = nextDelayMs(f, rngHigh);
      expect(d).not.toBeNull();
      expect(d as number).toBeLessThan(MAX_DELAY_MS);
    }
  });

  it("gives up (returns null) at MAX_CONSECUTIVE_FAILURES", () => {
    expect(nextDelayMs(MAX_CONSECUTIVE_FAILURES, rngHigh)).toBeNull();
    expect(nextDelayMs(MAX_CONSECUTIVE_FAILURES + 5, rngHigh)).toBeNull();
  });

  it("uses full-jitter \u2014 the delay grows roughly exponentially at the ceiling", () => {
    // The uncapped ceiling doubles each failure until it saturates.
    // We sample at rng=1 to read the upper bound out of the jitter
    // window directly.
    const d1 = nextDelayMs(1, rngHigh) as number;
    const d2 = nextDelayMs(2, rngHigh) as number;
    const d3 = nextDelayMs(3, rngHigh) as number;
    // d2 must be at least (roughly) 2\u00d7 d1, d3 at least 2\u00d7 d2 \u2014
    // "roughly" because the -1 from floor() eats a millisecond.
    expect(d2 + 2).toBeGreaterThanOrEqual(2 * (d1 + 1) - 1);
    expect(d3 + 2).toBeGreaterThanOrEqual(2 * (d2 + 1) - 1);
  });
});

describe("shouldFallBackToPolling", () => {
  it("is false for anything below the ceiling", () => {
    for (let f = 0; f < MAX_CONSECUTIVE_FAILURES; f += 1) {
      expect(shouldFallBackToPolling(f)).toBe(false);
    }
  });

  it("is true at and above the ceiling", () => {
    expect(shouldFallBackToPolling(MAX_CONSECUTIVE_FAILURES)).toBe(true);
    expect(shouldFallBackToPolling(MAX_CONSECUTIVE_FAILURES + 1)).toBe(true);
  });

  it("agrees with nextDelayMs on the cutover point", () => {
    // The moment `shouldFallBackToPolling` flips true, `nextDelayMs`
    // must be returning `null` \u2014 otherwise the hook would enter a
    // state where it keeps retrying past the ceiling.
    for (let f = 0; f < MAX_CONSECUTIVE_FAILURES + 2; f += 1) {
      const stop = shouldFallBackToPolling(f);
      const delay = nextDelayMs(f, rngHigh);
      if (stop) {
        expect(delay).toBeNull();
      } else {
        expect(delay).not.toBeNull();
      }
    }
  });
});
