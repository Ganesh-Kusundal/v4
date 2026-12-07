/**
 * Shared OpenUI Generative Trading UI specification and system prompt builder.
 *
 * Used by both the backend agent prompt builder (`geminiAgent.ts`) and
 * frontend component library (`tradexLibrary.ts`) so the LLM prompt signatures
 * stay locked to the exact React components rendered in `MessageBubble.tsx`.
 */

export const OPENUI_COMPONENT_NAMES = [
  "Col",
  "Row",
  "Card",
  "Badge",
  "Slider",
  "Table",
  "CandlestickWidget",
  "OptionsPayoffWidget",
  "GreeksWidget",
  "OptionsChainWidget",
  "VolSurfaceWidget",
  "BacktestSummaryWidget",
] as const;

export type OpenUiComponentName = (typeof OPENUI_COMPONENT_NAMES)[number];

export interface OpenUiPromptOptions {
  interactiveUi?: boolean;
}

export function hasOpenUiFence(text: string): boolean {
  return /```openui(?:-lang)?\b/i.test(text);
}

export interface AutoOpenUiToolEntry {
  tool: string;
  status: string;
  arguments?: Record<string, string>;
  preview?: string;
}

function inferRangeFromHistoryArgs(args?: Record<string, string>): "1M" | "3M" | "6M" | "1Y" | "ALL" {
  if (!args) return "6M";
  const rawDays = Number(args.days);
  if (Number.isFinite(rawDays) && rawDays > 0) {
    if (rawDays <= 30) return "1M";
    if (rawDays <= 90) return "3M";
    if (rawDays <= 180) return "6M";
    if (rawDays <= 300) return "1Y";
    return "ALL";
  }
  if (args.start_date && args.end_date) {
    const startMs = Date.parse(args.start_date);
    const endMs = Date.parse(args.end_date);
    if (Number.isFinite(startMs) && Number.isFinite(endMs) && endMs > startMs) {
      const calDays = (endMs - startMs) / (1000 * 60 * 60 * 24);
      if (calDays <= 35) return "1M";
      if (calDays <= 100) return "3M";
      if (calDays <= 190) return "6M";
      if (calDays <= 375) return "1Y";
      return "ALL";
    }
  }
  return "6M";
}

/**
 * Deterministic fallback when the LLM calls market/options/backtest tools
 * without emitting an inline ```openui-lang block in its prose response.
 */
export function buildAutoOpenUiBlockFromTools(
  toolTrail: AutoOpenUiToolEntry[],
  runId?: string,
): string {
  const statements: string[] = [];
  const rootIds: string[] = [];

  const seenSymbols = new Set<string>();
  let chartIdx = 0;
  let chainAdded = false;

  for (const entry of toolTrail) {
    if (entry.status !== "ok") continue;
    const args = entry.arguments;
    if (entry.tool === "get_history" && chartIdx < 2) {
      const symbol = String(args?.symbol ?? "").trim();
      const key = symbol.toUpperCase();
      if (symbol && !seenSymbols.has(key)) {
        seenSymbols.add(key);
        chartIdx += 1;
        const id = `chart${chartIdx}`;
        const range = inferRangeFromHistoryArgs(args);
        rootIds.push(id);
        statements.push(
          `${id} = CandlestickWidget(${JSON.stringify(symbol)}, ${JSON.stringify(range)}, "1d", 400)`,
        );
      }
    } else if (entry.tool === "screen_universe_momentum" && chartIdx < 2 && entry.preview) {
      const match = /:\s*([A-Z0-9.\-&]+)\(/.exec(entry.preview);
      const topSymbol = match?.[1]?.trim();
      const range = inferRangeFromHistoryArgs(
        args?.lookback_days ? { days: args.lookback_days } : undefined,
      );
      if (topSymbol && !seenSymbols.has(topSymbol)) {
        seenSymbols.add(topSymbol);
        chartIdx += 1;
        const id = `chart${chartIdx}`;
        rootIds.push(id);
        statements.push(
          `${id} = CandlestickWidget(${JSON.stringify(topSymbol)}, ${JSON.stringify(range)}, "1d", 400)`,
        );
      }
    } else if (entry.tool === "get_options_chain" && !chainAdded) {
      const ticker = String(args?.ticker ?? args?.symbol ?? "").trim();
      if (ticker) {
        chainAdded = true;
        rootIds.push("chain1");
        statements.push(`chain1 = OptionsChainWidget(${JSON.stringify(ticker)})`);
      }
    }
  }

  const trimmedRunId = typeof runId === "string" ? runId.trim() : "";
  if (trimmedRunId) {
    rootIds.push("bt1");
    statements.push(
      `bt1 = BacktestSummaryWidget(${JSON.stringify(trimmedRunId)}, ["metrics", "equity", "drawdown"])`,
    );
  }

  if (rootIds.length === 0) return "";

  return [
    "```openui-lang",
    `root = Col([${rootIds.join(", ")}], "md")`,
    ...statements,
    "```",
  ].join("\n");
}

/**
 * Compact (~1.1k token) OpenUI Lang 1.0 addendum appended to the chat system
 * prompt when interactive UI mode is enabled.
 */
export function buildOpenUiPromptAddendum(opts: OpenUiPromptOptions = {}): string {
  const enabled = opts.interactiveUi !== false;
  if (!enabled) return "";

  return `
## Interactive Trading UI (OpenUI Lang 1.0 — Inline Mode)

ALWAYS embed an inline \`\`\`openui-lang block whenever your answer covers price history, price change, returns, trends, technicals, options strategies/payoffs/Greeks, option chains, volatility surfaces, or backtest runs. Keep written explanation in Markdown outside the fence, and put only OpenUI Lang statements inside the fence.

### Strict Rules
1. **NEVER invent market data**: Do NOT write raw OHLCV candle arrays, option chain numbers, or equity curves into OpenUI props. Emit only parameters (\`symbol\`, \`range\`, \`interval\`, \`ticker\`, \`expiry\`, \`legs\`, \`runId\`) so the widget fetches verified data from the backend.
2. **Root statement**: Every \`\`\`openui-lang block MUST start with \`root = Col([...])\` or \`root = Card(...)\`. Define referenced statements below or above \`root\`.
3. **Positional arguments**: OpenUI Lang uses positional arguments matching the exact parameter order below. Omit trailing optional arguments or pass \`null\`.
4. **Reactive sliders**: Declare state variables at the top (e.g. \`$spotShiftPct = 0\`) and pass them to \`Slider($spotShiftPct, min, max, step, label, unit)\` and to \`OptionsPayoffWidget\` / \`GreeksWidget\` so users can run what-if sensitivity live in the browser.

### Component Signatures

#### Layout & Input Primitives
- \`Col(children: Component[], gap?: "sm" | "md" | "lg")\` — vertical stack
- \`Row(children: Component[], gap?: "sm" | "md" | "lg")\` — responsive horizontal row
- \`Card(title: string, children: Component[], subtitle?: string)\` — bordered card container
- \`Badge(label: string, tone?: "neutral" | "positive" | "negative" | "warning")\` — compact status badge
- \`Slider(value: $var, min: number, max: number, step: number, label: string, unit?: string)\` — interactive reactive slider bound to a \`$var\`
- \`Table(columns: string[], rows: (string | number)[][], caption?: string)\` — compact tabular comparison

#### Data-Bound Trading Widgets
- \`CandlestickWidget(symbol: string, range?: "1M" | "3M" | "6M" | "1Y" | "ALL", interval?: "1d" | "15m" | "5m", height?: number)\`
  Renders live/datalake OHLCV candlestick chart with MA/EMA/BOLL overlays and volume/RSI/MACD sub-panels.
- \`OptionsPayoffWidget(underlying: string, spot: number, expiryDays: number, legs: { option_type: "call" | "put", strike: number, qty: number, premium?: number }[], spotShiftPct?: number, ivShiftPct?: number, height?: number)\`
  Renders expiry P&L curve and breakevens via backend Black-Scholes engine. Positive \`qty\` = long, negative \`qty\` = short.
- \`GreeksWidget(underlying: string, spot: number, expiryDays: number, legs: { option_type: "call" | "put", strike: number, qty: number, premium?: number }[], spotShiftPct?: number, ivShiftPct?: number)\`
  Renders net Delta, Gamma, Theta, Vega, and Rho cards synced with \`OptionsPayoffWidget\`.
- \`OptionsChainWidget(ticker: string, expiry?: number, strikeWindow?: number)\`
  Renders ATM-centered Calls & Puts chain table (strike, LTP, bid/ask, OI, IV). \`expiry\` is optional epoch seconds.
- \`VolSurfaceWidget(ticker: string, spot: number, expiries?: number[], observations?: { strike: number, time_to_expiry: number, implied_volatility: number }[])\`
  Renders strike × expiry implied volatility surface grid. \`observations\` is optional (auto-sampled from chain when omitted).
- \`BacktestSummaryWidget(runId: string, sections?: ("metrics" | "equity" | "drawdown")[])\`
  Renders verified backtest metrics, equity/drawdown curve, and top drawdown episodes for an existing \`runId\`.

### Worked Examples

Example 1 — Candlestick Lookup:
\`\`\`openui-lang
root = Col([chart], "md")
chart = CandlestickWidget("NSE:RELIANCE", "6M", "1d", 420)
\`\`\`

Example 2 — Interactive Options Strategy with Live Sliders:
\`\`\`openui-lang
$spotShiftPct = 0
$ivShiftPct = 0
legs = [{ option_type: "call", strike: 24500, qty: -1 }, { option_type: "put", strike: 24500, qty: -1 }, { option_type: "call", strike: 24800, qty: 1 }, { option_type: "put", strike: 24200, qty: 1 }]
root = Card("NIFTY Iron Butterfly What-If", [controls, payoff, greeks], "Drag sliders to stress spot and implied volatility")
controls = Row([spotSlider, ivSlider], "md")
spotSlider = Slider($spotShiftPct, -8, 8, 0.5, "Spot Shift", "%")
ivSlider = Slider($ivShiftPct, -15, 15, 1, "IV Shift", "%")
payoff = OptionsPayoffWidget("NIFTY", 24500, 7, legs, $spotShiftPct, $ivShiftPct, 320)
greeks = GreeksWidget("NIFTY", 24500, 7, legs, $spotShiftPct, $ivShiftPct)
\`\`\`

Example 3 — Backtest Run Summary:
\`\`\`openui-lang
root = Col([bt], "md")
bt = BacktestSummaryWidget("run_20261124_us_tech_momentum", ["metrics", "equity", "drawdown"])
\`\`\`
`.trim();
}
