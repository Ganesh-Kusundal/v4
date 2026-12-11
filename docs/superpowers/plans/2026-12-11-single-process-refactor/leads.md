# W0V — Lead verdicts (wave 0, read-only)

Method: every verdict below was re-derived from the current tree at
`refactor-base` (`abd9c1fe` + L0 commits) by reading the cited lines myself.
Several 0009 leads were already fixed by L0 (G1 gateway hardening `e49fd74b`,
R17/T07 interfaces `5d8340d1`, R07/A5 BFF fees `26bb02f8`); those verdicts say
REFUTED *post-L0* and cite the fixing code, so downstream owners do not rebuild
work that landed. Small read-only snippets/tests were run where noted
(`test_feed_recovery*.py`, `gateway/tests/test_g1_feed_fixes.py`,
`test_replay_guard.py`, `test_bar_aggregator_late_ticks.py` — all green).
No source or test file was edited.

Verdict counts (29 units: 9 tasks, A9 counted per row, brokers/runtime-gateway
counted per sub-lead): **13 CONFIRMED · 8 REFUTED · 8 NARROWED**.

---

## 1. A1 — `mark_filled` on real fills → owner W3B T5

**Verdict: CONFIRMED.** No production fill path reaches `mark_filled`.
`git grep -n ".mark_filled(" -- '*.py'` outside tests returns only the
definition chain inside `runtime/src/tradex_runtime/bar_aggregator.py`
(`:620` `BarAggregator.mark_filled`, `:637` ledger call, `:1274/:1285`
session-aggregator delegation). The docstring at `:265-268` says the link is
established "by the composition root calling `mark_filled`" — no composition
root does (`startup.py` has zero hits). The design anticipates a synchronous
fill-booking subscriber (`:941-944`), but neither `ExecutionEngine` nor
`LiveFillBridge` references the aggregator. A filled bar therefore remains
revisable by late ticks. Matches DIVERGENCE row 2 (§3 below) and the xfail
characterization at `trading/tests/parity/test_mode_clock_and_timestamps.py:180-246`.

## 2. A7 — `RiskManager.check_order` test-only → owner W2D T4

**Verdict: CONFIRMED.** Defined at `execution/src/tradex_execution/risk.py:1325-1334`.
`git grep -n check_order -- '*.py'` outside tests/docs returns only the
definition and the warning comment at `risk.py:181-182` ("TOCTOU race if
check_order() called concurrently; check() (the production path) is not
affected"). All callers are the four execution test files
(`test_c3_metrics.py:254-257`, `test_engine_gaps.py:119-127`,
`test_exposure_limits.py:97,137,192`, `test_risk_reservations.py:119`).
Note the race is real but confined to the test-only wrapper: it reads
`_last_deny_reason` (`risk.py:183,1333`) outside the lock. Deletion is
W2D T4; the four test call sites must be named in that hand-off (W0V §Review).

## 3. A9 — `DIVERGENCE.md` rows (`docs/DIVERGENCE.md:9-19`)

One verdict per row. Confirmed rows are routed to the owning workstream.

| # | Row (short) | Verdict | Evidence (current tree) | Owner |
|---|---|---|---|---|
| 1 | Indicator path fork (`analytics=None` paper/live, hand-rolled `_closes`) | **NARROWED** | Fixed for declaring strategies: `strategy/core/engine.py:814-819` lazily builds `AnalyticsRuntime` when a registered strategy declares `required_indicators` (comment `:807-813` names this exact divergence). Residue: strategies declaring `required_indicators=()` still hand-roll — `bracket_breakout.py:88,122`, `mean_reversion.py:57,88` keep own `_closes`. | W2B/W2C (parity for the two hand-rolled strategies) |
| 2 | Traded-bar freeze unwired | **CONFIRMED** | Same evidence as §1 A1. | W3B T5 |
| 3 | Wall-clock leaks (paper defaults) | **CONFIRMED** | All three named defaults unchanged: `brokers/.../paper/adapter.py:158-162,206` (`clock=None` → `datetime.now(UTC)`), `runtime/.../paper_book_fill_source.py:154` (`clock=None`), `session_impl.py:576,624,627` (`paper_clock=None` forwarded as `None`; its own docstring `:590-592` admits host-clock inheritance). Injection points exist and pinned-clock tests pass, but the *default* behaviour the row names is still the default. | W2A (Clock port), W3B (paper wiring) |
| 4 | Pending expiry: backtest 0 vs paper/live 3 | **CONFIRMED** | Backtest constructs `ReactiveStrategyEngine` without `pending_max_age_bars` (`replay/.../backtest.py:1230-1242`) → engine default `0` (`strategy/.../engine.py:86`), and `0` is a no-op (`engine.py:520-525`). Startup passes config (`config/.../schema.py:381` default 3; `startup.py:883`). | W3A T10 |
| 5 | Cash gating asymmetry | **NARROWED** | Core asymmetry still coded exactly as written: `backtest.py:831` `allow_negative_cash=self._risk_manager is None` vs `startup.py:1287` `fail_closed_cash=True` (paper/live, `:1282-1287`). Narrowed because it is now deliberate/commented (`backtest.py:827-829`, `startup.py:1278-1281`) and the chart research surface also sets `fail_closed_cash=True` (`routes/chart.py:263`). Remaining divergence: direct `BacktestEngine(risk_manager=None)` runs keep unlimited buying power. | W3A T10 |
| 6 | Sizer equity source (fixed vs broker cash) | **REFUTED** | Row itself says "now wired"; verified: one `account_sizer` built in `startup.py:861-870` with `equity_source=_broker_available_cash` for paper/live (rationale `:849-858`, incl. the 8,333 vs 7,916 example); backtest keeps opening-capital sizer fed by the same policy (`:855-858`). No fixed-vs-live split remains. | — (W3A T10 test pins it) |
| 7 | Timezone mixing (live aware vs backtest naive) | **CONFIRMED** | Backtest fill timestamps are candle stamps: `strategy/.../engine.py:494` passes `candle.timestamp` as `reference_timestamp`; lake candles are tz-naive IST (`domain/.../timeframe.py:103-104`). Live fallback stamps aware UTC (`runtime/.../live_fill_bridge.py:360-368`). `candle_epoch` (`timeframe.py:99`) canonicalises *bars*, but `Fill.timestamp` values still carry mixed tz across modes. | W2A, W3A T10 |
| 8 | Costs: backtest fees only if caller passes `FeeCalculator`; paper/live via `fees_enabled` | **CONFIRMED** | `replay/.../backtest.py:514,535,597,819` (optional, passed through; engine `execution/.../engine.py:1186` prices 0 when `None`) vs `startup.py:649-650` `FeeCalculator() if cfg.execution.fees_enabled` (default True, `config/.../schema.py:345`). | W3A (driver wiring; schedule itself blocked on T13) |
| 9 | Fill timestamps fall back to `now()` | **NARROWED** | `execution/.../fill_model.py:84-104`: fallback `datetime.now(UTC)` (`:104`) fires only when no reference timestamp, no clock, *and* `require_reference_timestamp` is false; deterministic paths raise (`:99-103`). `LiveFillBridge` still stamps wall clock by design (`live_fill_bridge.py:368`, documented `:41`). Claim true only for non-deterministic construction. | W3A T10 |
| 10 | `ReplayController` feeds charts, never trades; no negative invariant pinned | **CONFIRMED** | `runtime/.../replay_controller.py` has no engine/submit reference at all (grep `submit|ExecutionEngine` = 0 hits); output is injected `EmitFn` sinks (`:49-52`); lifecycle pinned by `trading/tests/runtime/test_replay_controller.py`. No test asserts "replay cannot submit" because no submit path exists to assert against — the invariant is structural, unpinned as the row says. | W3A T3 |
| 11 | Paper session gate (wall clock) vs backtest no gate | **CONFIRMED** | Paper gate reads its clock, refuses outside session: `brokers/.../paper/adapter.py:1031-1046` (09:15–15:30 IST, weekday/holiday calendar; day derived from clock dt `:1078`). Backtest books fills at bar times with no session gate (`replay/.../backtest.py:1620-1644`; zero `enforce_session` hits). | W3B, W2A T4 (calendar) |

## 4. Brokers §3.2 leads → owner W1D T6–T7

**4a. Shared circuit breaker — CONFIRMED.** One `CircuitBreaker()` per provider
client (`brokers/.../common/client_shared.py:106-110`), handed to the single
`ResiliencePipeline` every REST call uses (`client_shared.py:131-134`). The
pipeline buckets the URL only for the *rate limiter* (`resilience.py:713`);
the breaker wraps retry unconditionally for every method/path
(`resilience.py:728-732`). History (GET) failures therefore trip the same
breaker that fails order mutations fast. Route: W1D T6
(`test_history_failures_do_not_open_order_breaker`).

**4b. Depth socket ignores disconnect frames — CONFIRMED.** The depth parser
recognises only response codes 41/51 and silently skips everything else
(`brokers/.../dhan/depth_parser.py:50-53`); `DhanDepthStreamBackend.feed_raw`
returns quietly on no packets (`dhan/ws_streams.py:608-618`) with no
disconnect branch. Contrast the market backend, which handles type-50
disconnect frames by closing and scheduling reconnect
(`ws_streams.py:402-417,431-436`; parser `tick_parser.py:247-249`). A
server disconnect frame on the depth socket is dropped on the floor (socket
close via recv failure still reconnects through the mixin; the frame itself
arms nothing). Route: W1D T7 contract-suite case.

**4c. No Dhan unsubscribe frame — NARROWED.** Observable half confirmed:
Dhan `unsubscribe`/`unsubscribe_instruments` (both backends) only pop handlers
and prune the `SubscriptionLedger` — nothing is sent on the wire
(`ws_streams.py:302-317` market, `:546-561` depth; docstrings state "Dhan's …
feed has no per-instrument unsubscribe frame", `:312-314`, `:556-558`), so a
live socket keeps streaming removed instruments until reconnect. Upstox sends
real `unsub` frames from the same ledger release (`upstox/ws_streams.py:329-352`).
Narrowed because the tree contains no Dhan annexure evidence that an
unsubscribe RequestCode exists to send — W1D T7 must verify the code against
Dhan's spec before inventing frames; ledger-only pruning + reconnect replay
may be the correct terminal behaviour.

## 5. Runtime and gateway leads (0009 §3.3) → owner W3B

**5a. Feed-recovery missing-bar count is wall-clock — REFUTED (post-L0).**
Counting is on the session grid: `_grid_between` clips to trading-day session
buckets (`runtime/.../feed_recovery.py:141-164`), tail excludes the forming
bucket (`:585-591`). Pinned by `trading/tests/runtime/test_feed_recovery_gap_count.py`
("session minutes only… `_missing_between` counted wall-clock buckets" —
3 tests, green when run). Residue: ≥1d timeframes keep plain arithmetic by
design (`:148-149`), and the flat 20-bar allowance still cannot distinguish a
structural tail hole from an interior one (`:57-62`, acknowledged ponytail).

**5b. 20-bar allowance summed across instruments — REFUTED (post-L0).** The
gate compares the per-instrument **worst**, not the sum (`feed_recovery.py:405,416-419,433-442`);
the total is reported only. Same pinned test file as 5a.

**5c. Recovery "proves" continuity with zero bars — REFUTED as stated (post-L0).**
No history provider → fail closed (`feed_recovery.py:392-399`); empty replay
with no prior event → fail (`:422-425`); empty replay with an anchor counts
every closed bucket since the anchor as missing and gates on it (`:604-608,433`),
so a long outage fails (pinned: `test_feed_recovery.py:309-353`, 20 tests green).
Narrowed residue: an empty replay *within* the 20-bar allowance still READYs
(`test_feed_recovery.py:322-330` — accepted by design, tail ≤ allowance).

**5d. One quiet instrument degrades the whole feed — CONFIRMED.**
`MarketFeed.check_stale` (`runtime/.../market_feed.py:712-733`) calls the
single global `supervisor.mark_stale()` for *any* stale instrument;
`FeedSupervisor.mark_stale` sets the one `DEGRADED` state (`feed_supervisor.py:154-158`),
flipping the global `ready` (`:64-66`) that gates all entries. Route: W3B T3/T7.

**5e. A socket that never ticks stays READY — NARROWED.** Half true:
`check_stale` only iterates `_last_tick` entries (`market_feed.py:721-722`),
which are written on first quote (`:520-521`) — a never-ticked instrument is
invisible to it (acknowledged `feed_monitor.py:19-24,782-788`). But READY is
only reachable via recovery success (history-backed, §5c), and
`SymbolCadenceMonitor` now detects per-symbol silence (`feed_monitor.py:777+`)
— deliberately without demoting the feed (`:796-799`). So: never-ticked *
symbols* are detected-but-not-gating; a fully silent socket after READY stays
READY only until cadence counters fire, with no demotion. Narrowed claim:
"check_stale is structurally blind to never-ticked instruments; the compensating
monitor does not gate orders." Route: W3B T3/T8.

**5f. Subscribe during cooldown acked but never bound — NARROWED (mostly fixed
by G1, `e49fd74b`).** Live-feed case fixed: when no broker is choosable but a
feed is live, `_rebalance` keeps it and binds new subscriptions on it
(`gateway/.../live.py:997-1001`); subscribe runs rebalance strict and rolls
back + returns `feed_unavailable` on binding failure (`:469-480`); pinned by
`test_g1_feed_fixes.py:35-46,74-84` (10 tests green). Residue: cold NO_FEED
(no live feed, none choosable) still acks with `broker=None` (`:481-490`,
rebalance returns `None` at `:1002-1004`); the registration is retained and
bound by a later monitor rebalance (`:1243-1249`), with feed_state already
broadcast degraded. Narrowed claim: "ack-before-bind survives only in the
cold no-feed case, where degradation is signalled." Route: W3B T7.

**5g. No supervisor before the first switch — REFUTED (post-L0/G1).**
`_supervisor_rebalance` ensures/starts the supervisor actor before any
rebalance (`live.py:1163-1169`, `_ensure_supervisor :1146-1153`), including
the first subscribe (`:470`); pinned by `test_g1_feed_fixes.py:57-71`
(first rebalance runs on the supervisor thread).

**5h. Depth failure fails over the quote feed — REFUTED (post-L0/G1).**
`_sync_feed` propagates only quote failures; depth/greeks go through
`_degradable`, which logs and swallows (`live.py:790-807`). The switch path
fails over only on exceptions `_sync_feed` propagates (`:1081-1091`), i.e.
quote failures.

**5i. Connector-worker broker I/O waits unbounded — NARROWED (post-G1).**
Caller waits are now bounded: `ConnectorWorkers(timeout=…)` default 30 s,
`call_sync` raises `TimeoutError` (`gateway/.../connector_workers.py:27-44`),
wired from `GATEWAY_REQUEST_TIMEOUT` (`live.py:389`, `config.py:152,212`);
pinned by `test_g1_feed_fixes.py:87-97`. Residue, in the code's own words:
"the hung call keeps its worker thread; later calls on the same (broker, kind)
queue behind it and time out in turn" (`connector_workers.py:42-43`) — the
wait is bounded, the stranded thread and unbounded queue are not reclaimed.
Route: W3B T7.

## 6. Replay disables cancel/modify process-wide → owner W3A T3 (test in 3c per R8)

**Verdict: NARROWED.** The guard itself is process-wide by construction
(`interfaces/.../replay_guard.py:9-10,29-32`: one run id held process-wide;
`_require_trading_mode` rejects when `active`, `routes/orders.py:137-141`).
But post-L0 the two named routes differ: **cancel** no longer passes the guard
(`orders.py:335-337` — "Cancel only reduces risk, so an active replay run does
not block it"; only a replay *session* mode blocks, `:132-136`), fixed in
`5d8340d1`. **Modify still passes the guard** (`orders.py:287`), as do place
 (`:208`) and bracket (`:252`). Verified by snippet: with a live session and
active guard, the modify path raises `orders are disabled during replay`
while the cancel path allows. Narrowed claim: "an active replay run still
blocks modify (and new orders) process-wide; cancel is exempt." The
downstream proof `test_replay_does_not_block_live_orders` sits at the 3c gate
per corrections R8; routing unchanged (W3A).

## 7. Simulate aligns by position; equity curve one bar late → owner W4A T6 (T29)

**Verdict: REFUTED (both halves, fixed in L0 `5d8340d1`).**
Alignment: `simulate_portfolio` now inner-joins on dates —
`index` per symbol by `b["time"]`, `offset()` looks the date up
(`routes/lake_simulator.py:499-508`); pre-fix code took trailing `min_len`
by position (same commit's diff). Equity timing (chart): the engine curve is
`[initial_capital]` + one mark per candle, appended after that candle's
publish at its close (`replay/.../backtest.py:1613,1634-1644`); the route now
drops the seed so point *i* rides candle *i* (`routes/chart.py:1085-1094`).
Pre-L0 code mapped seed→candle0 and clamped the last point (one bar late);
that shape is gone. The single-symbol `simulate` likewise marks at bar *i*'s
close under bar *i*'s time (`lake_simulator.py:1040-1091`). No defect remains
to fix; `lake_simulator` economics still delete under T29/W4A T6 on
duplication grounds, not alignment grounds.

## 8. CNC sizing uses the intraday schedule → owner W4B T1

**Verdict: REFUTED.** `productMode` is threaded end-to-end (landed with the
exact-paise calculator, `26bb02f8`): `calculatePositionPlan` derives
`productMode` (`intradayEdge.ts:360`, margin 5× MIS / 1× CNC `:361`), prices
the stop-shrink loop and target with it (`:378,388`), and passes it to
`calculateNseIntradayCharges` (`:396`), which forwards to `priceRoundTrip`
(`intradayAnalytics.ts:405`). The leg pricer branches CNC STT at 0.1% on both
legs vs MIS sell-only 0.025% (`intradayFees.ts:72-78`) and mirrors the Python
schedules field-for-field (`fees.py:177-200`: INTRADAY vs DELIVERY differ only
in STT; stamp duty conservative-equal by recorded decision `fees.py:25`).
Pinned by test: `intradayFeesSingleSource.test.ts:38-42` ("CNC sizing prices
the stop with delivery STT, not the intraday schedule"). Residue for W4B to
note, not part of this claim: the `…Charges` entry point hardcodes a LONG
round trip (`intradayAnalytics.ts:405`), so MIS *short* sizing prices STT on
the wrong leg via that helper.

## 9. Issue 6 — circuit-prone mapping → owner W4B (D11); wave-1 gate per R9

**Verdict: CONFIRMED — it is a defect. Per corrections R9 the wave-1 gate
COUNTS it (it is not dropped); the Node fix stays dropped under D11 and is
done once in the W4B Python port.**

Evidence: the live-candidate builder maps main-board series straight onto the
restriction flag — `isCircuitProne: coreR ? mainBoardSeries : null` where
`mainBoardSeries = series ∈ {EQ, BE, BZ, BL}`
(`vibe-trading/backend/services/intradayEdge.ts:1584-1585,1708`). Gate 3 then
auto-rejects `isCircuitProne === true` as "Circuit-prone stock (exit trap
risk)" (`:495-506,553-556`). Net effect: every EQ/BE/BZ/BL candidate — i.e.
the liquid main-board universe the desk exists to trade (Nifty names; the
core endpoint itself uses the same set as *main board* for its T2T="no"
mapping, `interfaces/.../routes/restrictions.py:36,68-69`) — is rejected as
circuit-prone, while non-main-board series pass the circuit leg. Internal
contradiction confirms inversion rather than intent: the seeded candidates
for ITC/INFY/POWERGRID (EQ names) hardcode `isCircuitProne: false`
(`intradayEdge.ts:635,657,679`). The dedicated `circuitBandPct` field the
endpoint returns (`restrictions.py:109`) is fed to nothing — no broker master
in the tree populates `circuit_band_pct`, so it is always null, and no test
covers the series→flag mapping (design §1 issue 6, `refactor-design.html:121`).

Narrowed remedy (do not just flip the boolean): the correct predicate
(circuit-prone from band/series, e.g. narrow-band/SME series) is defined
nowhere in the tree. W4B must define it in Python against known symbols —
flipping to `!mainBoardSeries` would pass genuinely narrow-band names and is
an assumption, not evidence. Also flagged for the integrator: `ws/W1C.md:16-17`
pre-decides issue 6 "is not counted… regardless", which conflicts with R9's
"if it is not a defect, dropped and the gate does not count it" implication
that a confirmed defect counts. This verdict follows R9 as written; resolving
the W1C-brief conflict (count-as-known-defect carried to W4B vs defer) is the
integrator's call, but under R9 it may not be silently dropped from the gate.
