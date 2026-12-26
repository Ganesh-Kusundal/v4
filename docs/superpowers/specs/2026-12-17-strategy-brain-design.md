# Strategy Brain — design

Date: 2026-12-17. Status: **draft for approval**. Nothing is built.
Plan: `docs/superpowers/plans/2026-12-17-strategy-brain.md`.

## 1. What this is

A research loop that improves a trading rule set over history, in the shape the
"AI trading brain" video describes, with the model kept out of every number:

1. trade a window of history with the rule set in force,
2. produce a diagnostic report of where it made and lost money,
3. ask a model for at most two testable changes, each a typed diff,
4. test each change on that window, which the model has not seen,
5. adopt the best one for the **next** window only if it clears a fixed rule,
6. log everything, roll forward, repeat,
7. at the end, judge the final rule set once on a holdout nobody touched.

The model proposes. Code decides. The model never places an order, computes an
indicator, or supplies a probability that is used for sizing.

It comes with a workspace page, **Brain Lab**, laid out in four panes (section 6).

## 2. Why

The video's loop is good for finding ideas and weak as evidence: rules rewritten
after one month chase noise, the same history is reused, and a model saying
"47% chance" is text, not a measurement. This app already has the machinery
that fixes each of those. It is not connected into a loop, and one key piece
(the promotion gate) cannot be run by anyone today.

## 3. What the app already has (checked in the tree, 2026-12-17)

| Need | State | Where |
|---|---|---|
| Walk-forward without leakage (purged, embargoed, warm; by date; multi-symbol) | exists | `replay/src/tradex_replay/walk_forward.py` |
| Parameter grid search | exists | `replay/src/tradex_replay/optimization.py` |
| "Best of N tries" correction (deflated Sharpe, parameter stability) | exists as functions; **not wired to the grid result** | `analytics/src/tradex_analytics/research_validity.py` |
| Promotion bar as code (six criteria, `passed` computed, never set) | exists | `analytics/src/tradex_analytics/validation_report.py` |
| Entry point: walk-forward → statistics → 2× cost stress → stored report | exists; **no caller outside tests** | `replay/src/tradex_replay/validation.py` |
| Report store, with `is_promotable(strategy_id)` | exists | `execution/src/tradex_execution/validation_report_store.py` |
| Backtest engine with fees, 5 bps slippage, cash floor, risk limits, sizing | exists; **no cost multiplier for the 2× stress** | `agent/src/tradex_agent/tools.py` (`build_backtest_engine`) |
| Rule blocks | `RegimeFilter`, `LossCooldown`, `TimeExit` | `strategy/src/tradex_strategy/core/components.py` |
| History | 1-minute NSE equity, 2022-01-03 → today, 427–511 symbols a year | `data/ohlcv/` |
| Model client (Anthropic / OpenAI / echo), stored provider keys | exists | `agent/src/tradex_agent/llm*.py`, `store.py` |
| Chart, trade markers, level lines, day replay | exists (Backtesting Lab) | `vibe-trading/frontend/components/{charts,backtest}/` |

The six criteria, all on out-of-sample data: `oos_sharpe >= 1.0`,
`oos_round_trips >= 100`, `oos_span_days >= 90`, `net_pnl_at_2x_costs > 0`,
`deflated_sharpe >= 0.0`, `param_stability_share_of_grid >= 0.60`.

One standing rule shapes the architecture: **no file under `interfaces/src` may
import `tradex_replay.validation`** (a test walks every file there). A route
that can produce a verdict can be asked for a passing one. So the loop runs in
a separate process and routes only read what it wrote, or leave it a request.

## 4. Goals, non-goals, anti-goals

**Goals**
- One command runs the whole loop over history and leaves an auditable ledger.
- A rule change takes effect only in the window after the one it was tested on,
  so the reported equity curve is made only of windows the rule set in force
  had never seen.
- A rule set is called promotable only by the existing six-criterion report,
  computed once on the holdout, with every candidate ever tried counted.
- Reproducible: same data, same starting rule set, same model replies → same
  ledger. Replies are stored; a run can be replayed from them.
- The video's survival rules: capital ₹10,00,000, a 20% drawdown ends the run
  ("out"), fees and slippage on every fill.
- A Brain Lab page where a person can read every cycle, and (last phase) drive
  the loop one step at a time.

**Non-goals**
- Options (selling or buying). The lake has equity bars only: no option chains,
  implied volatility or expiries. The profile buttons exist but are disabled
  with that reason. Options need their own data project first.
- January 2020. The lake starts 2022-01-03.
- Dhan MCP and Dhan Cloud. The app already has the data and the engine locally;
  "deploy" here means "promote to paper trading in this app", and that is a
  later, separate step.
- The model writing strategy code, or free-form conditions (approach B below).
- Position size from a measured win rate (Kelly). The proposer can change the
  risk fraction inside fixed bounds; edge-based sizing comes after the loop works.

**Anti-goals — it has failed if**
- a rule set can be marked promotable without passing the bar, or the bar can
  be changed from the loop or the page;
- a model reply affects a fill, a size or a statistic other than through a diff
  that validated against the menu;
- the holdout is read before the final step, or read twice.

## 5. Approaches

**A. Fixed menu (chosen — my call, not yet confirmed by you).** A rule set is
one existing strategy, its parameters, and a fixed set of switches the code
knows how to apply. The model changes values and flips switches; it cannot
invent a factor. Every proposal is runnable by construction, diffs are trivial
to audit, the build is small. The cost: "add rejection wicks" works only after
someone adds that switch.

**B. Free conditions.** A rule set is a list of `(indicator, operator, value)`
conditions the model can add or drop. Closest to the video. Needs a condition
evaluator with strict no-look-ahead rules, has a far larger search space (many
more false winners), and is about three times the build. Do it after A proves
the loop; the contract leaves room for it as one more field.

**C. Model writes strategy code.** Rejected: unreviewed code in the trading
path and nothing about a diff is checkable before running it.

### The menu (approach A)

| Field | Values | Meaning |
|---|---|---|
| `strategy_id` | `sma_cross`, `mean_reversion`, `bracket_breakout` | fixed per run (the profile) |
| `params` | that strategy's typed parameters | changed within a declared grid |
| `side` | `both`, `long`, `short` | which entries are allowed |
| `regime_filter` | `off`, `supertrend` | trade only with the regime |
| `vwap_side` | `off`, `with` | long only above session VWAP, short only below |
| `entry_window` | start and end time, IST | no new entries outside it |
| `gap_max_pct` | off, or 0.5–5.0 | skip the day for a symbol that gapped more |
| `min_rel_volume` | off, or 0.5–3.0 | skip entries on thin bars |
| `loss_cooldown_bars` | 0–30 | wait after a losing exit |
| `time_exit_bars` | 0–75 | close a trade open this long |
| `risk_fraction` | 0.0025–0.02 | capital risked per trade |

Hard rails are **not** in the menu and cannot be proposed: capital, the 20%
stop, fees, slippage, the 15:00 square-off, the windows, the bar.

## 6. Brain Lab — the page

Four panes, adapted from the layout you sent. Everything is read from the
ledger; the page computes nothing.

```
+----------------------------------------------------------------------------------+
| HEADER  Profile: [Baseline][Breakout][Mean reversion] (Options…: disabled)       |
|         Version: [v3 ▾] [compare with v2]   Capital ₹10,00,000 · Max DD 20% ·    |
|         Fees + slippage ON          [Run next slice] [Final validation] [Promote]|
+----------------+---------------------------------------------+-------------------+
| LEFT           | CENTER (tabs)                               | RIGHT             |
| Data           |  1. Decision graph                          | Slice scorecard   |
|  lake range    |  2. Replay chart                            |  net P&L, max DD, |
|  symbols, tf   |  3. Rule diff                               |  win rate,        |
|  model status  |                                             |  expectancy, PF, N|
| Constraints    |                                             | Diagnostics       |
|  (locked while |                                             |  loss clusters by |
|   a run exists)|                                             |  context          |
| Tried ideas    |                                             | Proposal cards    |
|  rejected list |                                             |  diagnosis,       |
|                |                                             |  hypothesis, diff |
|                |                                             |  [Test] [Discard] |
+----------------+---------------------------------------------+-------------------+
```

- **Header.** Profile picks the strategy for a *new* run. Version selector
  walks the adopted versions of the open run. The three constraint pills are
  read-only. Actions are disabled until the last phase; "Promote" stays
  disabled unless the stored report says promotable.
- **Left.** Lake coverage (first and last bar, symbol count), the run's symbols
  and timeframe, whether a model provider is configured. Constraints are
  editable only when starting a run. "Tried ideas" lists every rejected
  proposal with its reason — the same list the model is shown.
- **Center, tab 1: decision graph.** Left to right: Factors → Context →
  Regime → Setup → Action → Execution. Each node shows the rule-set value that
  governs it (for example `vwap_side: with`). The Action node shows, for each
  context in the open slice, what actually happened: trades taken, win rate,
  average win and loss, and **N**. These are measured counts, not model
  estimates; a context with N under 30 is greyed.
- **Center, tab 2: replay chart.** The existing chart and day replay, for one
  symbol and day of the open slice, plus two additions: markers for setups the
  rule set skipped, with the reason (`vwap_side`, `entry_window`, …), and
  shaded bands for the regime.
- **Center, tab 3: rule diff.** Two versions side by side, changed fields
  highlighted, and the raw JSON.
- **Right.** Scorecard for the open slice; the diagnostic table (worst
  contexts first); one card per proposal with the model's diagnosis, its
  hypothesis, the diff, the test result and the verdict.

What differs from the notes, and why: no Dhan MCP status (the app reads its own
lake); no "Deploy to Dhan Cloud" (non-goal); "action probabilities" are
measured frequencies with sample sizes; options profiles are visible but
disabled.

## 7. Architecture

```mermaid
flowchart LR
  subgraph UI["vibe-trading/frontend"]
    P[BrainLab page]
  end
  subgraph API["tradex_interfaces (routes)"]
    R[/GET /api/brain/* — read ledger/]
    J[/POST /api/brain/jobs — leave a request/]
  end
  subgraph W["tradex-brain process (tradex_agent)"]
    C[CLI: validate / run / worker]
    V[LLM reviewer]
    F[run function builder]
  end
  subgraph CORE["existing packages"]
    L[tradex_replay.brain — the loop]
    G[tradex_replay.validation — the gate]
    S[tradex_strategy RuleGate]
    A[tradex_analytics diagnostics]
    D[(Brain ledger + validation reports — SQLite)]
    K[(datalake — Parquet)]
  end
  P --> R --> D
  P --> J --> D
  C --> L
  C --> V
  L --> F --> S
  F --> K
  L --> A
  L --> G --> D
  L --> D
  V --> D
  C -. polls jobs .-> D
```

Why this shape:
- **The loop lives in `tradex_replay`**, beside the walk-forward and the gate it
  calls. It knows nothing about models: a proposer is a function it is handed.
- **The composition root is `tradex_agent`**, which already imports replay,
  analytics, execution, strategy and market data, and owns the model client.
  It gets a console script, `tradex-brain`. The `tradex` CLI cannot host it:
  it lives under `interfaces/src`.
- **Routes read the ledger** (an `execution` store, like the validation
  reports). To start work from the page, a route writes a *job row*; the
  `tradex-brain worker` process picks it up. A route can request a run; it can
  never compute or set a result.

### Adoption map — what goes where

| New thing | Package / file | Reuses |
|---|---|---|
| `RuleSet`, `RuleDiff`, the menu, hashing | `domain/src/tradex_domain/rule_set.py` | domain conventions (pure, frozen) |
| `RuleGate` strategy wrapper, records skipped setups | `strategy/src/tradex_strategy/core/rule_gate.py` | `RegimeFilter`, `LossCooldown`, `TimeExit`; same wrapper pattern as the square-off |
| Context labels, diagnostics, state table | `analytics/src/tradex_analytics/diagnostics.py` | round trips from `_round_trips.py` |
| Trial statistics over a list of Sharpes | call sites only | `research_validity.deflated_sharpe`, `param_stability_share_of_grid` |
| Ledger (runs, cycles, proposals, jobs) | `execution/src/tradex_execution/brain_ledger.py` | same SQLite file and style as `validation_report_store.py` |
| The loop: windows, cycle, adoption rule, "out", holdout | `replay/src/tradex_replay/brain.py` | `validation.generate_validation_report_by_date`, `optimization.grid_search` |
| Run-function builder, cost multiplier | `agent/src/tradex_agent/brain_runs.py`, `tools.build_backtest_engine` | `MarketWindowLoader`, `BacktestEngine`, `FeeCalculator` |
| Model reviewer | `agent/src/tradex_agent/brain_reviewer.py` | `ChatModel`, `get_chat_model`, provider keys |
| CLI and worker | `agent/src/tradex_agent/brain_cli.py` (+ script in `agent/pyproject.toml`) | — |
| Read and job routes | `interfaces/src/tradex_interfaces/routes/brain.py` | route conventions, `contracts/schema.json` |
| Page | `vibe-trading/frontend/pages/BrainLab.tsx`, `components/brain/*` | `CandlestickChart`, `ReplayPanel`, `MetricsCard`, `EquityChart` |

No new package. Layering is checked by `lint-imports`; if `replay` may not
import something the loop needs, that thing is passed in as a function.

## 8. Flows

### 8.1 Windows

```
2022-01 ────────────────────────────────────────────────────── 2026-12
|—— train 365d ——|— slice 1 —|— slice 2 —| … |— slice n —|—— holdout 180d ——|
                  95 days each, rolling                    never read until the end
```

About 13 slices on today's lake. Each slice is at least 90 calendar days, so a
single slice can satisfy the bar's span rule.

### 8.2 One cycle (slice k)

```mermaid
sequenceDiagram
  participant L as Loop
  participant E as Backtest engine
  participant A as Diagnostics
  participant M as Proposer (model)
  participant D as Ledger
  L->>E: run version in force on slice k (warm from earlier bars)
  E-->>L: fills, equity, skipped setups
  L->>D: record slice result (this is the reported performance)
  L->>L: stitched drawdown >= 20%? then run is OUT, stop
  L->>A: build diagnostics for slice k
  L->>M: diagnostics + tried ideas + menu
  M-->>L: up to 2 proposals (diagnosis, hypothesis, diff)
  L->>D: store prompt, reply, proposals (invalid or repeated: rejected, logged)
  loop each valid proposal
    L->>E: run candidate on slice k, at 1x and 2x costs
    L->>D: record result and its Sharpe as a trial
  end
  L->>L: adoption rule vs the version in force
  L->>D: adopt best passing candidate as version k+1, else keep; record reason
```

The version adopted at the end of slice k first trades in slice k+1. Candidate
scores on slice k are selection scores and are never reported as performance.

**Adoption rule** (all must hold, on slice k, against the version in force):
net P&L after costs is higher; max drawdown is not worse; at least 30 round
trips; net P&L at 2× costs is positive. Ties keep the version in force.

### 8.3 Final step

After the last slice, the version in force is run through the existing gate
once: train on the bars before the holdout, score on the holdout, with the
deflated Sharpe computed over **every candidate Sharpe the run recorded**. The
stored report decides `is_promotable`. The ledger marks the holdout as used;
a second request is refused.

### 8.4 Manual mode (last phase)

The page's buttons write job rows: `run_slice`, `test_proposal`, `final_validate`.
The worker performs the same loop steps one at a time. "Discard" computes
nothing, so the route writes it directly. Automatic and manual runs produce
the same ledger records.

## 9. Constraints and known limits

- Lake timestamps are IST-naive 1-minute bars; other timeframes are resampled.
- **Survivorship:** the universe file is today's Nifty 500, so 2022–2023
  results are flattered. The run summary states it. Fixing it needs historical
  index membership, which the app does not have.
- **Cost:** 1-minute bars × symbols × candidates × slices is heavy. Defaults:
  5-minute bars, 50 symbols. Every run records its wall time.
- **Luck:** many cycles over five years will find something by chance. The two
  defences are the cumulative trial count and the single-use holdout.
- **The bar is strict.** A run may end with nothing promotable. That is a result.
- Context labels use only bars at or before the entry bar.

## 10. Decisions I made (change any)

- Approach A, and the menu in section 5.
- Windows: train 365 days, slice 95 days, holdout 180 days.
- At most 2 proposals per cycle, each changing at most 2 fields.
- Default scope: intraday, 5-minute bars, 50 liquid symbols.
- Adoption rule in 8.2; minimum 30 round trips.
- "Out" at 20% drawdown of the stitched reported equity from ₹10,00,000.
- Model: whichever provider the agent is configured for; `echo` means the loop
  runs with the deterministic proposer.
- Names: "Strategy Brain", page "Brain Lab", command `tradex-brain`.
- Composition root in `tradex_agent`; ledger in `tradex_execution`.

## 11. Build phases

Each ends in something usable without the next.

1. **Gate runnable.** Rule-set contract, run-function builder with a cost
   multiplier, `tradex-brain validate`. No model.
2. **Rule menu and diagnostics.** `RuleGate`, skipped-setup records, context
   labels, diagnostic and state tables.
3. **Loop without a model.** Ledger, windows, cycle, adoption rule, "out",
   holdout, deterministic proposer, `tradex-brain run`.
4. **Reviewer.** Model proposals as validated diffs, stored replies, `--replay`.
5. **Brain Lab, read-only.** Routes and the four panes.
6. **Brain Lab, interactive.** Job rows, `tradex-brain worker`, the buttons.
7. **Later, separately.** Promote to paper trading; edge-based sizing;
   free-form conditions; options after an options lake exists.

## 12. Left to the builder

Diagnostic bucket edges, prompt wording, ledger column layout, page styling,
graph drawing technique, which 50 symbols are the default subset.
