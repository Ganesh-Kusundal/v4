# Simplify TradeX v4: remove the brain, then other unneeded parts

**Date:** 2026-12-26. **Status:** waiting for your go ahead. Nothing is deleted yet.

**Goal:** a smaller app that keeps everything you use: Intraday Edge, the chat agent, the core (brokers, market data and lake, orders, portfolio, risk, workspace and charts) and the internal features already built. The brain goes first. Other parts go only after you say so.

**Evidence** (four read only studies, 26 December 2026, in `docs/audits/2026-12/simplify/`):
`backend-map.md`, `brain-footprint.md`, `ui-map.md`, `removal-candidates.md`. The file lists live there; this plan does not repeat them.

## 1. What we learned from the stopped rewrite

- Where v4 holds hard-won knowledge (broker login and tokens, instrument files, contested symbols, the screens), a rewrite loses it or copies it back. So: clean v4 in place, one piece at a time, with tests around each piece first.
- A removal is only safe when the tests for what stays are run before and after, in the main checkout (the editable venv ignores worktrees: CLAUDE.md, standing lesson 1).
- A claim that something is "unused" must be checked by grep at the moment of deleting it, not taken from a report.
- One real fault found in v4: beta pairs closing prices by position, not by date, so it comes out near zero. Fix it as its own small change (section 6).

## 2. The app today, in numbers

| Area | Source lines (about) | Stays? |
|---|---|---|
| Chart and indicator API, analytics | 19,200 | yes |
| Market data and lake | 19,100 | yes |
| Execution, risk, portfolio | 16,500 | yes |
| Brokers (Dhan, Upstox, paper) | 13,600 | yes |
| Brain, rule sets, validation | 7,400 backend, 1,700 UI | **brain goes** |
| Strategy engine and scanner | 7,100 | yes (order path and chat use it) |
| Chat agent and MCP | 5,800 | yes |
| Intraday Edge | 3,600 | yes |
| Backtest and replay | 3,200 | engine stays; see section 5 |
| Product UI (`vibe-trading/frontend`) | 35,000 | yes, minus removed pages |

18 Python packages, no import cycles between them. The UI has 17 routes.

## 3. Rules for every phase

- Work on a new branch from `feat/trading-workspace-r1`. One commit per step. Never push without your word.
- Before the first step: a baseline run of the whole test suite and the frontend checks, saved to a file. A test that fails in the baseline is not blamed on the removal.
- After each step: the tests named for that step, then `tsc`, `vitest` and `lint-ui` for UI steps, and the schema snapshot test when routes change.
- After the last brain step: start the app in paper mode and open the Dashboard, Workspace, Intraday Edge, the chat agent and Portfolio.
- Do not touch runtime state: `runtime/brain/brain.sqlite` and its files stay on disk.
- Do not restart the launchd backend (`com.tradex.backend`, port 8000) without asking you.

## 4. Phase A: remove the brain

About 14,300 lines in 69 brain only files, about 20,000 with docs and generated files. Intraday Edge imports none of it. The chat agent loses four tools (`brain_list_runs`, `brain_get_run`, `rule_set_list`, `rule_set_get`); the stdio MCP server loses those and `rule_set_save`, `rule_set_validate`.

**Step 0 (you):** confirm `TRADEX_RULE_SETS` is not set in `.env.local` or the launchd service, and that no `tradex-brain` worker runs. If it is set, paper would silently stop trading those rule sets after the removal.

| Step | What goes | Proof |
|---|---|---|
| A1 UI | `/brain-lab` route, nav item, `BrainLab`, `components/brain`, `lib/brain.ts`, the brain block in `lib/api.ts`, brain i18n keys, brain UI tests | `tsc`, `vitest`, `lint-ui` |
| A2 Tools | the six brain tools, `brain_tools.py`, the then dead `MCP_ONLY` mechanism | `interfaces/tests`, `agent` tests |
| A3 API, CLI, research loop | `/api/brain/*` (9 paths, 26 schemas), the `tradex-brain` command, brain CLI, reviewer, runs, validate, `replay/brain*`, brain ledger and jobs, diagnostics; regenerate the API contract | schema snapshot test; replay, execution, domain, analytics, interfaces suites |
| A4 Boot and live | rule set loading in `boot()` and `tradex serve`, the `rule_sets` setting, the `ruleset:` branch in the safety surface, the loader, `bar_rollup`, rule set files and strategy, `rule_gate`, domain `rule_set` and `regime`, `market_data/regime` | runtime, config, strategy, replay, `trading/tests`; a paper start |
| A5 Docs | the rule set section of `CLAUDE.md`, brain plans and specs | grep for the old names |

**Kept on purpose, because others use them:** `domain/selector.py` and `market_data/intraday_selector.py` (the lake screener), `strategy/core/square_off.py`, `analytics/_round_trips.py`, `analytics/research_validity.py`, `BacktestEngine`, the strategy engine, `protective_request`.

**After the removal a leftover `TRADEX_RULE_SETS` makes the app refuse to start with one clear line.** Ignoring it silently is how a session ends up not trading what you think it trades.

**What you lose:** rule set trading in live and paper, the 5 minute and 15 minute roll-up in front of it, selector watchlist trading, and the brain lab. Plain strategy ids are not affected.

## 5. Phase B: other parts, in three groups

### B1. Remove now (nothing kept depends on them)

| Part | Lines (about) |
|---|---|
| Orphan UI: research journey page, old home page, `BacktestCharts`, `PortfolioCompatibilityBadge`, `cadence` | 1,000 |
| `benchmarks/` | 870 |
| `httputil/` | 45 |
| Unused UI packages: `motion`, `@fontsource/inter`, `@fontsource/jetbrains-mono` (check `@tailwindcss/vite` in the Vite config first) | none |
| Untracked leftovers: `vibe-trading/backend/services/marketData.ts`, `recent-changes.diff`, `pytest-of-apple/` | n/a |

### B2. Remove with small edits, if you agree

| Part | Lines (about) | Edit needed |
|---|---|---|
| Research artifacts page and routes | 1,350 | nav, router |
| Correlation page | 560 | nav, router |
| Stream replay and synthetic ticks (no UI caller) | 4,600 | stream handlers |
| DuckDB MCP server and its scanners (the SQL query layer stays) | 1,300 | service entry |
| Modules only tests import (`research_run_store`, `analytics/research/screen`, `lake_audit` helpers, `derivatives`, `features`, replay `shards` and `monte_carlo`, `safety_report_store`) | 2,500 | re-check each by grep first |

### B3. Your decision (my recommendation in brackets)

1. **Backtesting.** The chat agent can run a backtest and links to the run detail page. (Keep the engine, the run detail page and the chat tool. Remove the Backtesting Lab, Reports and Compare pages only if you do not open them: about 5,900 lines.)
2. **Options.** Options Lab page 3,900 lines, options backend 1,300, chat option widgets 1,800. The widgets look unreachable today: the backend never sends the events they wait for. (Remove the page and the widgets if you do not analyse options now; keep the options math in `analytics`.)
3. **Validation report gate.** It decides whether a strategy may trade live. After the brain goes, nothing writes reports, so every strategy reads "not evaluated". (Keep it in this pass. It is a safety control and costs nothing to leave.)
4. **Walk-forward and optimisation in `replay/`** (about 840 lines). Their only callers are brain or validation. (Keep until item 3 is decided.)
5. **Example strategies and scanners** (2,100 lines). Chat and the screener backtest use them. (Keep.)
6. **MCP for outside clients** (`tradex-agent` stdio server and `POST /api/mcp`, 1,550 lines). (Keep if you use TradeX tools from Claude Code or another client; otherwise remove.)
7. **Languages.** 11 locale files, about 23,700 lines; the kept screens are mostly English only. (English only, if you agree.)
8. **`deploy/`** (Docker, Prometheus; 3,400 lines). (Remove if you only run through launchd on this Mac.)
9. **Indicator golden fixtures** (92,000 lines, mostly JSON). They pin the indicators to the chart library. (Keep: they are the only proof the indicator math is right.)
10. **Old docs** (about 160,000 lines under `docs/`) **and `tmp/`** (1.7 GB, holds backups). (Move old docs to one archive folder; you check `tmp/` yourself before it is deleted, because that cannot be undone.)
11. **Chat order proposal card.** It never appears: no backend code sends its event. (Remove the card, or wire it, as its own task.)

## 6. Later, not part of this plan

- Fix beta (pair closes by date).
- Split the four largest files: `runtime/startup.py` (2,400 lines), `routes/lake_query.py` (2,300), `stream.py` (1,550), `chart.py` (1,200).
- One screener and one bar aggregator instead of four and five.
- More tests for the Dashboard and Intraday Edge screens, which are thinly tested today.

## 7. What "done" looks like

- The baseline tests that passed still pass, minus the tests deleted with the removed code.
- The app starts in paper mode and the kept screens work.
- `git grep -il brain` finds only history notes and `intraday_selector` comments.
- A short note in `CLAUDE.md` says what was removed and when.

## 8. Not checked while writing this plan

No tests, builds or servers were run for it. Line counts are estimates from file names. Whether the chat widgets are truly unreachable was read from code, not tried in a live chat. `.env.local` and the launchd unit were not read, which is why step 0 is yours.
