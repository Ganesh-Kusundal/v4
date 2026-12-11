/**
 * Percent/fraction unit conversions (leaf module, no imports so raw-node
 * test harnesses can load dependents). Unit encoding only: user-typed
 * percents are sent to the server as fractions, and IV fractions are
 * labelled as percents. No trading value is computed.
 */
export function pctToFraction(pct: number): number {
  return pct / 100;
}

export function fractionToPct(fraction: number): number {
  return fraction * 100;
}
