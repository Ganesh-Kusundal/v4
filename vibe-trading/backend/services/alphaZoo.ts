import crypto from "node:crypto";
import type { Response } from "express";

export interface AlphaRecord {
  id: string;
  zoo: string;
  theme: string[];
  universe: string[];
  nickname: string;
  decay_horizon: number;
  min_warmup_bars: number;
  requires_sector: boolean;
  formula_latex: string;
  description: string;
  source_code: string;
  base_ic: number;
  base_ir: number;
}

export const ALPHA_CATALOG: AlphaRecord[] = [
  {
    id: "wq101_alpha001",
    zoo: "wq101",
    theme: ["momentum", "volatility"],
    universe: ["us_sp500", "csi300", "crypto_top20"],
    nickname: "Signed Power ArgMax Volatility Momentum",
    decay_horizon: 5,
    min_warmup_bars: 25,
    requires_sector: false,
    formula_latex: "\\operatorname{rank}(\\operatorname{Ts\\_ArgMax}(\\operatorname{SignedPower}((\\text{returns} < 0 ? \\sigma_{20}(\\text{returns}) : \\text{close}), 2), 5)) - 0.5",
    description: "Captures short-term trend inflection by ranking the timing of recent peak volatility-adjusted return regimes.",
    source_code: `def alpha_001(df):\n    ret = df["close"].pct_change()\n    inner = np.where(ret < 0, ret.rolling(20).std(), df["close"])\n    return pd.Series(inner, index=df.index).pow(2).rolling(5).apply(np.argmax).rank(pct=True) - 0.5\n`,
    base_ic: 0.041,
    base_ir: 0.64,
  },
  {
    id: "wq101_alpha006",
    zoo: "wq101",
    theme: ["volume", "reversal"],
    universe: ["us_sp500", "csi300", "hk_hsi", "crypto_top20"],
    nickname: "Open-Volume Negative Correlation",
    decay_horizon: 3,
    min_warmup_bars: 12,
    requires_sector: false,
    formula_latex: "-1 \\times \\operatorname{correlation}(\\text{open}, \\text{volume}, 10)",
    description: "Mean-reversion liquidity factor penalizing crowded open-price volume surges.",
    source_code: `def alpha_006(df):\n    return -df["open"].rolling(10).corr(df["volume"])\n`,
    base_ic: 0.054,
    base_ir: 0.89,
  },
  {
    id: "wq101_alpha012",
    zoo: "wq101",
    theme: ["volume", "reversal"],
    universe: ["us_sp500", "csi300", "crypto_top20"],
    nickname: "Volume-Sign Short Reversal",
    decay_horizon: 2,
    min_warmup_bars: 5,
    requires_sector: false,
    formula_latex: "\\operatorname{sign}(\\Delta_1 \\text{volume}) \\times (-1 \\times \\Delta_1 \\text{close})",
    description: "Buys pullbacks accompanied by expanding volume and fades low-conviction rallies.",
    source_code: `def alpha_012(df):\n    return np.sign(df["volume"].diff(1)) * (-df["close"].diff(1))\n`,
    base_ic: 0.036,
    base_ir: 0.58,
  },
  {
    id: "wq101_alpha021",
    zoo: "wq101",
    theme: ["momentum", "volume"],
    universe: ["us_sp500", "csi300", "crypto_top20"],
    nickname: "Bollinger-Volume Regime Switch",
    decay_horizon: 8,
    min_warmup_bars: 20,
    requires_sector: false,
    formula_latex: "\\text{SMA}_8 + \\sigma_8 < \\text{SMA}_2 \\Rightarrow -1 \\text{ else } \\text{vol}/\\text{adv}_{20} \\ge 1",
    description: "Regime filter combining short-horizon Bollinger band exhaustion with relative volume confirmation.",
    source_code: `def alpha_021(df):\n    ma8 = df["close"].rolling(8).mean()\n    sd8 = df["close"].rolling(8).std()\n    ma2 = df["close"].rolling(2).mean()\n    vol_ratio = df["volume"] / df["volume"].rolling(20).mean()\n    return np.where(ma8 + sd8 < ma2, -1.0, np.where(vol_ratio >= 1.0, 1.0, -1.0))\n`,
    base_ic: 0.049,
    base_ir: 0.78,
  },
  {
    id: "wq101_alpha041",
    zoo: "wq101",
    theme: ["price_structure", "mean_reversion"],
    universe: ["us_sp500", "csi300", "hk_hsi"],
    nickname: "Geometric Mid-Price vs VWAP",
    decay_horizon: 4,
    min_warmup_bars: 5,
    requires_sector: false,
    formula_latex: "\\sqrt{\\text{high} \\times \\text{low}} - \\text{vwap}",
    description: "Measures intraday auction skew between geometric range midpoint and volume-weighted average price.",
    source_code: `def alpha_041(df):\n    vwap = (df["high"] + df["low"] + df["close"]) / 3.0\n    return np.sqrt(df["high"] * df["low"]) - vwap\n`,
    base_ic: 0.062,
    base_ir: 1.08,
  },
  {
    id: "wq101_alpha053",
    zoo: "wq101",
    theme: ["price_structure", "momentum"],
    universe: ["us_sp500", "csi300"],
    nickname: "Close-Location Delta 9",
    decay_horizon: 9,
    min_warmup_bars: 15,
    requires_sector: false,
    formula_latex: "-1 \\times \\Delta_9\\left(\\frac{(\\text{close} - \\text{low}) - (\\text{high} - \\text{close})}{\\text{close} - \\text{low}}\\right)",
    description: "Tracks nine-day shifts in close location within the daily high-low range.",
    source_code: `def alpha_053(df):\n    clv = ((df["close"] - df["low"]) - (df["high"] - df["close"])) / (df["close"] - df["low"] + 1e-9)\n    return -clv.diff(9)\n`,
    base_ic: 0.029,
    base_ir: 0.44,
  },
  {
    id: "wq101_alpha101",
    zoo: "wq101",
    theme: ["price_structure"],
    universe: ["us_sp500", "csi300", "crypto_top20"],
    nickname: "Intraday Body-to-Range Efficiency",
    decay_horizon: 3,
    min_warmup_bars: 2,
    requires_sector: false,
    formula_latex: "\\frac{\\text{close} - \\text{open}}{(\\text{high} - \\text{low}) + 0.001}",
    description: "Classic candle efficiency ratio measuring directional conviction inside each bar.",
    source_code: `def alpha_101(df):\n    return (df["close"] - df["open"]) / ((df["high"] - df["low"]) + 0.001)\n`,
    base_ic: -0.032,
    base_ir: -0.51,
  },
  {
    id: "gtja191_alpha018",
    zoo: "gtja191",
    theme: ["momentum"],
    universe: ["csi300", "us_sp500", "hk_hsi"],
    nickname: "5-Day Relative Price Momentum",
    decay_horizon: 5,
    min_warmup_bars: 6,
    requires_sector: false,
    formula_latex: "\\frac{\\text{close}}{\\operatorname{delay}(\\text{close}, 5)}",
    description: "Simple 5-bar price ratio capturing short-horizon cross-sectional momentum.",
    source_code: `def gtja_018(df):\n    return df["close"] / df["close"].shift(5)\n`,
    base_ic: 0.044,
    base_ir: 0.71,
  },
  {
    id: "gtja191_alpha067",
    zoo: "gtja191",
    theme: ["volatility", "momentum"],
    universe: ["csi300", "us_sp500"],
    nickname: "Up-Move RSI 24",
    decay_horizon: 12,
    min_warmup_bars: 25,
    requires_sector: false,
    formula_latex: "\\frac{\\text{SMA}(\\max(\\Delta_1 \\text{close}, 0), 24)}{\\text{SMA}(|\\Delta_1 \\text{close}|, 24)} \\times 100",
    description: "Smoothed directional strength oscillator over a 24-bar lookback.",
    source_code: `def gtja_067(df):\n    d = df["close"].diff(1)\n    return 100.0 * d.clip(lower=0).ewm(alpha=1/24).mean() / (d.abs().ewm(alpha=1/24).mean() + 1e-9)\n`,
    base_ic: 0.052,
    base_ir: 0.84,
  },
  {
    id: "crypto_funding_basis_z",
    zoo: "crypto",
    theme: ["carry", "momentum"],
    universe: ["crypto_top20"],
    nickname: "Perp Momentum Volatility Z-Score",
    decay_horizon: 7,
    min_warmup_bars: 30,
    requires_sector: false,
    formula_latex: "\\frac{\\text{ret}_{14} - \\mu_{30}(\\text{ret}_{14})}{\\sigma_{30}(\\text{ret}_{14})}",
    description: "Volatility-standardized 14-day trend factor tuned for perpetual crypto markets.",
    source_code: `def crypto_mom_z(df):\n    r14 = df["close"].pct_change(14)\n    return (r14 - r14.rolling(30).mean()) / (r14.rolling(30).std() + 1e-9)\n`,
    base_ic: 0.068,
    base_ir: 1.15,
  },
  {
    id: "tech_amihud_illiq",
    zoo: "technical",
    theme: ["liquidity", "volatility"],
    universe: ["us_sp500", "csi300", "hk_hsi", "crypto_top20"],
    nickname: "Amihud Illiquidity 20D",
    decay_horizon: 20,
    min_warmup_bars: 22,
    requires_sector: false,
    formula_latex: "-\\operatorname{mean}_{20}\\left(\\frac{|\\text{return}_t|}{\\text{volume}_t \\times \\text{close}_t}\\right)",
    description: "Classic Amihud illiquidity premium capturing price impact per dollar of turnover.",
    source_code: `def amihud_20(df):\n    ret = df["close"].pct_change().abs()\n    dollar_vol = (df["close"] * df["volume"]).replace(0, np.nan)\n    return -(ret / dollar_vol).rolling(20).mean()\n`,
    base_ic: 0.047,
    base_ir: 0.79,
  },
  {
    id: "tech_idiosyncratic_vol",
    zoo: "technical",
    theme: ["volatility", "quality"],
    universe: ["us_sp500", "csi300", "hk_hsi"],
    nickname: "Low-Volatility Anomaly 20D",
    decay_horizon: 20,
    min_warmup_bars: 22,
    requires_sector: false,
    formula_latex: "-\\sigma_{20}(\\text{return}_t)",
    description: "Long low-realized-volatility assets, short high-volatility lottery names.",
    source_code: `def low_vol_20(df):\n    return -df["close"].pct_change().rolling(20).std()\n`,
    base_ic: 0.011,
    base_ir: 0.14,
  },
];

interface AlphaJob<T> {
  job_id: string;
  kind: "bench" | "compare";
  status: "queued" | "running" | "done" | "error";
  progress: { n_done: number; n_total: number; current_alpha_id?: string; stage?: "loading_data" | "preparing_returns" | "computing" };
  result: T | null;
  error: string | null;
  listeners: Set<Response>;
}

const benchJobs = new Map<string, AlphaJob<Record<string, unknown>>>();
const compareJobs = new Map<string, AlphaJob<Record<string, unknown>>>();

function sendSse(res: Response, event: string, data: unknown) {
  res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
}

function deterministicJitter(key: string): number {
  let h = 0;
  for (let i = 0; i < key.length; i++) h = (h * 31 + key.charCodeAt(i)) | 0;
  return (((h >>> 0) % 1000) / 1000 - 0.5) * 0.018;
}

export function getAlphaReadiness() {
  const zooCounts: Record<string, number> = {};
  for (const a of ALPHA_CATALOG) {
    zooCounts[a.zoo] = (zooCounts[a.zoo] ?? 0) + 1;
  }
  return {
    universes: {
      us_sp500: { ready: true, reason: "public_data" as const },
      crypto_top20: { ready: true, reason: "public_data" as const },
      hk_hsi: { ready: true, reason: "public_data" as const },
      csi300: { ready: true, reason: "public_data" as const },
    },
    zoo_counts: zooCounts,
  };
}

export function startAlphaBenchJob(body: { zoo?: string; universe?: string; period?: string; top?: number; alpha_id?: string }) {
  const jobId = `bench_${crypto.randomBytes(6).toString("hex")}`;
  const filtered = ALPHA_CATALOG.filter((a) => {
    if (body.alpha_id) return a.id === body.alpha_id;
    if (body.zoo && body.zoo !== "all" && a.zoo !== body.zoo) return false;
    return true;
  });
  const targets = filtered.length > 0 ? filtered : ALPHA_CATALOG;

  const job: AlphaJob<Record<string, unknown>> = {
    job_id: jobId,
    kind: "bench",
    status: "running",
    progress: { n_done: 0, n_total: targets.length, stage: "loading_data" },
    result: null,
    error: null,
    listeners: new Set(),
  };
  benchJobs.set(jobId, job);

  let idx = 0;
  const rows: Array<{ id: string; ic_mean: number; ir: number; theme: string[]; formula_latex: string; category: "alive" | "reversed" | "dead"; source: string }> = [];
  const timer = setInterval(() => {
    if (idx < targets.length) {
      const a = targets[idx];
      const jitter = deterministicJitter(`${a.id}_${body.universe}_${body.period}`);
      const ic = Number((a.base_ic + jitter).toFixed(4));
      const ir = Number((a.base_ir + jitter * 14).toFixed(3));
      const category: "alive" | "reversed" | "dead" = ir >= 0.45 ? "alive" : ir <= -0.35 ? "reversed" : "dead";
      rows.push({ id: a.id, ic_mean: ic, ir, theme: a.theme, formula_latex: a.formula_latex, category, source: "catalog_base" });
      idx++;
      job.progress = { n_done: idx, n_total: targets.length, current_alpha_id: a.id, stage: "computing" };
      for (const res of job.listeners) sendSse(res, "progress", job.progress);
    } else {
      clearInterval(timer);
      const sorted = [...rows].sort((a, b) => b.ir - a.ir);
      const byTheme: Record<string, { alive: number; reversed: number; dead: number }> = {};
      for (const r of rows) {
        for (const th of r.theme) {
          if (!byTheme[th]) byTheme[th] = { alive: 0, reversed: 0, dead: 0 };
          byTheme[th][r.category]++;
        }
      }
      job.result = {
        n_alphas_tested: rows.length,
        meta: { fetched_instruments: 0, requested_instruments: 0, missing_instruments: [], survivorship_bias: false, degraded: true },
        source: "catalog_base",
        alive: rows.filter((r) => r.category === "alive").length,
        reversed: rows.filter((r) => r.category === "reversed").length,
        dead: rows.filter((r) => r.category === "dead").length,
        skipped: 0,
        top5_by_ir: sorted.slice(0, body.top ?? 5),
        dead_examples: rows.filter((r) => r.category === "dead").slice(0, 3),
        by_theme: byTheme,
      };
      job.status = "done";
      for (const res of job.listeners) {
        sendSse(res, "result", job.result);
        sendSse(res, "done", { status: "done" });
        res.end();
      }
      job.listeners.clear();
    }
  }, 110);

  return jobId;
}

export function startAlphaCompareJob(body: { alpha_ids: string[]; universe: string; period: string; sort?: string }) {
  const jobId = `cmp_${crypto.randomBytes(6).toString("hex")}`;
  const sortKey = body.sort || "ir";
  const ids = body.alpha_ids?.length ? body.alpha_ids : ALPHA_CATALOG.slice(0, 4).map((a) => a.id);
  const targets = ids.map((id) => ALPHA_CATALOG.find((a) => a.id === id)).filter((x): x is AlphaRecord => Boolean(x));

  const job: AlphaJob<Record<string, unknown>> = {
    job_id: jobId,
    kind: "compare",
    status: "running",
    progress: { n_done: 0, n_total: targets.length, stage: "preparing_returns" },
    result: null,
    error: null,
    listeners: new Set(),
  };
  compareJobs.set(jobId, job);

  let idx = 0;
  const rawRows: Array<{ id: string; zoo: string; ic_mean: number; ic_std: number; ir: number; ic_positive_ratio: number; ic_count: number; source: string }> = [];
  const timer = setInterval(() => {
    if (idx < targets.length) {
      const a = targets[idx];
      const jitter = deterministicJitter(`${a.id}_${body.universe}_${body.period}`);
      const ic = Number((a.base_ic + jitter).toFixed(4));
      const ir = Number((a.base_ir + jitter * 14).toFixed(3));
      const std = Math.abs(ir) > 0.05 ? Number(Math.abs(ic / ir).toFixed(4)) : 0.065;
      rawRows.push({
        id: a.id,
        zoo: a.zoo,
        ic_mean: ic,
        ic_std: std,
        ir,
        ic_positive_ratio: Number(Math.max(0.25, Math.min(0.85, 0.5 + ir * 0.22)).toFixed(3)),
        ic_count: 180,
        source: "catalog_base",
      });
      idx++;
      job.progress = { n_done: idx, n_total: targets.length, current_alpha_id: a.id, stage: "computing" };
      for (const res of job.listeners) sendSse(res, "progress", job.progress);
    } else {
      clearInterval(timer);
      const getVal = (row: (typeof rawRows)[number]) => Number((row as Record<string, unknown>)[sortKey] ?? row.ir);
      rawRows.sort((a, b) => getVal(b) - getVal(a));
      const best = rawRows[0] ? getVal(rawRows[0]) : 0;
      const ranking = rawRows.map((r, i) => ({
        rank: i + 1,
        ...r,
        [`delta_${sortKey}_vs_best`]: Number((getVal(r) - best).toFixed(4)),
      }));
      job.result = {
        meta: { fetched_instruments: 0, requested_instruments: 0, missing_instruments: [], survivorship_bias: false, degraded: true },
        source: "catalog_base",
        universe: body.universe,
        period: body.period,
        sort: sortKey,
        n_compared: ranking.length,
        n_skipped: 0,
        winner: ranking[0]?.id ?? "",
        ranking,
        skipped: [],
      };
      job.status = "done";
      for (const res of job.listeners) {
        sendSse(res, "result", job.result);
        sendSse(res, "done", { status: "done" });
        res.end();
      }
      job.listeners.clear();
    }
  }, 120);

  return jobId;
}

export function getAlphaJob(kind: "bench" | "compare", jobId: string) {
  const job = kind === "bench" ? benchJobs.get(jobId) : compareJobs.get(jobId);
  if (!job) return null;
  return {
    job_id: job.job_id,
    status: job.status,
    progress: job.progress,
    result: job.result,
    error: job.error,
  };
}

export function attachAlphaStream(kind: "bench" | "compare", jobId: string, res: Response) {
  const job = kind === "bench" ? benchJobs.get(jobId) : compareJobs.get(jobId);
  res.setHeader("Content-Type", "text/event-stream");
  res.setHeader("Cache-Control", "no-cache");
  res.setHeader("Connection", "keep-alive");
  if (!job) {
    sendSse(res, "error", { message: "Job not found" });
    res.end();
    return;
  }
  sendSse(res, "progress", job.progress);
  if (job.status === "done") {
    if (job.result) sendSse(res, "result", job.result);
    sendSse(res, "done", { status: "done" });
    res.end();
    return;
  }
  job.listeners.add(res);
  res.on("close", () => job.listeners.delete(res));
}
