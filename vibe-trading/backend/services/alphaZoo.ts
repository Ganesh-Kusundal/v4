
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

/**
 * Readiness is derived from lake coverage, never asserted: the lake in
 * this build is NSE-equity-only and no alpha universe (us_sp500, csi300,
 * hk_hsi, crypto_top20) is backed by it yet, so every universe reports
 * not-ready until real IC computation lands (Part D) with a coverage query.
 */
export function getAlphaReadiness() {
  const zooCounts: Record<string, number> = {};
  const universes = new Set<string>();
  for (const a of ALPHA_CATALOG) {
    zooCounts[a.zoo] = (zooCounts[a.zoo] ?? 0) + 1;
    for (const u of a.universe) universes.add(u);
  }
  return {
    universes: Object.fromEntries(
      [...universes].sort().map((u) => [u, { ready: false, reason: "no_lake_coverage" as const }]),
    ),
    zoo_counts: zooCounts,
  };
}

// No bench/compare execution: the previous implementation returned catalog
// constants plus deterministic jitter as measured IC/IR. Real computation
// over lake bars is Part D of the design-correction plan.
