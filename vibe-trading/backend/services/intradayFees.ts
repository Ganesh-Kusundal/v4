/**
 * NSE intraday fee arithmetic in integer paise (spec 0006 Task 8).
 *
 * Mirrors `tradex_execution.fees.INTRADAY_SCHEDULE.breakdown` exactly:
 * brokerage 0.03% capped at Rs 20 per leg, exchange 0.00345%, SEBI
 * 0.0002% (Rs 20/crore), stamp duty 0.003% on both legs, STT 0.025% on
 * the SELL leg only, GST 18% on (brokerage + exchange + SEBI). Every
 * component rounds half-up to 2 decimals (Python `q2`, ROUND_HALF_UP)
 * per leg, which is why the arithmetic runs in integer paise with exact
 * rational rates instead of binary floats.
 *
 * Parity vectors live in `backend/__tests__/intradayFees.test.ts` and were
 * generated from the Python schedule on 2026-12-08.
 */

export interface IntradayLegCharges {
  brokerage: number;
  exchange: number;
  sebi: number;
  stampDuty: number;
  stt: number;
  gst: number;
  total: number;
}

/** Round a non-negative paise value half-up to whole paise. */
function roundHalfUpPaise(value: number): number {
  return Math.floor(value + 0.5);
}

/**
 * `turnoverPaise * numerator / denominator` rounded half-up to whole paise,
 * computed with integers so .5 cases land exactly like Decimal ROUND_HALF_UP.
 */
function ratePaise(turnoverPaise: number, numerator: number, denominator: number): number {
  const product = turnoverPaise * numerator;
  const quotient = Math.floor(product / denominator);
  const remainder = product - quotient * denominator;
  return remainder * 2 >= denominator ? quotient + 1 : quotient;
}

function paiseToRupees(paise: number): number {
  return paise / 100;
}

/**
 * Fees for one executed leg. `price` is rupees per share; quantity is whole
 * shares. Zero/negative inputs price to zero (no leg, no charge).
 */
export type FeeProduct = "MIS" | "CNC";

export function priceIntradayLeg(
  side: "BUY" | "SELL",
  price: number,
  quantity: number,
  product: FeeProduct = "MIS",
): IntradayLegCharges {
  const qty = Math.max(0, Math.floor(Number(qtySafe(quantity))));
  const unitPaise = Math.round(Math.max(0, Number(price) || 0) * 100);
  if (qty <= 0 || unitPaise <= 0) {
    return { brokerage: 0, exchange: 0, sebi: 0, stampDuty: 0, stt: 0, gst: 0, total: 0 };
  }
  const turnoverPaise = unitPaise * qty;
  // Brokerage 3bps capped at Rs 20 (2000 paise) per leg.
  const brokeragePaise = Math.min(ratePaise(turnoverPaise, 3, 10_000), 2000);
  // Exchange 0.00345% = 345e-7 = 69/2,000,000.
  const exchangePaise = ratePaise(turnoverPaise, 69, 2_000_000);
  // SEBI 0.0002% = 1/500,000.
  const sebiPaise = ratePaise(turnoverPaise, 1, 500_000);
  // Stamp duty 0.003% = 3/100,000.
  const stampPaise = ratePaise(turnoverPaise, 3, 100_000);
  // STT: MIS sell side only 0.025% = 1/4000; CNC (delivery) 0.1% = 1/1000 on both sides.
  const sttPaise =
    product === "CNC"
      ? ratePaise(turnoverPaise, 1, 1000)
      : side === "SELL"
        ? ratePaise(turnoverPaise, 1, 4000)
        : 0;
  // GST 18% on (brokerage + exchange + sebi), each already rounded.
  const gstPaise = ratePaise(brokeragePaise + exchangePaise + sebiPaise, 18, 100);
  const totalPaise = brokeragePaise + exchangePaise + sebiPaise + stampPaise + sttPaise + gstPaise;
  return {
    brokerage: paiseToRupees(brokeragePaise),
    exchange: paiseToRupees(exchangePaise),
    sebi: paiseToRupees(sebiPaise),
    stampDuty: paiseToRupees(stampPaise),
    stt: paiseToRupees(sttPaise),
    gst: paiseToRupees(gstPaise),
    total: paiseToRupees(totalPaise),
  };
}

function qtySafe(quantity: number): number {
  return Number.isFinite(quantity) ? quantity : 0;
}

/**
 * Round-trip fees for a LONG (buy entry, sell exit) or SHORT (sell entry,
 * buy exit) at `quantity` shares. `exitPrice` is the stop or target price
 * the exit leg executes at.
 */
export function priceRoundTrip(
  side: "LONG" | "SHORT",
  entryPrice: number,
  exitPrice: number,
  quantity: number,
  product: FeeProduct = "MIS",
): IntradayLegCharges & { total: number } {
  const entryLeg =
    side === "LONG"
      ? priceIntradayLeg("BUY", entryPrice, quantity, product)
      : priceIntradayLeg("SELL", entryPrice, quantity, product);
  const exitLeg =
    side === "LONG"
      ? priceIntradayLeg("SELL", exitPrice, quantity, product)
      : priceIntradayLeg("BUY", exitPrice, quantity, product);
  const sum = (key: keyof IntradayLegCharges): number =>
    Number((entryLeg[key] + exitLeg[key]).toFixed(2));
  return {
    brokerage: sum("brokerage"),
    exchange: sum("exchange"),
    sebi: sum("sebi"),
    stampDuty: sum("stampDuty"),
    stt: sum("stt"),
    gst: sum("gst"),
    total: sum("total"),
  };
}

/** Half-up rounding of a rupee amount to 2 decimals, for display sums. */
export function roundHalfUp2(value: number): number {
  return roundHalfUpPaise(Math.round(value * 100)) / 100;
}
