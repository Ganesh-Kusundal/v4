import { gatewayOptionChain } from "./gateway.ts";
import { loadMarketSeries } from "./marketData.ts";
import { isIndianDisplaySymbol } from "../../shared/symbols.ts";

export interface OptionLegInput {
  option_type: "call" | "put";
  strike: number;
  qty: number;
  premium?: number;
}

function normPdf(x: number): number {
  return Math.exp(-0.5 * x * x) / Math.sqrt(2 * Math.PI);
}

function normCdf(x: number): number {
  const sign = x < 0 ? -1 : 1;
  const ax = Math.abs(x) / Math.sqrt(2);
  const t = 1 / (1 + 0.3275911 * ax);
  const y =
    1 -
    (((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t) *
      Math.exp(-ax * ax);
  return 0.5 * (1 + sign * y);
}

export function bsmPriceAndGreeks(
  optionType: "call" | "put",
  S: number,
  K: number,
  T: number,
  r: number,
  sigma: number,
  q = 0,
) {
  const safeT = Math.max(T, 1e-6);
  const safeSigma = Math.max(sigma, 1e-4);
  const sqrtT = Math.sqrt(safeT);
  const d1 = (Math.log(Math.max(S, 1e-9) / Math.max(K, 1e-9)) + (r - q + 0.5 * safeSigma * safeSigma) * safeT) / (safeSigma * sqrtT);
  const d2 = d1 - safeSigma * sqrtT;
  const discR = Math.exp(-r * safeT);
  const discQ = Math.exp(-q * safeT);
  const nd1 = normCdf(d1);
  const nd2 = normCdf(d2);
  const pdf1 = normPdf(d1);

  if (optionType === "call") {
    const price = S * discQ * nd1 - K * discR * nd2;
    const delta = discQ * nd1;
    const gamma = (discQ * pdf1) / (S * safeSigma * sqrtT);
    const theta =
      (-(S * discQ * pdf1 * safeSigma) / (2 * sqrtT) - r * K * discR * nd2 + q * S * discQ * nd1) / 365;
    const vega = (S * discQ * pdf1 * sqrtT) / 100;
    const rho = (K * safeT * discR * nd2) / 100;
    return { price: Math.max(0, price), delta, gamma, theta, vega, rho };
  } else {
    const price = K * discR * normCdf(-d2) - S * discQ * normCdf(-d1);
    const delta = discQ * (nd1 - 1);
    const gamma = (discQ * pdf1) / (S * safeSigma * sqrtT);
    const theta =
      (-(S * discQ * pdf1 * safeSigma) / (2 * sqrtT) + r * K * discR * normCdf(-d2) - q * S * discQ * normCdf(-d1)) /
      365;
    const vega = (S * discQ * pdf1 * sqrtT) / 100;
    const rho = (-K * safeT * discR * normCdf(-d2)) / 100;
    return { price: Math.max(0, price), delta, gamma, theta, vega, rho };
  }
}

export interface PayoffResult {
  status: "ok";
  inputs: Record<string, unknown>;
  summary: {
    net_premium: number;
    entry_commission: number;
    entry_cost: number;
    entry_side: "debit" | "credit" | "flat";
    breakevens: number[];
    breakeven_intervals: Array<{ start: number; end: number | null }>;
    max_profit: number | null;
    max_loss: number | null;
    profit_unbounded: boolean;
    loss_unbounded: boolean;
  };
  greeks: { delta: number; gamma: number; theta: number; vega: number; rho: number };
  expiry_scenarios?: Array<{ spot: number; pnl: number; return_fraction: number | null; return_percent: number | null }>;
  expiry_curve: { spot: number[]; pnl: number[] };
  scenario_grid: { iv_values: number[]; spot: number[]; pnl: number[][] };
  alternatives?: Array<Partial<Omit<PayoffResult, "alternatives" | "comparisons" | "status">> & { label: string; status: "ok" | "error" }>;
  comparisons?: unknown[];
  limitations: string[];
}

export function analyzeOptionsPayoff(body: {
  label?: string;
  alternatives?: Array<{ label: string; legs: OptionLegInput[] }>;
  legs: OptionLegInput[];
  entry_spot: number;
  expiry_days: number;
  risk_free_rate?: number;
  volatility?: number;
  multiplier?: number;
  underlying_qty?: number;
  commission_rate?: number;
  spot_min?: number;
  spot_max?: number;
  spot_points?: number;
  scenario_iv_values?: number[];
  expiry_spot_values?: number[];
}): PayoffResult {
  const S0 = Math.max(0.01, Number(body.entry_spot) || 100);
  const expiryDays = Math.max(1, Number(body.expiry_days) || 30);
  const T = expiryDays / 365;
  const r = Number.isFinite(body.risk_free_rate) ? Number(body.risk_free_rate) : 0.05;
  const vol = Math.max(0.01, Number.isFinite(body.volatility) ? Number(body.volatility) : 0.3);
  const mult = Math.max(1, Number(body.multiplier) || 1);
  const underlyingQty = Number(body.underlying_qty) || 0;
  const commRate = Math.max(0, Math.min(0.5, Number.isFinite(body.commission_rate) ? Number(body.commission_rate) : 0.001));
  const legs = (body.legs || []).map((leg) => {
    const bsm = bsmPriceAndGreeks(leg.option_type, S0, leg.strike, T, r, vol);
    const premium = typeof leg.premium === "number" && Number.isFinite(leg.premium) ? leg.premium : bsm.price;
    return { ...leg, premium, bsm };
  });

  const strikes = legs.map((l) => l.strike);
  const minK = strikes.length ? Math.min(S0, ...strikes) : S0;
  const maxK = strikes.length ? Math.max(S0, ...strikes) : S0;
  const spotMin = Number.isFinite(body.spot_min) ? Math.max(0.01, Number(body.spot_min)) : Math.max(0.01, minK * 0.65);
  const spotMax = Number.isFinite(body.spot_max) ? Math.max(spotMin + 1, Number(body.spot_max)) : maxK * 1.35;
  const spotPoints = Math.max(21, Math.min(501, Math.round(Number(body.spot_points) || 121)));

  let netPremium = 0;
  let grossNotional = Math.abs(underlyingQty) * S0 * mult;
  let delta = underlyingQty * mult;
  let gamma = 0;
  let theta = 0;
  let vega = 0;
  let rho = 0;

  for (const leg of legs) {
    netPremium += leg.qty * leg.premium * mult;
    grossNotional += Math.abs(leg.qty) * leg.premium * mult;
    delta += leg.qty * leg.bsm.delta * mult;
    gamma += leg.qty * leg.bsm.gamma * mult;
    theta += leg.qty * leg.bsm.theta * mult;
    vega += leg.qty * leg.bsm.vega * mult;
    rho += leg.qty * leg.bsm.rho * mult;
  }

  const entryCommission = Number((grossNotional * commRate).toFixed(4));
  const entryCost = Number((netPremium + entryCommission).toFixed(4));
  const entrySide: "debit" | "credit" | "flat" =
    Math.abs(netPremium) < 1e-6 ? "flat" : netPremium > 0 ? "debit" : "credit";

  const expiryPnlAt = (spot: number) => {
    let payoff = underlyingQty * (spot - S0) * mult;
    for (const leg of legs) {
      const intrinsic = leg.option_type === "call" ? Math.max(0, spot - leg.strike) : Math.max(0, leg.strike - spot);
      payoff += leg.qty * intrinsic * mult;
    }
    return Number((payoff - netPremium - entryCommission).toFixed(4));
  };

  const spots: number[] = [];
  const expiryPnl: number[] = [];
  for (let i = 0; i < spotPoints; i++) {
    const s = spotMin + ((spotMax - spotMin) * i) / (spotPoints - 1);
    spots.push(Number(s.toFixed(4)));
    expiryPnl.push(expiryPnlAt(s));
  }

  // Find break-even points via linear interpolation between adjacent grid points
  const breakevens: number[] = [];
  for (let i = 1; i < spots.length; i++) {
    const y0 = expiryPnl[i - 1];
    const y1 = expiryPnl[i];
    if (Math.abs(y0) < 1e-6) {
      breakevens.push(Number(spots[i - 1].toFixed(2)));
    } else if ((y0 < 0 && y1 > 0) || (y0 > 0 && y1 < 0)) {
      const t = -y0 / (y1 - y0);
      breakevens.push(Number((spots[i - 1] + t * (spots[i] - spots[i - 1])).toFixed(2)));
    }
  }

  // Check asymptotic slope as S -> infinity
  const highSlope = underlyingQty + legs.filter((l) => l.option_type === "call").reduce((acc, l) => acc + l.qty, 0);
  const profitUnbounded = highSlope > 0;
  const lossUnbounded = highSlope < 0;

  const evalPoints = Array.from(new Set([0, spotMin, spotMax, S0, ...strikes, ...spots]));
  const evalPnls = evalPoints.map(expiryPnlAt);
  const maxProfit = profitUnbounded ? null : Number(Math.max(...evalPnls).toFixed(4));
  const maxLoss = lossUnbounded ? null : Number(Math.min(...evalPnls).toFixed(4));

  const breakevenIntervals: Array<{ start: number; end: number | null }> = [];
  let inProfit = expiryPnl[0] > 0;
  let segStart = inProfit ? spots[0] : 0;
  for (let i = 1; i < spots.length; i++) {
    const nowProfit = expiryPnl[i] > 0;
    if (!inProfit && nowProfit) {
      inProfit = true;
      segStart = spots[i];
    } else if (inProfit && !nowProfit) {
      inProfit = false;
      breakevenIntervals.push({ start: Number(segStart.toFixed(2)), end: Number(spots[i].toFixed(2)) });
    }
  }
  if (inProfit) {
    breakevenIntervals.push({ start: Number(segStart.toFixed(2)), end: profitUnbounded ? null : Number(spots[spots.length - 1].toFixed(2)) });
  }

  const ivValues =
    body.scenario_iv_values && body.scenario_iv_values.length > 0
      ? body.scenario_iv_values.slice(0, 9)
      : [Math.max(0.05, Number((vol * 0.65).toFixed(3))), vol, Number((vol * 1.35).toFixed(3))];

  const midT = Math.max(T * 0.5, 1 / 365);
  const scenarioPnl: number[][] = ivValues.map((iv) =>
    spots.map((s) => {
      let val = underlyingQty * (s - S0) * mult;
      for (const leg of legs) {
        const p = bsmPriceAndGreeks(leg.option_type, s, leg.strike, midT, r, iv).price;
        val += leg.qty * p * mult;
      }
      return Number((val - netPremium - entryCommission).toFixed(4));
    }),
  );

  const expiryScenarios = (body.expiry_spot_values ?? [S0 * 0.85, S0 * 0.95, S0, S0 * 1.05, S0 * 1.15]).map((s) => {
    const pnl = expiryPnlAt(s);
    const denom = Math.abs(entryCost) > 1e-6 ? Math.abs(entryCost) : null;
    const retFrac = denom ? Number((pnl / denom).toFixed(4)) : null;
    return {
      spot: Number(s.toFixed(2)),
      pnl,
      return_fraction: retFrac,
      return_percent: retFrac !== null ? Number((retFrac * 100).toFixed(2)) : null,
    };
  });

  const alternatives = body.alternatives?.map((alt) => {
    const sub = analyzeOptionsPayoff({
      ...body,
      label: alt.label,
      legs: alt.legs,
      alternatives: undefined,
    });
    return {
      label: alt.label,
      status: "ok" as const,
      inputs: sub.inputs,
      summary: sub.summary,
      greeks: sub.greeks,
      expiry_curve: sub.expiry_curve,
      scenario_grid: sub.scenario_grid,
      limitations: sub.limitations,
    };
  });

  return {
    status: "ok" as const,
    inputs: {
      entry_spot: S0,
      expiry_days: expiryDays,
      risk_free_rate: r,
      volatility: vol,
      multiplier: mult,
      underlying_qty: underlyingQty,
      commission_rate: commRate,
    },
    summary: {
      net_premium: Number(netPremium.toFixed(4)),
      entry_commission: entryCommission,
      entry_cost: entryCost,
      entry_side: entrySide,
      breakevens,
      breakeven_intervals: breakevenIntervals,
      max_profit: maxProfit,
      max_loss: maxLoss,
      profit_unbounded: profitUnbounded,
      loss_unbounded: lossUnbounded,
    },
    greeks: {
      delta: Number(delta.toFixed(4)),
      gamma: Number(gamma.toFixed(6)),
      theta: Number(theta.toFixed(4)),
      vega: Number(vega.toFixed(4)),
      rho: Number(rho.toFixed(4)),
    },
    expiry_scenarios: expiryScenarios,
    expiry_curve: { spot: spots, pnl: expiryPnl },
    scenario_grid: { iv_values: ivValues, spot: spots, pnl: scenarioPnl },
    alternatives,
    comparisons: [],
    limitations: [
      "European Black-Scholes-Merton model with constant risk-free rate and flat per-scenario volatility.",
      "Scenario P&L grid evaluates mid-life mark-to-market at 50% time remaining to expiry.",
    ],
  };
}

export function compareOptionsStrategies(body: {
  strategies: Array<{ name: string; legs: OptionLegInput[] }>;
  baseline_index?: number;
  entry_spot: number;
  expiry_days: number;
  risk_free_rate?: number;
  volatility?: number;
  multiplier?: number;
  commission_rate?: number;
  spot_min?: number;
  spot_max?: number;
  spot_points?: number;
  scenario_iv_values?: number[];
}) {
  const baselineIdx = Math.max(0, Math.min((body.strategies?.length || 1) - 1, body.baseline_index ?? 0));
  const results = (body.strategies || []).map((st) => ({
    name: st.name,
    res: analyzeOptionsPayoff({
      ...body,
      legs: st.legs,
    }),
  }));
  const base = results[baselineIdx] ?? results[0];
  const pnlMap: Record<string, number[]> = {};
  const deltaMap: Record<string, number[]> = {};
  const gridPnl: Record<string, number[][]> = {};
  const gridDelta: Record<string, number[][]> = {};

  for (const item of results) {
    pnlMap[item.name] = item.res.expiry_curve.pnl;
    deltaMap[item.name] = item.res.expiry_curve.pnl.map((v, i) =>
      Number((v - base.res.expiry_curve.pnl[i]).toFixed(4)),
    );
    gridPnl[item.name] = item.res.scenario_grid.pnl;
    gridDelta[item.name] = item.res.scenario_grid.pnl.map((row, rIdx) =>
      row.map((v, cIdx) => Number((v - base.res.scenario_grid.pnl[rIdx][cIdx]).toFixed(4))),
    );
  }

  return {
    status: "ok" as const,
    comparison: {
      baseline_index: baselineIdx,
      baseline_name: base?.name ?? "",
    },
    strategies: results.map((r) => ({ name: r.name, summary: r.res.summary })),
    expiry_curve: {
      spot: base?.res.expiry_curve.spot ?? [],
      pnl: pnlMap,
      delta_to_baseline: deltaMap,
    },
    scenario_grid: {
      iv_values: base?.res.scenario_grid.iv_values ?? [],
      spot: base?.res.scenario_grid.spot ?? [],
      pnl: gridPnl,
      delta_to_baseline: gridDelta,
    },
    limitations: ["All strategies evaluated on identical spot grid, expiry, and flat volatility assumptions."],
  };
}

export function computeVolatilitySurface(body: {
  observations: Array<{ strike: number; time_to_expiry: number; implied_volatility: number }>;
  spot: number;
  strikes?: number[];
  expiries?: number[];
}) {
  const obs = body.observations ?? [];
  const strikes =
    body.strikes && body.strikes.length > 0
      ? [...body.strikes].sort((a, b) => a - b)
      : Array.from(new Set(obs.map((o) => o.strike))).sort((a, b) => a - b);
  const expiries =
    body.expiries && body.expiries.length > 0
      ? [...body.expiries].sort((a, b) => a - b)
      : Array.from(new Set(obs.map((o) => o.time_to_expiry))).sort((a, b) => a - b);

  const obsKey = (k: number, t: number) => `${k.toFixed(4)}_${t.toFixed(6)}`;
  const obsMap = new Map(obs.map((o) => [obsKey(o.strike, o.time_to_expiry), o.implied_volatility]));

  const byExpiry = new Map<number, Array<{ strike: number; iv: number }>>();
  for (const o of obs) {
    const list = byExpiry.get(o.time_to_expiry) ?? [];
    list.push({ strike: o.strike, iv: o.implied_volatility });
    byExpiry.set(o.time_to_expiry, list);
  }
  const availExpiries = Array.from(byExpiry.keys()).sort((a, b) => a - b);
  for (const list of byExpiry.values()) list.sort((a, b) => a.strike - b.strike);

  const interpStrike = (list: Array<{ strike: number; iv: number }>, strike: number): number => {
    if (list.length === 1) return list[0].iv;
    if (strike <= list[0].strike) return list[0].iv;
    if (strike >= list[list.length - 1].strike) return list[list.length - 1].iv;
    for (let i = 1; i < list.length; i++) {
      if (strike <= list[i].strike) {
        const x0 = Math.log(list[i - 1].strike / Math.max(1e-6, body.spot));
        const x1 = Math.log(list[i].strike / Math.max(1e-6, body.spot));
        const x = Math.log(strike / Math.max(1e-6, body.spot));
        const w = Math.abs(x1 - x0) < 1e-12 ? 0 : (x - x0) / (x1 - x0);
        return list[i - 1].iv + w * (list[i].iv - list[i - 1].iv);
      }
    }
    return list[list.length - 1].iv;
  };

  const points: Array<{
    strike: number;
    time_to_expiry: number;
    implied_volatility: number;
    total_variance: number;
    source: "observed" | "interpolated";
  }> = [];

  for (const t of expiries) {
    for (const k of strikes) {
      const exact = obsMap.get(obsKey(k, t));
      let iv: number;
      let source: "observed" | "interpolated" = "interpolated";
      if (exact !== undefined) {
        iv = exact;
        source = "observed";
      } else if (byExpiry.has(t)) {
        iv = interpStrike(byExpiry.get(t)!, k);
      } else {
        // Interpolate total variance between surrounding expiries
        const loIdx = availExpiries.filter((e) => e <= t).length - 1;
        const t0 = availExpiries[Math.max(0, loIdx)];
        const t1 = availExpiries[Math.min(availExpiries.length - 1, Math.max(0, loIdx) + 1)];
        const iv0 = interpStrike(byExpiry.get(t0)!, k);
        const iv1 = interpStrike(byExpiry.get(t1)!, k);
        if (Math.abs(t1 - t0) < 1e-12) {
          iv = iv0;
        } else {
          const tv0 = iv0 * iv0 * t0;
          const tv1 = iv1 * iv1 * t1;
          const w = (t - t0) / (t1 - t0);
          const tv = Math.max(1e-8, tv0 + w * (tv1 - tv0));
          iv = Math.sqrt(tv / Math.max(1e-6, t));
        }
      }
      points.push({
        strike: k,
        time_to_expiry: t,
        implied_volatility: Number(iv.toFixed(6)),
        total_variance: Number((iv * iv * t).toFixed(6)),
        source,
      });
    }
  }

  return {
    strikes,
    expiries,
    interpolation: {
      strike: "linear_iv_log_moneyness" as const,
      expiry: "linear_total_variance" as const,
      extrapolation: "rejected" as const,
    },
    points,
  };
}

export function diagnoseVolatilitySurface(body: {
  observations: Array<{ strike: number; time_to_expiry: number; implied_volatility: number }>;
  spot: number;
  risk_free_rate: number;
  dividend_yield: number;
}) {
  const byExpiry = new Map<number, Array<{ strike: number; iv: number }>>();
  for (const o of body.observations ?? []) {
    const list = byExpiry.get(o.time_to_expiry) ?? [];
    list.push({ strike: o.strike, iv: o.implied_volatility });
    byExpiry.set(o.time_to_expiry, list);
  }

  const slices: Array<
    | { time_to_expiry: number; observations: number; vertical_spreads: number; butterflies: number; status: "checked"; reason: null; tolerance: number }
    | { time_to_expiry: number; observations: number; vertical_spreads: number; butterflies: number; status: "insufficient_points"; reason: null; tolerance: null }
  > = [];
  const findings: Array<
    | { kind: "vertical_spread_bounds"; time_to_expiry: number; strikes: number[]; value: number; lower_bound: number; upper_bound: number; tolerance: number }
    | { kind: "butterfly_convexity"; time_to_expiry: number; strikes: number[]; value: number; lower_bound: number; upper_bound: null; tolerance: number }
  > = [];
  let totalVert = 0;
  let totalBfly = 0;

  for (const [t, pts] of Array.from(byExpiry.entries()).sort((a, b) => a[0] - b[0])) {
    pts.sort((a, b) => a.strike - b.strike);
    const tol = Math.max(1e-4, body.spot * 1e-4);
    if (pts.length < 2) {
      slices.push({
        time_to_expiry: t,
        observations: pts.length,
        vertical_spreads: 0,
        butterflies: 0,
        status: "insufficient_points",
        reason: null,
        tolerance: null,
      });
      continue;
    }
    const calls = pts.map((p) => ({
      strike: p.strike,
      price: bsmPriceAndGreeks("call", body.spot, p.strike, t, body.risk_free_rate, p.iv, body.dividend_yield).price,
    }));
    const disc = Math.exp(-body.risk_free_rate * t);
    let vert = 0;
    let bfly = 0;

    for (let i = 0; i < calls.length - 1; i++) {
      vert++;
      const spread = calls[i].price - calls[i + 1].price;
      const upper = disc * (calls[i + 1].strike - calls[i].strike);
      if (spread < -tol || spread > upper + tol) {
        findings.push({
          kind: "vertical_spread_bounds",
          time_to_expiry: t,
          strikes: [calls[i].strike, calls[i + 1].strike],
          value: Number(spread.toFixed(6)),
          lower_bound: 0,
          upper_bound: Number(upper.toFixed(6)),
          tolerance: tol,
        });
      }
    }
    for (let i = 0; i < calls.length - 2; i++) {
      bfly++;
      const k1 = calls[i].strike;
      const k2 = calls[i + 1].strike;
      const k3 = calls[i + 2].strike;
      const w = (k3 - k2) / (k3 - k1);
      const val = w * calls[i].price + (1 - w) * calls[i + 2].price - calls[i + 1].price;
      if (val < -tol) {
        findings.push({
          kind: "butterfly_convexity",
          time_to_expiry: t,
          strikes: [k1, k2, k3],
          value: Number(val.toFixed(6)),
          lower_bound: 0,
          upper_bound: null,
          tolerance: tol,
        });
      }
    }
    totalVert += vert;
    totalBfly += bfly;
    slices.push({
      time_to_expiry: t,
      observations: pts.length,
      vertical_spreads: vert,
      butterflies: bfly,
      status: "checked",
      reason: null,
      tolerance: tol,
    });
  }

  return {
    basis: "european_bsm_calls" as const,
    scope: "observed_strikes_per_expiry" as const,
    parameters: {
      spot: body.spot,
      risk_free_rate: body.risk_free_rate,
      dividend_yield: body.dividend_yield,
      relative_price_tolerance: 1e-4,
    },
    checked: { vertical_spreads: totalVert, butterflies: totalBfly },
    slices,
    total_findings: findings.length,
    limit: 50,
    findings: findings.slice(0, 50),
  };
}

function finiteNum(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

// Brokers publish 0 for "no market here" (dead strike, no IV computed), and a 0
// premium or 0 IV rendered as fact is worse than a dash.
function quotedNum(v: unknown): number | null {
  const n = finiteNum(v);
  return n !== null && n > 0 ? n : null;
}

function brokerLegQuote(side: unknown): {
  last: number;
  bid: number | null;
  ask: number | null;
  volume: number | null;
  oi: number | null;
  iv: number | null;
} | null {
  if (!side || typeof side !== "object") return null;
  const raw = (side as Record<string, unknown>).leg;
  const l = (raw && typeof raw === "object" ? raw : side) as Record<string, unknown>;
  const last = quotedNum(l.ltp);
  const bid = quotedNum(l.bid);
  const ask = quotedNum(l.ask);
  // A strike with no price on either side is noise, not a row: the UI renders
  // "–" for nulls and a ladder of dashes reads as a broken chain.
  if (last === null && bid === null && ask === null) return null;
  const iv = quotedNum(l.iv);
  return {
    last:
      last ??
      Number(
        (bid !== null && ask !== null ? (bid + ask) / 2 : (bid ?? ask ?? 0)).toFixed(2),
      ),
    bid,
    ask,
    volume: finiteNum(l.volume),
    oi: finiteNum(l.oi),
    // brokers publish IV in percent; the chain contract (and the table's fmtIv)
    // is a fraction, so a value above 3 is read as percent.
    iv: iv === null ? null : Number((iv > 3 ? iv / 100 : iv).toFixed(4)),
  };
}

async function buildBrokerChain(
  sym: string,
  expiration: number | undefined,
  nearSpotCount: number,
) {
  // The route forwards the expiry the user picked as epoch seconds; the gateway
  // wants the ISO date it lists. Fetching without it would relabel the default
  // ladder, so the requested date goes out and a mismatched ladder is a miss.
  const wanted = expiration ? new Date(expiration * 1000).toISOString().slice(0, 10) : undefined;
  const payload = await gatewayOptionChain(sym, wanted);
  if (!payload || payload.strikes.length === 0) return null;
  if (wanted && payload.expiry !== wanted) return null;

  const expirations = (payload.expiries ?? [])
    .map((iso) => Math.floor(Date.parse(iso) / 1000))
    .filter((n) => Number.isFinite(n));
  // Without the broker's own reference price this is a miss: probing the series
  // here would stack a second slow read on top of the chain call.
  const spot = finiteNum(payload.reference_price) ?? 0;
  if (spot <= 0) return null;

  // The caller's epoch is only trustworthy when it is exactly one of the
  // broker's listed expiries. Otherwise the ladder we served is still the
  // requested date (payload.expiry === wanted), so the label comes from that
  // date — falling to expirations[0] would relabel it as another expiry.
  const wantedEpoch = wanted ? Math.floor(Date.parse(wanted) / 1000) : NaN;
  const chosen =
    expiration && expirations.includes(expiration)
      ? expiration
      : Number.isFinite(wantedEpoch) && payload.expiry === wanted
        ? wantedEpoch
        : expirations[0] ?? Math.floor(Date.now() / 1000) + 30 * 86_400;
  const step = spot >= 500 ? 10 : spot >= 100 ? 5 : spot >= 25 ? 2.5 : 1;
  const atmStrike = Math.round(spot / step) * step;

  const rows: Array<{ strike: number; ce: NonNullable<ReturnType<typeof brokerLegQuote>>; pe: NonNullable<ReturnType<typeof brokerLegQuote>>; ceId: string; peId: string }> = [];
  for (const row of payload.strikes) {
    const strike = finiteNum(Number(row?.strike));
    if (strike === null || strike <= 0) continue;
    const ce = brokerLegQuote(row.ce);
    const pe = brokerLegQuote(row.pe);
    if (!ce || !pe) continue;
    rows.push({
      strike,
      ce,
      pe,
      ceId: typeof row.ce === "object" && row.ce ? String((row.ce as Record<string, unknown>).instrument_id ?? `${sym}${strike}CE`) : `${sym}${strike}CE`,
      peId: typeof row.pe === "object" && row.pe ? String((row.pe as Record<string, unknown>).instrument_id ?? `${sym}${strike}PE`) : `${sym}${strike}PE`,
    });
  }
  if (rows.length === 0) return null;

  const half = Math.max(2, Math.min(40, Math.floor(nearSpotCount)));
  const window = rows
    .sort((a, b) => Math.abs(a.strike - spot) - Math.abs(b.strike - spot))
    .slice(0, half)
    .sort((a, b) => a.strike - b.strike);

  const calls = window.map((r) => ({
    contract_symbol: r.ceId,
    strike: r.strike,
    last_price: r.ce.last,
    bid: r.ce.bid,
    ask: r.ce.ask,
    volume: r.ce.volume === null ? null : Math.round(r.ce.volume),
    open_interest: r.ce.oi === null ? null : Math.round(r.ce.oi),
    implied_volatility: r.ce.iv,
    in_the_money: r.strike < spot,
    expiration: chosen,
  }));
  const puts = window.map((r) => ({
    contract_symbol: r.peId,
    strike: r.strike,
    last_price: r.pe.last,
    bid: r.pe.bid,
    ask: r.pe.ask,
    volume: r.pe.volume === null ? null : Math.round(r.pe.volume),
    open_interest: r.pe.oi === null ? null : Math.round(r.pe.oi),
    implied_volatility: r.pe.iv,
    in_the_money: r.strike > spot,
    expiration: chosen,
  }));

  return {
    ok: true,
    market: "in_equity",
    source: `gateway_${payload.broker ?? "broker"}`,
    data: {
      ticker: sym,
      underlying_price: Number(spot.toFixed(2)),
      atm_strike: atmStrike,
      expiration: chosen,
      expirations,
      calls_count: calls.length,
      puts_count: puts.length,
      calls,
      puts,
    },
  };
}

export async function generateOptionsChain(ticker: string, expiration?: number, nearSpotCount = 12) {
  const sym = ticker.trim().toUpperCase() || "AAPL";
  const fromBroker = await buildBrokerChain(sym, expiration, nearSpotCount);
  if (fromBroker) return fromBroker;
  const { bars, source } = await loadMarketSeries(sym, 40);
  const spot = bars[bars.length - 1]?.close ?? 200;
  const nowSec = Math.floor(Date.now() / 1000);
  const expirations = [14, 30, 60, 90, 180].map((d) => nowSec + d * 86400);
  const chosenExp = expiration && expirations.includes(expiration) ? expiration : expirations[1];
  const daysToExp = Math.max(7, Math.round((chosenExp - nowSec) / 86400));
  const T = daysToExp / 365;
  const step = spot >= 500 ? 10 : spot >= 100 ? 5 : spot >= 25 ? 2.5 : 1;
  const atmStrike = Math.round(spot / step) * step;
  const half = Math.max(4, Math.min(20, Math.floor(nearSpotCount / 2)));

  const calls = [];
  const puts = [];
  const expDate = new Date(chosenExp * 1000).toISOString().slice(2, 10).replace(/-/g, "");

  for (let i = -half; i <= half; i++) {
    const strike = Number((atmStrike + i * step).toFixed(2));
    if (strike <= 0) continue;
    const moneyness = Math.log(strike / spot);
    const iv = Number(Math.max(0.14, 0.28 - 0.35 * moneyness + 0.55 * moneyness * moneyness).toFixed(4));
    const cPrice = bsmPriceAndGreeks("call", spot, strike, T, 0.045, iv).price;
    const pPrice = bsmPriceAndGreeks("put", spot, strike, T, 0.045, iv).price;
    const spreadC = Math.max(0.02, cPrice * 0.03);
    const spreadP = Math.max(0.02, pPrice * 0.03);
    const volBase = Math.max(15, Math.round(2400 * Math.exp(-Math.abs(i) * 0.32)));

    calls.push({
      contract_symbol: `${sym}${expDate}C${String(Math.round(strike * 1000)).padStart(8, "0")}`,
      strike,
      last_price: Number(cPrice.toFixed(2)),
      bid: Number(Math.max(0.01, cPrice - spreadC / 2).toFixed(2)),
      ask: Number((cPrice + spreadC / 2).toFixed(2)),
      volume: volBase,
      open_interest: volBase * 4,
      implied_volatility: iv,
      in_the_money: strike < spot,
      expiration: chosenExp,
    });

    puts.push({
      contract_symbol: `${sym}${expDate}P${String(Math.round(strike * 1000)).padStart(8, "0")}`,
      strike,
      last_price: Number(pPrice.toFixed(2)),
      bid: Number(Math.max(0.01, pPrice - spreadP / 2).toFixed(2)),
      ask: Number((pPrice + spreadP / 2).toFixed(2)),
      volume: Math.round(volBase * 0.85),
      open_interest: Math.round(volBase * 3.6),
      implied_volatility: Number((iv + 0.012).toFixed(4)),
      in_the_money: strike > spot,
      expiration: chosenExp,
    });
  }

  return {
    ok: true,
    market: isIndianDisplaySymbol(sym) ? "in_equity" : "us_equity",
    source: source === "yahoo" ? "yahoo_derived" : "synthetic_bsm",
    data: {
      ticker: sym,
      underlying_price: Number(spot.toFixed(2)),
      atm_strike: atmStrike,
      expiration: chosenExp,
      expirations,
      calls_count: calls.length,
      puts_count: puts.length,
      calls,
      puts,
    },
  };
}
