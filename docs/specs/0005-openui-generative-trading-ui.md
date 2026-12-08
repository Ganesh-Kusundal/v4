# 0005. OpenUI generative trading UI inside vibe trading chat

**Date**: 2026-12-06
**Status**: Accepted

## Summary

This design adds streaming generative trading UI inside the `vibe-trading` AI chat using `@openuidev/lang-core` and `@openuidev/react-lang`. Instead of replying only with static Markdown tables, the assistant can emit fenced `openui` blocks inline inside normal Markdown replies. A lean, custom `tradexLibrary` wraps our existing ECharts and React trading components so the model emits compact parameters (symbol, expiry, legs, run ID) while verified market, options, and backtest numbers load from our BFF endpoints and stay faithful to the honest provenance rules in `0004-vibe-trading-unification.md`.

## Context

In `vibe-trading`, chat answers in `frontend/components/chat/MessageBubble.tsx` currently render through `ReactMarkdown` plus a few hardcoded cards (`RunCompleteCard`, `MandateProposalCard`, `MetricsCard`). At the same time, the frontend already contains 20+ production trading visualizations across `frontend/components/charts/` and `frontend/components/options/` (candlesticks, options payoff diagrams, Greeks cards, option chain tables, volatility surfaces, equity curves, and drawdown panels).

OpenUI (`thesysdev/openui`) provides a framework agnostic, streaming first language (OpenUI Lang 1.0) that uses roughly 67% fewer tokens than JSON UI schemas, generates system prompts directly from Zod component schemas, and supports local reactive `$variables` and `@functions` so users can adjust sliders or inputs without triggering another LLM call. Both `@openuidev/lang-core` and `@openuidev/react-lang` run cleanly on our existing Node 22, React 19, Vite 8, and Express 4 stack without Next.js or any Thesys cloud account.

## Requirements

**User stories**:
- As a trader in AI chat, I want the assistant to render live candlestick charts with technical overlays inline alongside written analysis so I can inspect price structure without leaving the conversation.
- As an options trader, I want the assistant to render an interactive payoff diagram, Greeks summary, option chain, or volatility surface with spot and IV shift sliders that recompute in the browser without waiting for another LLM roundtrip.
- As a quant researcher, I want the assistant to render backtest equity curves, drawdown panels, and summary metrics bound directly to a verified `run_id` so chat visuals match `BacktestingLab` with zero discrepancy.
- As an operator, I want malformed model output or missing market feeds to fall back cleanly to readable Markdown or an explicit `unavailable` state rather than crashing the message bubble or inventing prices.

**Acceptance criteria**:
- **AC-1**: `vibe-trading/package.json` installs `@openuidev/lang-core`, `@openuidev/react-lang`, and `zod` (v4), with zero Next.js or Thesys Cloud dependency, and `npm run lint` plus `npm run build` pass cleanly.
- **AC-2**: A lean `tradexLibrary` exposes 6 Tailwind layout and input primitives (`Col`, `Row`, `Card`, `Badge`, `Slider`, `Table`) plus 6 data bound trading widgets (`CandlestickWidget`, `OptionsPayoffWidget`, `GreeksWidget`, `OptionsChainWidget`, `VolSurfaceWidget`, `BacktestSummaryWidget`) styled with `vibe-trading` light and dark tokens.
- **AC-3**: Chat messages in `MessageBubble.tsx` split content into Markdown segments and fenced ```` ```openui ```` blocks; OpenUI blocks stream progressively via `<Renderer>` and fall back automatically to `MarkdownContent` (or a compact raw preview) on parse errors or error boundary catches.
- **AC-4**: Trading widgets never trust LLM invented OHLCV bars or backtest series; they fetch verified data from `vibe-trading` BFF routes (`GET /api/market/candles`, `POST /options/payoff`, `GET /options/chain`, `POST /options/volatility-surface`, `GET /runs/:id`) and render an explicit `unavailable` badge when upstream feeds or runs are missing.
- **AC-5**: Options payoff and Greeks widgets support reactive OpenUI `$variables` (`$spotShiftPct`, `$ivShiftPct`, `$daysElapsed`) bound to `Slider` controls, recomputing payoff and Greeks live via debounced `POST /options/payoff` or pure client math without invoking the LLM again.
- **AC-6**: Direct OpenRouter and Gemini chat flows in `geminiAgent.ts` inject a compact, generated OpenUI prompt addendum (only when interactive UI mode is enabled) containing component signatures, strict data rules, and 3 worked trading examples.
- **AC-7**: Core fixed pages (`Dashboard`, `IntradayEdge`, `OptionsLab`, `BacktestingLab`, `Portfolio`) remain untouched hand crafted React screens; OpenUI is scoped strictly to the AI Agent chat surface.

## Options considered

### Option 1: Hybrid Markdown plus fenced `openui` blocks with a lean custom `tradexLibrary`

Keep `MessageBubble.tsx` rendering prose via `ReactMarkdown` and detect fenced ```` ```openui ```` blocks to stream through `@openuidev/react-lang`. Define 6 Tailwind layout/input primitives and wrap our existing trading charts with Zod schemas. Run directly on OpenRouter and Gemini.

**Pros**:
- Mixes natural written analysis with interactive trading charts in one reply.
- Safe fallback: if a direct OpenRouter or Gemini model emits broken syntax, only that block falls back and the prose stays intact.
- Small system prompt (~1.2k tokens) and exact dark/light Tailwind theme match with `vibe-trading`.

**Cons**:
- Requires a small Markdown fence splitter in `MessageBubble.tsx` that handles incomplete streaming fences cleanly.

### Option 2: Full message OpenUI mode extending `@openuidev/intelligent-ui-library`

Make every assistant reply a pure OpenUI Lang program and install `@openuidev/intelligent-ui-library` (30+ primitives and 59 built in `@functions`), extending it with our trading widgets.

**Pros**:
- Ready made layout, chart, and table primitives with built in data transforms (`@GroupBy`, `@MovingAvg`, `@Stats`).

**Cons**:
- Large system prompt increases latency and syntax error rate on direct OpenRouter/Gemini models without Thesys Gateway auto repair.
- Ships separate CSS tokens that clash with `vibe-trading` Tailwind styling.
- Every simple text answer pays OpenUI framing overhead.

### Option 3: Route through Thesys OpenUI Cloud Gateway

Use `THESYS_API_KEY` against `https://api.thesys.dev/v1/embed` for server side OpenUI Lang validation and repair.

**Pros**:
- Server side syntax correction reduces malformed UI blocks.

**Cons**:
- Introduces an external third party dependency and separate billing/key management outside our existing OpenRouter and Gemini setup.

## Decision

**Chosen option**: Option 1: Hybrid Markdown plus fenced `openui` blocks with a lean custom `tradexLibrary`

Direct OpenRouter and Gemini remain the only LLM backends, with zero external cloud lock in. All Phase 1 trading widgets wrap existing `vibe-trading` chart components and fetch verified data from our BFF endpoints.

## Rationale

Option 1 gives traders interactive candlestick, options, and backtest UI inside chat while protecting our two hardest invariants: zero fabricated market numbers (`0004-vibe-trading-unification.md` AC-4) and zero breakage on direct OpenRouter or Gemini models. Because we already own ECharts and React implementations for every Phase 1 chart, thin data bound wrappers deliver high visual value with minimal new code.

## Feature design

### Component catalog (`tradexLibrary`)

Every trading widget accepts lightweight parameters and resolves its own data from the BFF, with a loading skeleton and an explicit `unavailable` state on missing feeds.

| OpenUI Name | Wraps Existing Component | Zod Props (LLM Emits) | Data Source |
|---|---|---|---|
| `Col`, `Row`, `Card`, `Badge`, `Table` | Lean Tailwind primitives | layout children, gap, title, label, variant, columns/rows | Inline layout only |
| `Slider` | Lean Tailwind range input | `value` (`$var`), `min`, `max`, `step`, `label`, `unit` | Local OpenUI `$state` |
| `CandlestickWidget` | `CandlestickChart.tsx` | `symbol`, `range` (`1M`/`3M`/`6M`/`1Y`), `interval` (`1d`/`15m`/`5m`), `overlays` (optional array), `height` | `GET /api/market/candles` (backed by `loadMarketSeries`) |
| `OptionsPayoffWidget` | `OptionsPayoffChart.tsx` | `underlying`, `spot`, `expiry`, `legs[]` (`side`, `type`, `strike`, `qty`, `premium`), `spotShiftPct` (`$var`), `ivShiftPct` (`$var`) | `POST /options/payoff` (debounced on slider change) |
| `GreeksWidget` | `GreeksCards.tsx` | `underlying`, `spot`, `expiry`, `legs[]`, `spotShiftPct` (`$var`), `ivShiftPct` (`$var`) | Shared cached response from `POST /options/payoff` |
| `OptionsChainWidget` | `OptionsChainTable.tsx` | `ticker`, `expiry` (optional), `strikeWindow` (default 8 around ATM) | `GET /options/chain` |
| `VolSurfaceWidget` | `VolatilitySurfaceGrid.tsx` | `ticker`, `spot`, `expiries` (optional) | `POST /options/volatility-surface` |
| `BacktestSummaryWidget` | `EquityChart.tsx`, `RiskDrawdownPanel.tsx`, `MetricsCard.tsx` | `runId`, `sections` (`metrics`, `equity`, `drawdown`) | `GET /runs/:id` |

### Value sourcing

| Action | Value produced or displayed | Source |
|---|---|---|
| Render `CandlestickWidget` | OHLCV bars, volume, MA/EMA/BOLL overlays, provenance badge | `GET /api/market/candles` via `loadMarketSeries` (`tradex_gateway` then Core Parquet lake, else `unavailable`) |
| Render `OptionsPayoffWidget` and `GreeksWidget` | Expiry P&L curve, breakevens, net delta/gamma/theta/vega | `POST /options/payoff` (`optionsMath.ts`), recomputed on slider change |
| Render `OptionsChainWidget` | Calls/puts strikes, OI, IV, LTP | `GET /options/chain` (`tradex_gateway` live chain, else `unavailable`) |
| Render `VolSurfaceWidget` | Strike x expiry IV grid | `POST /options/volatility-surface` |
| Render `BacktestSummaryWidget` | Equity series, drawdown series, Sharpe/CAGR/MaxDD | `GET /runs/:id` (Core `BacktestEngine` run record) |

### Streaming fence parser (`parseHybridMessage.ts`)

1. Scan the incoming assistant message string for fenced blocks opening with ```` ```openui ```` and closing with ```` ``` ````.
2. Emit an ordered list of segments: `{ kind: "markdown", text }` or `{ kind: "openui", code, complete: boolean }`.
3. While streaming, an unclosed ```` ```openui ```` fence still streams its partial `code` into `<Renderer response={seg.code} library={tradexLibrary} isStreaming={!seg.complete} />` so the chart skeleton and layout appear progressively.
4. When `complete === true`, inspect OpenUI parser errors. If the block has fatal parse errors or throws inside an error boundary, render a graceful fallback (compact collapsible source + notice) without breaking surrounding Markdown.

### Backend prompt and endpoint additions

- **New thin endpoint**: `GET /api/market/candles?symbol=&range=&interval=` in `vibe-trading/backend/routes/marketRoutes.ts` calling `loadMarketSeries` and returning `{ symbol, source, fallback_reason, bars }` so `CandlestickWidget` has a clean, provenance aware OHLCV endpoint.
- **Shared library spec**: Keep the Zod schemas and component metadata in `vibe-trading/shared/openuiSpec.ts` (or generate JSON spec with `@openuidev/lang-core`) so the Express backend generates the exact system prompt from the same contract the React frontend renders.
- **Prompt budget and toggle**: Add an `interactiveUi` flag (default `true`, toggleable in chat settings) that appends the compact OpenUI prompt section plus 3 worked examples (candlestick lookup, interactive options strategy with `$spotShiftPct`/`$ivShiftPct` sliders, and backtest `runId` summary) to the system prompt in `geminiAgent.ts`.

### Key invariants

- No trading widget accepts raw price arrays from the LLM; all market and backtest series come from verified BFF endpoints.
- Every data bound widget displays its data provenance (`gateway`, `datalake`, or `unavailable`) using `isSyntheticMarketRow` / `liveText` conventions from spec `0004`.
- OpenUI blocks never trigger broker order submission; order proposals remain out of scope for Phase 1 and will bind strictly to `OrderProposal` confirmation tokens (`POST /api/orders/confirm`) in a later phase.
- Defensive prop coercion: because LLM output can occasionally pass a string where a number or array is expected, every wrapper validates/coerces props defensively and never throws during render.

## Build plan (Tracer Bullet slices)

- **Phase 0: Dependencies, shared spec, and hybrid fence renderer**: Install `@openuidev/lang-core`, `@openuidev/react-lang`, and `zod` in `vibe-trading/package.json`. Add `parseHybridMessage.ts` (with unit tests for streaming partial fences, multiple blocks, and malformed syntax), lean Tailwind primitives (`Col`, `Row`, `Card`, `Badge`, `Slider`, `Table`), and dual mode rendering + error boundary in `MessageBubble.tsx`. Satisfies AC-1 and AC-3.
- **Phase 1: First end to end trading widget (`CandlestickWidget`) + prompt wiring**: Add `GET /api/market/candles` in `marketRoutes.ts` backed by `loadMarketSeries`. Implement `CandlestickWidget` wrapping `CandlestickChart.tsx` with loading and `unavailable` states. Wire `generateSystemPrompt` + worked examples into `geminiAgent.ts` behind the `interactiveUi` flag. Verify a real chat prompt (*"Show RELIANCE 6M candlestick with EMA20"*) streams and renders live. Satisfies AC-4 and AC-6.
- **Phase 2: Interactive Options Lab widgets (`OptionsPayoffWidget`, `GreeksWidget`, `OptionsChainWidget`, `VolSurfaceWidget`)**: Wrap `OptionsPayoffChart.tsx`, `GreeksCards.tsx`, `OptionsChainTable.tsx`, and `VolatilitySurfaceGrid.tsx`. Wire reactive `$spotShiftPct` and `$ivShiftPct` sliders with debounced `POST /options/payoff` sharing a client query cache between payoff and Greeks cards. Verify slider drag recomputes curves and Greeks live with zero LLM calls. Satisfies AC-2 and AC-5.
- **Phase 3: Backtest & Risk widget (`BacktestSummaryWidget`) + verification tests**: Wrap `EquityChart.tsx`, `RiskDrawdownPanel.tsx`, and `MetricsCard.tsx` bound to `GET /runs/:id`. Add Vitest tests covering fence parsing, prop coercion, `unavailable` rendering, and fallback on invalid OpenUI Lang. Confirm `npm run lint`, `npm run build`, and existing chat tests pass. Satisfies AC-2, AC-4, and AC-7.

## Consequences

This plan turns `vibe-trading` chat into an interactive trading copilot using the exact charts we already maintain, while keeping the system prompt small and resilient on direct OpenRouter and Gemini models. The main tradeoff is maintaining a thin wrapper layer (`tradexLibrary`) when existing chart props evolve, which is kept low cost by sharing Zod schemas and scoping Phase 1 to 6 high value widgets.

## Follow up

- **Phase 4 (after spec 0004 Phase 5)**: Add `OrderProposalWidget` using OpenUI typed actions wired to `POST /api/orders/confirm` (`confirmation_token` + `Idempotency-Key`).
- **Live L2 Depth widget**: Add `OrderBookWidget` bound to `/ws/ticks` once spec 0004 Phase 3 WebSocket relay is live.
