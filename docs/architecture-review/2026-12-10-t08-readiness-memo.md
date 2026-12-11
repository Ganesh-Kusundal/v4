# T08 readiness: the three changes the scanner and the lake route still owe

**Date:** 2026-12-10
**Author:** read-only analysis lane (A2 input for the T08 card)
**Status:** Memo only. No repository file was changed by this work, and no test was run.

This memo is a task card, not a decision. It sizes T08 against the working tree
as it stands, states the three decisions the engineer has to make, and gives the
smallest steps that each end in a testable state. It also corrects two things:
one claim in the brief that routed this work, and one claim in
`docs/architecture-review/2026-12-10-t08-contract-gap-memo.md` that the brief
built on.

## 1. Reading conditions, stated first

`git status` carries a large body of uncommitted work and a separate process is
editing this same tree while it is read. Every file below was read from the
working tree, never from a commit, and the hash recorded with it is the hash at
the moment its line numbers were taken.

| File | sha256 (first 8) | Lines | mtime |
| --- | --- | --- | --- |
| `strategy/src/tradex_strategy/core/scanner.py` | `c07b7f0a` | 1231 | 2026-12-10 00:29 |
| `interfaces/src/tradex_interfaces/routes/chart.py` | `657202cb` | 1454 | moved twice during the read |
| `interfaces/src/tradex_interfaces/routes/lake_query.py` | `02a45894` | 2101 | stable across reads |
| `interfaces/src/tradex_interfaces/contracts.py` | `6d9e6394` | 619+ | 2026-12-10 |
| `runtime/src/tradex_runtime/startup.py` | `2185e6e0` | 2123 | 2026-12-09 20:47 |
| `docs/specs/0008-tradex-convergence-execution-blueprint.md` | `7e68853b` | 1578 | stable |
| `docs/architecture-review/2026-12-09-blueprint-task-ledger.md` | not hashed | 708 | grows during the read |

`scanner.py` moved five times while this lane read it (`43558add` at 1042 lines,
`0413494c` at 1131, `72ed9951`, `89e8f161` at 1228, then `c07b7f0a` at 1231, 00:29).
**All scanner line numbers below were re-read against `c07b7f0a` at 00:29 and will
drift again**: two other agent sessions are editing that same file right now (one
on the T07 review fixes, one on lake SQL parity), so anyone implementing T08 must
re-anchor on the file they open, not on this list. The earlier numbers, which are
the ones the ledger's section 22 quotes (`scanner.py:537`, `:678`, `:846`), are
already stale, so **the ledger's scanner line numbers need updating**; the current
ones are in section 3 below. One deviation to
disclose: to get a stable read of a moving file, `scanner.py` was copied to
`/tmp/t08_scanner_snapshot.py` (hash `72ed9951`). Nothing inside the repository
was created, modified, or deleted.

## 2. Task

Blueprint card T08, "Unify screener predicates, ranking and Top N", at
`docs/specs/0008-tradex-convergence-execution-blueprint.md:883-891`. Owner A2,
findings F2/F4/F5, AC03 and AC04, dependencies T06 and T07, contracts C01, C02,
C03, planned effort 3 days, risk high. The card's own Files list is
`strategy/core/scanner.py`, a new `strategy/core/selection.py`,
`interfaces/.../routes/lake_query.py`, the scanner tests, and a new
`trading/tests/interface/test_historical_selection_contract.py`
(blueprint`:887`).

This memo covers the three areas it was asked to check, which map onto that card
as follows:

1. The scanner score and ranking model (blueprint`:889`, "OR-style matching,
   ignored rank/limit, unstable SQL ties").
2. The 25 percent admission gate in the lake route (blueprint`:871`, "T08 removes
   the route's 25% admission shortcut using this contract").
3. The live and paper `ScannerEngine` that never opted into strict clock
   semantics (`runtime/src/tradex_runtime/startup.py:1124`).

## 3. Files

**`strategy/src/tradex_strategy/core/scanner.py`** (hash `c07b7f0a`, 1231 lines)
is the scoring engine the chart route and the session both build.

- Score: `:990`, `score = matched_count / len(conditions) if conditions else 1.0`.
  Plain float division. `matched_count` counts conditions, not distinct identities
  (`:984-989`), so a repeated condition inflates the ratio even though
  `matched_conditions` lists each identity once. A `grep` for `quantize` and
  `Decimal` across this file returns nothing, so no ranking operand and no score
  is quantized anywhere in this evaluator.
- Admission: `:648`, `if conditions and not result.matched_conditions: continue`.
  One matched condition out of *n* admits the candidate. There is no `all`/`any`
  structure and no weight.
- Ranking: `:689`, `results.sort(key=lambda item: (-item[0].score,
  item[0].instrument.symbol))`, with `rank=i + 1` at `:696`. Ties fall to
  `symbol`. The engine never reads `definition.rank_by`: a `grep` for
  `rank_by` in this file hits no code line.
- Top N: `:806-807`, `def top(self, definition, limit: int = 20)` returns
  `self.run(definition)[:limit]`. `run()` itself applies no limit, and
  `definition.limit` is never read by the engine either.
- Strict mode: the flag parameter is at `:329`, stored at `:399` (default
  `False`), and the guards are `ScannerClockUnavailableError` at `:618`,
  `ScannerUniverseUnavailableError` at `:630`, `ScannerProviderUnavailableError`
  at `:671` and `ScannerDataUnavailableError` at `:684`.
- Coverage: the `scan_coverage` property at `:535` returns the dict built by
  `_coverage()` at `:1053-1082`, which carries `instruments`, `with_data`,
  `without_data`, `reads_failed`, two name previews, a `symbols_truncated` flag
  and the `decision_clock`. It is written at `:627` (empty universe arm) and
  `:653` (normal arm). This is the T07 must-fix that landed while this lane was
  reading, and it resolves the two reproduction findings in the ledger's
  section 22 (aggregate bar count hiding a dead symbol, and the empty universe
  escaping strict mode).

**`domain/src/tradex_domain/strategy.py`**: `ScannerDefinition` at `:93-104`
carries `rank_by: str = "score"` at `:96` and `limit: int = 20` at `:97`, and
`ScannerResult.score: float` at `:110`. These two fields are declared, exposed to
the UI (`chart.py:988` returns `"limit": sc.limit`), and unused by the engine.

**`domain/src/tradex_domain/research.py`** is the C03 and C02 contract, published
by T01 and marked VERIFIED. Lines this lane read directly: the quantize helpers at
`:234-259`, `_require_quantized` at `:300-311`, `CoverageReport` at `:628-666`
(per-member status at `:641`, a `qualification` field at `:644`, and an
evaluated-not-greater-than-expected guard at `:659-663`), `ScreenSpec.score_weights`
at `:871`, `ScreenSpec.expected_score` at `:878-907`, and `ScreenRow` at
`:971-1010` whose `score` is `Decimal | None` and is validated by
`_require_quantized` at `:993-995`. The row-score audit
`verify_screen_row_score` is cited by the earlier memo at `:919-963`; this lane
did not re-open that range, so treat that one pair of numbers as quoted, not
verified. Nothing in `tradex_domain/__init__.py` re-exports these names, so the
import path is `tradex_domain.research`.

**`interfaces/src/tradex_interfaces/routes/chart.py`** (hash `657202cb`):
`_scanner_decision_instant` at `:293`, the scanner route handler at `:1145`, the
strict engine at `:1221-1226` (`require_decision_clock=True` at `:1225`), the 502
arm for provider and universe failures at `:1255`, the 422 arm for an unanswerable
window at `:1256`, and the response at `:1260-1278` which now returns
`"coverage": engine.scan_coverage` at `:1268`. **There is no percentage, no
admission threshold and no coverage fraction anywhere in this file.** The brief
placed the 25 percent shortcut here; it is not here.

**`interfaces/src/tradex_interfaces/routes/lake_query.py`** (hash `02a45894`) is
where the gate actually lives:

- `:1012` `f"HAVING cnt >= {max(25, universe_count // 4)} "` inside
  `_run_run_intraday_screener` (`:930-1088`), which picks the date when the
  caller passed no `as_of_date`.
- `:1025` the same floor for `full_coverage_date`.
- `:1227` and `:1342` inside `_run_backtest_intraday_screener` (`:1090` onward).
- `:497` `HAVING count(*) >= {max(50, universe_count // 4)}` inside
  `_run_breadth` (`:439-524`).
- The denominator: `universe_count` comes from `_recent_parquet_files`
  (`:400-426`, which globs `symbol=*` directories and returns
  `len(existing_symbols)` at `:426`) and from `_latest_lake_date`
  (`:1730-1746`, same directory count, returned at `:1746`).
- The count being gated: `scan_agg` at `:629-641` is a per-day, per-symbol
  aggregation over raw bars **before** any predicate runs, and its window is
  inclusive of the scan minute at `:639`, `WHERE tm <= TIME '{scan_time}:00'`.
- The ties: `order_expr` at `:586` and `:589` is a two-key ordering, and
  `:695` turns it into `row_number() OVER (PARTITION BY dt ORDER BY {order_expr})`
  with no instrument-key tie-break.
- The response: `:1076-1085` returns `as_of_date` (`:1077`, which falls back to
  the gate's date), `universe_count`, `data_max_date`,
  `expected_last_closed_date`, `has_gap` and `rows`. `full_coverage_date` is
  popped out at `:1060` and never reaches the client; the client only sees its
  effect through `as_of_date` and `has_gap`.
- Endpoints: `/query` `:1930`, `/breadth` `:1939`, `/momentum` `:1950`,
  `/intraday-screener` `:1964`, `/intraday-screener/run` `:1976`,
  `/intraday-screener/backtest` `:1985`, `/candles` `:1994`, `/gap-sync` `:2001`.
- One honest signal already exists here: the momentum path reports
  `evaluated_symbols` and `stale_symbols_count` (`:1881-1882`, surfaced at
  `:1894-1896`), which is the shape a per-member coverage report wants.

**`interfaces/src/tradex_interfaces/contracts.py`** (hash `6d9e6394`):
`ScannerRunRequest` at `:131-141` (`id`, `window_days: int = 30`, `as_of: str | None
= None`), `ScannerRunResponse` at `:317-329` which **now carries
`coverage: dict[str, Any]` at `:328`** (an earlier read of this file showed no such
field, so T07's must-fix added it), exported at `:604`. No other module imports
`ScannerRunResponse`, so it is a declared shape rather than an enforced one. The
lake endpoints have no Pydantic response contract at all; they return the plain
dicts above.

**`runtime/src/tradex_runtime/startup.py`** (hash `2185e6e0`, 2123 lines):
`_compose_scanner` at `:1080-1134`. Backtest and replay get
`MarketWindowLoader(ParquetMarketProvider)` at `:1093-1095` and interval `0.0`
at `:1099`, with `scanner_as_of = None` at `:1116-1117`. Live and paper get
`scanner_market = broker` at `:1101`, `DEFAULT_SCANNER_CALL_INTERVAL` at `:1109`,
and `scanner_as_of = clock.now` at `:1119-1123` (a callable, so it is evaluated
per scan). The construction at `:1124-1128` passes `market`,
`min_call_interval` and `as_of`, and **not** `require_decision_clock`. The engine
is subscribed to the bar stream at `:1132`, called at `:1464-1469`, and bound into
the session at `:1511`. The comment at `:1472-1473` says the session is wired "so
`session._scanner_engine.run(definition)` works".

**`runtime/src/tradex_runtime/session_impl.py`**: the engine is only stored, at
`:85` (parameter), `:113` and `:114`. A `grep` for `scanner_engine` across
`runtime/` and `interfaces/src/` returns the startup lines above plus the
session storage lines and nothing else. **No production code calls `run()` or
`top()` on the session engine today.** The CLI agrees: the `scanner` subcommand is
declared at `interfaces/src/tradex_interfaces/cli.py:55` and its handler at
`:267-269` prints `{"results": []}` without touching the engine.

**Whether the session scanner is even built** is decided by one flag, and this
lane found the ledger's description of it to be wrong. `boot` takes
`wire_strategies: bool = True` at `startup.py:434`, and `_compose_scanner` only
constructs anything when it is true (`startup.py:1086`). Every real boot entry
point passes false except one live case:

- `interfaces/src/tradex_interfaces/fastapi_app.py:653` computes
  `wire = bool(config.execution.strategy_ids) if mode == "live" else False`, then
  `:654-656` boots paper with `wire_strategies=False`, `:657-660` boots live with
  `wire`, and `:661-664` boots every other mode with `False`.
- `interfaces/src/tradex_interfaces/cli.py:487-490` repeats the same expression.
- `runtime/src/tradex_runtime/session_impl.py:623-626` (paper) and `:731` (live)
  both pass `wire_strategies=False`.

So the `startup.py:1124` engine exists only on a **live** boot that declares
strategy ids. The ledger's routing line (ledger`:672`) and its section 24 (ledger
grew from 690 to 708 to more lines while this lane read it; the sentence at
ledger`:743`) both call it "the live and paper call site", and the §1 row added at
ledger`:41` records the must-fix items as landed. Paper never reaches line 1124
through any of the four entry points above, and neither does backtest or replay,
which makes the backtest/replay branch at `startup.py:1087-1099` dead for those
callers and reachable only from a direct `boot(..., wire_strategies=True)` (tests
do exactly that, e.g. `trading/tests/interface/test_safety_wiring.py:115`).

**Scanner extension definitions** are the live screens:
`strategy/src/tradex_strategy/extensions/scanners/nifty500_technical.py:31-50`
loads `load_universe("nifty500")` at `:31` and **silently falls back to
RELIANCE, TCS, INFY at `:32-38` when the CSV is missing**, then declares two
conditions at `:40-50` with `rank_by="score"` and `limit=20`. `momentum.py:22-23`
and `pullback.py:27-28` declare the same. A screen that quietly runs on three
symbols while reporting a Nifty 500 universe is the same class of dishonest empty
that T07 fixed on the data side.

**Consumers of the route shapes.** The chart scanner route has no client: no file
under `vibe-trading/` calls `/api/charts/scanner/run` (a `grep` for
`scanner/run` returns nothing there), and
`docs/design/2026-09-13-frontend-integration-map.md:127` records it as UNWIRED,
"no screener UI exists at all". The only caller is the smoke script
`trading/scripts/e2e_smoke.py:167-168`, which POSTs `{"id": scan_id}` with **no
`as_of`** and asserts `code == 200`. Against the current route that call now
returns 422, so the smoke script is broken by T07 and is not part of the pytest
battery. The lake routes, by contrast, are wired all the way to the user:
`vibe-trading/backend/services/coreClient.ts:497`, `:524`, `:557`, `:584`,
`:611`, `:638`, `:665` call the seven endpoints, `duckdbService.ts:257` and
`:273` type `universe_count: number`, `duckdbService.ts:220`, `:302`, `:423` and
`:456` turn `has_gap` into a background gap-sync trigger,
`marketData.ts:1927` and `:1972` map `universe_count` to `universeCount`,
`toolRegistry.ts:1098` prints "Screened {universe_count} symbols", and the agent
system prompt at `geminiAgent.ts:253` instructs the model to disclose
`has_gap` / `stale_symbols_count > 0`.

## 4. Current problem

### 4.1 The score model, and whether a weighted score is required

The engine's only ranking key is a count ratio (`scanner.py:990`). With *n*
conditions the score takes *n* + 1 values, so for the two-condition shipped
screens the entire universe sorts into three buckets, and ordering inside a
bucket falls to `symbol` (`:689`). C03 requires ranking operands and the score
quantized to eight places half-even in **both** evaluators, filters before
ranking, lexicographic rank terms, and final ties on the immutable instrument ID
with symbol as display only (blueprint`:311`). The scanner satisfies none of
those four, and it ignores the `rank_by` and `limit` fields its own definition
declares (`strategy.py:96-97`, unused).

**Is a weighted score required?** No. The same contract line makes the score
optional: "An optional score is a configured weighted sum of explicitly declared
features, with weights stored in ScreenSpec, never an implicit mixture of units"
(blueprint`:311`). What is not optional is that the ranking basis be declared,
quantized, and tie-broken on the instrument ID. So the defect worth fixing on the
live scanner is not "the score is not weighted", it is three narrower things: the
tie-break is on a display field, nothing is quantized, and the OR admission at
`:648` returns instruments that fail the declared screen.

The third one is the one that can hurt money. `:648` admits an instrument that
matched 1 of 5 conditions and then gives it score 0.2 (`:990`). That is fine as a
fraction, but it means a "screen" whose intent is a conjunction produces a
candidate that satisfies none of the intended rules except one, and nothing in the
response distinguishes "matched all" from "matched one in five". A downstream
portfolio step that trusts the admitted list inherits that. Blueprint`:311` is
explicit that filters run before ranking, and C03's `ScreenExpression`
(`research.py:755-810` per the earlier memo, and `ScreenSpec` requiring an
expression at `:812-860`) exists precisely to make conjunction expressible. The
current input type cannot express it: `ScannerDefinition.conditions` is a flat
`list[Condition]` (`strategy.py:93-95`, with `Condition` at `:83-89`), so **all
versus any cannot be stated at all**. That is the root of the F2 finding, and it
is why the earlier memo's conclusion, that T08 needs a convergence rather than an
invention, is right.

### 4.2 The gate in the route, and what it admits

The gate is a floor on how many symbols must have produced a raw bar on a day for
that day to be used: `max(25, universe_count // 4)` at `lake_query.py:1012`,
`:1025`, `:1227` and `:1342`, plus `max(50, universe_count // 4)` at `:497`.

What it admits is a **date**, not a candidate, and that is a correction to both
the brief and to the earlier memo. The brief said the shortcut is in the chart
route; it is not, `chart.py` contains no threshold. The earlier memo went further
and concluded "there is no 25 percent admission shortcut anywhere" and that
blueprint`:871` is a stale inherited claim. That conclusion was reached by
searching `chart.py` only (its own `git log -S'0.25'` is scoped to that file). The
gate exists, in the file the T08 card already lists as its own
(`blueprint:887`, `interfaces/.../routes/lake_query.py`), and the blueprint line
describing it is accurate. The earlier memo's estimate-revision advice ("any T08
estimate that assumed this work exists should be revised down") should not be
acted on for this item.

Concretely, for the reference scenario (Nifty 500 universe, blueprint`:471` and
`:521`) with `universe_count` counted from directories at `:426`:

- A day on which roughly 126 of 501 symbols have any bar is selected as the
  screening date, and the field that names it is called
  `full_coverage_date` (`:1025`). The response then reports that day as
  `as_of_date` (`:1077`) and hides the label (`:1060`), so the client is told a
  date and a row list with no way to see that three quarters of the universe was
  absent.
- The count is taken on `scan_agg` (`:629-641`), which is the pre-predicate raw
  bar aggregation. It measures "this symbol has a bar by the scan minute", not
  "this symbol is eligible, complete and qualified". A symbol whose window is too
  short to warm an indicator still counts toward the floor.
- Because the filter runs after the gate (`filtered` at `:692-698`), the returned
  rows are a function of whichever day cleared 25 percent. The candidate set is
  silently shrunk by the missing 75 percent, and `universe_count` beside it is a
  directory count, not the dated membership of the universe being screened.
  C02 says the opposite: "Unknown data loss invalidates the strict decision rather
  than silently removing a candidate. An exploratory subset is allowed only as a
  separately named, unqualified universe" (blueprint`:295`).
- Two other T08 problems sit in the same SQL: the window is inclusive of the scan
  minute (`:639`), so a partial current bar can be the decision bar, and the
  ranking has no final tie-break (`:586`, `:589`, `:695`), so `day_rank` is not
  stable when two symbols share a value. Both are named in blueprint`:889`.

A correct gate, per C02 and the contract T01 already shipped, is a per-member
`CoverageReport` (`research.py:628-666`) whose evaluated set is not larger than
the declared set (`:659-663`) and whose members carry a disposition. Strict
admission asks for `without_data == 0`, which is exactly the semantic the scanner
just grew at `scanner.py:1066-1068`, and the exploratory subset becomes a
separately named unqualified universe rather than a 25 percent floor.

Size note, attributed and not independently verified: the concurrent lake SQL
parity session reports that 228 of the last 270 dated snapshots pass the
`universe_count // 4` floor, so this is not a rarely-hit branch. That figure came
from another lane's measurement, not from this read, and this lane ran no command
against the lake.

**What a change there breaks.** Nothing in the chart path (unwired route). The
lake path is wired end to end, and the fields that carry the gate are
`as_of_date`, `has_gap` and `universe_count`. Adding fields is safe. Renaming or
dropping `universe_count`, `has_gap` or `expected_last_closed_date` breaks
`duckdbService.ts:257-283`, `marketData.ts:1927`, `:1972`, `toolRegistry.ts:1098`
and the agent prompt text at `geminiAgent.ts:253`. Changing only the gate's
*result* is subtler: a stricter gate raises `has_gap` and moves `as_of_date`, and
`has_gap` is what triggers background gap sync at `duckdbService.ts:220`, `:302`,
`:423`, `:456`. A stricter gate therefore makes the desk sync more often. That is
a behaviour change on a path the user is on, and it needs to be a stated
consequence, not a side effect.

### 4.3 The live and paper path never opted in

Exactly two production sites build a `ScannerEngine`: `chart.py:1221-1225`
(strict) and `startup.py:1124-1128` (not strict, so the default `False` at
`scanner.py:329`). Every other construction is a test. Of those, six opt in, all
in `trading/tests/strategy/test_scanner_timeframe.py` at `:167`, `:194`, `:251`,
`:259`, `:288`, `:317`, and two more in
`trading/tests/strategy/test_scanner_data_honesty.py` at `:78` (parameterized) and
`:165`. The rest default to permissive. The earlier memo's "six test
constructions, all in `test_scanner_timeframe.py`" undercounts by the honesty file,
which is untracked and new.

The risk description, since this is a live-trading-safety question:

- Opting in changes only the failure shape, not the success path. Live and paper
  already pass `as_of=clock.now` at `startup.py:1123`, so when the clock works the
  scan behaves as today. What changes is the case where the scan reads nothing:
  today `run()` returns `[]`, and with the flag the engine raises
  `ScannerDataUnavailableError` at `:684`, or
  `ScannerProviderUnavailableError` at `:671` when reads failed, or
  `ScannerUniverseUnavailableError` at `:630` when the universe is empty.
- Nothing would catch those today. The session only stores the engine
  (`session_impl.py:113`), no production caller invokes `run()` (section 3), and
  the CLI scanner command is a stub (`cli.py:267-269`). So the opt-in is a
  **latent** hardening on the current tree: it changes the behaviour of a scan path
  that is constructed but never walked. But "latent" is a statement about today's
  callers, not about safety. The engine is built on a **live** boot whenever
  strategy ids are declared (`fastapi_app.py:653-660`, `cli.py:487-490`), and
  `startup.py:1472-1473` documents that `session._scanner_engine.run(definition)`
  is meant to work. The moment that caller lands, the flag chosen here is what runs
  against a live book.
- The realistic live trigger is not the missing clock, it is the empty read. A
  live scan runs against a broker-backed provider under a venue quota
  (`startup.py:1101-1109`), where throttling or a partial outage produces exactly
  the "no bars anywhere" case that raises at `:671`. On a desk, an exception at
  that point is an availability event, and the current behaviour is a silent empty
  list. Which of those two is worse is a trading-safety judgement, not an
  implementation detail, and it is the judgement this memo cannot make.
- There is one asymmetry worth noting against blueprint`:33`/`:34` (no new
  engine, no independent accounting in the BFF): opting in at `startup.py` needs
  no new mechanism. It is one keyword at one call site, plus a decision about who
  catches the error.

## 5. Proposed implementation

Smallest steps, each ending in a state a test can check. Steps 1 and 2 are
independent of every open decision and can be built today.

1. **Fix the tie-break and honour the declared rank and limit in the scanner.**
   At `scanner.py:689`, order by the declared rank terms and break final ties on
   the immutable instrument key, using `_instrument_key` (`:1048`) or
   `instrument.id`, and keep `symbol` for display. Read `definition.rank_by`
   (`strategy.py:96`) instead of hardcoding score, and apply `definition.limit`
   (`:97`) inside `run()` so `top()` (`:806`) and `run()` cannot disagree about
   what Top N means. Testable state: an existing test that pins score ordering
   still passes, and a new test shows two equal-score instruments ranked by
   instrument ID in both Python and SQL paths.
2. **Quantize the ranking operand.** Quantize the score at `scanner.py:990` to
   eight places half-even through the existing domain helper
   (`research.py:234-259`, `_require_quantized` at `:300-311`), keeping the
   attribute type. Testable state: the new quantization test is green, and
   `test_scanner_pipeline_contracts.py:161` (`isinstance(r.score, float)`) tells
   you whether the float surface stays. If the answer is that the score must
   become `Decimal`, that is decision letter D1 below, not a step. **A concurrent
   session reported on 2026-12-10 that it had already made this change** (score as a
   quantized `Decimal`, `ScannerResult.score: Decimal`, the route emitting a string,
   `test_scanner_pipeline_contracts.py:161` rewritten), then withdrew the scanner hunk
   on lease grounds. The tree this lane read (`c07b7f0a`) still has the plain float at
   `:990` and `score: float` at `strategy.py:110`, so D1 is open here, but it may be
   answered by that lane's next commit. Whoever lands it should land
   `chart.py:1273`, `contracts.py:317-329` and the four pinned tests in the same
   commit, which is exactly the wire migration section 11 warns about.
3. **Make admission conjunction-first and disclose it.** Replace the flat
   `list[Condition]` path at `scanner.py:648` with an explicit boolean structure
   for new definitions, and keep legacy conjunction-implied definitions working.
   The shape choice is decision D1; what is not a choice is that the response must
   say which rule a candidate satisfied, which `matched_conditions` already does
   (`chart.py:1274`). Testable state: a screen with five conditions where a
   candidate matches one is admitted or refused exactly as declared, and the
   refusal is counted, not silent.
4. **Put a real coverage gate on the lake date selection.** Replace
   `max(25, universe_count // 4)` at `lake_query.py:1012`, `:1025`, `:1227`,
   `:1342` (and the `max(50, ...)` at `:497`) with an admissibility test against a
   per-member coverage report over the partitions resolved from requested dates,
   using `CoverageReport` (`research.py:628-666`) as the shape and the C01 date
   rule for which partitions count. The denominator must become the dated
   universe snapshot, not `ohlcv_dir.glob("symbol=*")` at `:400-426`. Ship it as
   an additive response field first (for example a `coverage` object beside
   `rows`), with the existing `universe_count`, `has_gap` and `as_of_date`
   unchanged, so no BFF caller breaks in this step. Testable state: a day with 25
   percent of members present is reported as partial and not selected under
   strict, and the same day still renders under the exploratory name.
5. **Only then tighten the visible fields.** Flip `has_gap`/`as_of_date` to be
   derived from the new report, and only after the engineer accepts that the
   background gap sync at `duckdbService.ts:220`, `:302`, `:423`, `:456` will
   fire more often. Testable state: the BFF tests
   (`vibe-trading/backend/__tests__/duckdbService.test.ts`) pass unchanged, which
   is the check that the wire shape did not move.
6. **Fix the SQL ties and the inclusive minute.** Add the instrument key as the
   final `ORDER BY` term at `lake_query.py:586`/`:589` so `day_rank` at `:695` is
   stable, and make the scan-minute window exclusive per C01's `interval_end`
   rule at `:639`. Testable state: the Python and SQL evaluators return the same
   Top N for the same recorded window, which is the parity the card asks for at
   blueprint`:891`.
7. **Decide the session opt-in separately, and land it with a handler.** If the
   engineer approves, add `require_decision_clock=True` at
   `startup.py:1124-1128` in the same commit as the code that catches the four
   scanner errors at that call site and turns them into a stated signal (a
   metric, a session state, a UI message), not an unhandled raise on the
   trading path. If deferred, record the deferral in the ledger next to
   section 22's routing line so it is not read as done. Testable state: the
   runtime wiring test asserts the flag value, so a future refactor cannot drop
   it silently.
8. **Close the silent universe fallback.** `nifty500_technical.py:32-38` returns
   three symbols when the CSV is missing while the screen claims a 500 universe.
   Make it raise, or report the substitution in the coverage object. Testable
   state: a missing universe file yields a loud failure, and the strict empty
   universe arm at `scanner.py:630` is the mechanism that makes it loud.
   **Check the owner before writing this one.** T38, "Readiness semantics,
   bulkheads, observability", exists at `blueprint:1139` and is a READY card owned
   by A9 at ledger`:35`. A `grep` for `T38` in `scanner.py` (hash `c07b7f0a`) and in
   `chart.py` (`657202cb`) returns nothing, so today no code names an owner for the
   fallback, and the next scanner docstring may. A concurrent session working the T07
   review items reported intending to route `nifty500_technical.py:31-38` to T38 in a
   `scanner.py` docstring; that hunk is not in the tree this lane read. Either way
   the two cards collide on `scanner.py`, so the engineer should pick the owner now. **Corrected 2026-12-10:** the fallback is now task T44 (blueprint section 17); T38 was a misroute because it writes `routes/health.py` and `routes/metrics.py`, never `scanner.py`, so there is no T38 collision. T44's owner, proposed as T08, is the engineer's to pick; this item's scope and test state stand.

Steps 1, 2, 3, 6 and 8 touch the scanner and its extensions. Steps 4 and 5 touch
the lake route. Step 7 touches the runtime composition. The card is large enough
that splitting it into "scanner semantics" (1, 2, 3, 6, 8) and "lake coverage
gate" (4, 5) plus "session opt-in" (7) is worth considering; the three slices do
not share a test directory, and the ledger's own lease rules would be simpler to
satisfy.

## 6. Dependencies

- **T07**: satisfied for the scanner's honesty layer. Both must-fix items in the
  ledger's section 22 disposition (line 689) are now in the tree: per-instrument
  counting (`scanner.py:1053-1082`, `:653`) and a distinct provider error with a
  502 (`:671`, `chart.py:1255`). The card can build on `scanner.py`.
- **T06**: the coupling is the coverage half only, and the T06 memo states it at
  `docs/architecture-review/2026-12-09-t06-session-minutes-memo.md:405` and
  `:407`. **This is verified, not assumed**, and it directly contradicts the
  earlier memo's blocking item 2. The evidence is that the gate in question is a
  *data coverage* gate (`lake_query.py:1012` counting bar presence) whose correct
  replacement is `CoverageReport` (`research.py:628-666`), which is the T06
  coverage-half contract, and blueprint`:871` itself routes the removal through
  "this contract" from the T06 card. The calendar half (which minutes a session
  owns, and `ScreenSpec.decision_schedule`) is not needed to decide admission.
  Note one gap the T06 memo's own card names: the new
  `market_data/src/tradex_market_data/coverage.py` does not exist yet (directory
  listing confirms), so step 4 needs either that module or an explicit decision to
  build the report in the route.
- **T41** (proposed, not started, ledger`:687`): the only regression guard on
  `lake_query.py` is the three synthetic parity files, and all 14 of their
  failures are date-locked fabrications. Until they are re-anchored on recorded
  partitions, a change to the lake gate has no trustworthy test.
- **T05**: not a dependency for admission. It gates the calendar half and the
  dated membership of the universe, which step 4 needs only for its denominator.
  If the engineer wants a dated historical universe rather than a current
  directory count, step 4 inherits T05.
- Engineer approval, twice: the live-path opt-in (step 7) and any pytest config or
  test-file lease changes implied by the required tests below.

## 7. Shared contracts affected

- **C02**, universe and coverage (blueprint`:295`): the gate at
  `lake_query.py:1012`, `:1025`, `:1227`, `:1342`, `:497` violates it;
  `CoverageReport` (`research.py:628-666`) is the contract that replaces it.
- **C03**, screen semantics (blueprint`:311`, `:313`): quantization, rank terms,
  ties on instrument ID, dedupe before Top N, and the optional weighted score.
  Affected: `scanner.py:648`, `:689`, `:990`, `:806`; `strategy.py:93-104`.
- **C01**, market observation availability (the `interval_end` exclusive rule):
  affected at `lake_query.py:639`, the inclusive scan minute, and at
  `scanner.py`'s decision-clock window.
- **C10**, API and qualification states, `coverage_policy STRICT |
  EXPLORATORY_NAMED_SUBSET`: this is the vocabulary step 4 and step 5 should
  publish in the lake response, and the reason the exploratory subset must be a
  separately named universe rather than a floor.
- **AC03, AC04, AC09** (blueprint`:1351-1352` and the AC09 "preserve working Vibe
  routes" rule): AC03 requires the universe and complete declared coverage to be
  resolved before screening, AC04 requires configurable boolean and
  multi-timeframe screening with a deterministic Top N, and AC09 is the reason
  steps 4 and 5 ship additively.

## 8. Required tests

Red before the change is stated per file.

- `trading/tests/strategy/test_scanner_selection_semantics.py` (new): asserts
  that ties break on the immutable instrument key and not on `symbol`
  (`scanner.py:689`), that `definition.rank_by` and `definition.limit` change the
  result, and that the score and the ranking operand are quantized to eight
  places half-even. **Must fail today**: `:689` sorts on symbol, `rank_by` is
  unread, and `limit` is applied only by `top()` at `:806`.
- `trading/tests/strategy/test_scanner_admission_boolean.py` (new): asserts that
  a five-condition screen does not admit a one-condition candidate, and that a
  refused candidate is counted in coverage rather than dropped silently. **Must
  fail today**, because `:648` admits on any single match and the flat
  `Condition` list at `strategy.py:83-89` cannot express conjunction.
- `trading/tests/interface/test_historical_selection_contract.py` (new, named by
  the card at blueprint`:887`): recorded-data Python/SQL feature, predicate and
  rank parity at a pinned 09:50 IST decision instant, plus a stable Top 3 that a
  re-run reproduces byte for byte. **Must fail today** on the SQL side, since
  `lake_query.py:586`, `:589` and `:695` have no final tie-break and `:639`
  includes the scan minute.
- `trading/tests/interface/test_lake_coverage_gate.py` (new): asserts that a day
  holding bars for 25 percent of the counted universe is not admitted under the
  strict policy, that it is admissible and labelled when the caller names the
  exploratory subset, that `universe_count` comes from a dated membership list
  rather than a directory glob (`:400-426`), and that the response's coverage
  object accounts for every member. **Must fail today**: `:1012`, `:1025` are the
  floor, `:1060` hides the label, and `:1077` promotes the partial date to
  `as_of_date`.
- `trading/tests/runtime/test_scanner_as_of_wiring.py`: already asserts the
  live/paper anchor at `:107-118` (`len(results) == 1`) and that backtest and
  replay stay unanchored at `:121-131` (`engine.run(...) == []`). Extend it to
  assert the flag value at the `startup.py:1124` construction, so step 7 cannot
  be reverted by a refactor. The added assertion **must fail today** (flag is
  `False`) and turns green with step 7, or stays red on purpose if the engineer
  defers.
- Tests that must be **updated**, because they pin the behaviour being replaced:
  `test_strategy_scanner.py:120` and `:402` (`score == 1.0`),
  `test_scanner_identity_inc4.py:312`, `:352`, `:393` (`pytest.approx(0.5)`,
  `pytest.approx(2 / 3)`), and `test_scanner_pipeline_contracts.py:161`
  (`isinstance(r.score, float)`). These are the existing tests that already pin
  the count-ratio score; there is currently **no** test pinning the symbol
  tie-break at `:686`, and no test pinning that
  `nifty500_technical.py:32-38`'s fallback is intentional.
- `trading/tests/interface/test_chart_backtest.py`: the coverage contract is
  already pinned at `:533-582` (partial coverage `:564-568`, full coverage
  `:570-582`), the 502 arms at `:471` and `:509`, and the exact recorded ranking
  at `:385-410` with `0.0 <= row["score"] <= 1.0` at `:429`. Any score change must
  keep `:402`'s tuple `(symbol, rank, score, matched)` intact or be updated in
  the same commit.
- `trading/scripts/e2e_smoke.py:167-168` needs `as_of` added to its scanner POST.
  This is a live defect from T07, not a T08 deliverable, and is recorded here so
  it is not rediscovered at integration time.
- The three synthetic lake parity files
  (`test_lake_candles_parity.py`, `test_lake_intraday_parity.py:261`, `:310`,
  `test_lake_breadth_parity.py:127`, `test_lake_momentum_parity.py:192`, `:297`)
  are the current guards on the gate. They must not be edited as part of T08.
  They belong to T41, and step 4's acceptance should not be declared while they
  are red.

## 9. Acceptance criteria

1. AC04: screening is a declared boolean expression over features, filters run
   before ranking, Top N is deterministic, and equal-score candidates order by
   immutable instrument ID (`scanner.py:686`, `lake_query.py:586`, `:589`, `:695`).
2. AC03: no day, and no candidate, enters a strict screen on a coverage floor. The
   route resolves a dated universe and a per-member report before ranking
   (`lake_query.py:1012`, `:1025`, `:426`, `:1746`), and every member has a
   disposition (`research.py:628-666`).
3. Ranking operands and the score are quantized to eight places half-even in both
   evaluators, or the score is declared absent (`scanner.py:987`,
   `research.py:234-259`).
4. The BFF contract does not break: `coreClient.ts` and the seven lake functions
   in `duckdbService.ts` keep working, and `duckdbService.test.ts` passes without
   edits to its fixtures.
5. The live and paper decision semantics are stated one way or the other, with a
   handler for the errors at `scanner.py:615`, `:627`, `:668`, `:681`, and a test
   asserting the flag at `startup.py:1124`.
6. Recorded data only. No new synthetic fixture, and no reliance on the T41 files
   for a green claim.
7. No new engine, no new dependency, no BFF-side financial accounting
   (blueprint`:31`, `:33`, `:34`, `:697`).

## 10. Effort

Blueprint`:885` says 3 days for the whole card. Measured against the tree, the
split is roughly:

- Steps 1, 2, 3, 6 and 8 (scanner semantics, SQL ties, universe fallback, plus the
  four test updates in section 8): 1.5 to 2 days.
- Steps 4 and 5 (lake coverage gate plus additive response, then the visible-field
  flip): 2 to 3 days, and only after T41 lands, because without a real parity
  guard the work cannot be verified. The missing
  `market_data/src/tradex_market_data/coverage.py` is the reason this is not a
  one-line change.
- Step 7 (session opt-in plus error handling): 0.5 day, gated on approval.

So the card as written is 4 to 5.5 days, not 3. The single largest error in the
plan of record is that it treats T08 as a scoring change, when the expensive part
is replacing a directory-count floor with a per-member coverage report on a path
that currently has no honest test.

## 11. Regression risk

- **Highest risk, highest blast radius: the lake gate.** All seven lake endpoints
  feed the Vibe agent and the screener UI today. A stricter gate moves
  `as_of_date` backwards, raises `has_gap`, and therefore increases background
  gap-sync traffic (`duckdbService.ts:220`, `:302`, `:423`, `:456`). If
  `universe_count` semantics change from a directory count to a dated membership
  count, the number printed to the user at `toolRegistry.ts:1098` changes, and the
  501-vs-500 difference becomes a user-visible discrepancy. Ship steps 4 and 5 as
  separate commits for this reason.
- **The chart scanner route is low risk** because it has no client
  (`docs/design/2026-09-13-frontend-integration-map.md:127`; no call anywhere in
  `vibe-trading/`). The one exception is the smoke script
  (`e2e_smoke.py:167`), which is already broken by T07.
- **The score change breaks pinned expectations** in four files (section 8). Any
  move from `float` to `Decimal` on `ScannerResult.score` (`strategy.py:110`) is a
  wire-format change in `chart.py:1270` and would need a documented migration.
- **The session opt-in is latent-only today**, since no production caller exists
  (`session_impl.py:113`, `cli.py:267-269`), which cuts both ways: it is safe to
  set now and it is easy to forget to handle later. The unsafe combination is
  opting in without an error handler and then adding the caller in a different
  card.
- **The tree is moving.** `scanner.py` gained 186 lines during this read. Anyone
  implementing T08 must re-read `scanner.py`, `chart.py` and `contracts.py` before
  touching them; the line numbers here were valid at 00:21 on 2026-12-10 and this
  file does not update itself.
- **Nothing here is integrated.** The ledger records T07 as APPROVE WITH FINDINGS
  and not integrated (`:25`), so T08 builds on an uncommitted tree.

## 12. Parallel eligibility

Blueprint`:885` sets the parallel rule for T08 as "no other scanner/lake-query
writer". Against the current tree that rule is already violated in practice: the
process editing `scanner.py` for the T07 must-fix was still writing at 00:21 today,
and the earlier memo for this card exists precisely because a lane started before
T07's must-fix landed. Practical conclusion:

- T08 cannot start on `scanner.py` until T07's must-fix commits and the tree stops
  moving. That is a sequencing gate, not a lease conflict to negotiate.
- Steps 4 and 5 (`lake_query.py`) conflict with T41, which edits
  `trading/tests/interface` for the same endpoints. T41 goes first, or T08's lake
  steps wait.
- Steps 1 to 3 and 8 (scanner) can run in parallel with T41, since they touch
  `trading/tests/strategy` and `strategy/`, not the lake.
- Step 7 touches `runtime/`, which no other card in this batch owns.
- The three slices are separable and do not share a test directory, so a T08a
  (scanner semantics) and T08b (lake coverage gate) split would let T08a start as
  soon as T07 commits, while T08b waits on T41 and the T06 letter.

## 13. Open questions for the engineer

1. **D1, the score shape.** Do you want a declared weighted score (real
   `ScreenSpec` semantics, weights stored, `verify_screen_row_score` passing, and
   a `float` to `Decimal` wire change), or do you want the count-ratio kept and
   demoted to a display heuristic while ranking moves onto declared rank terms?
   The earlier memo's options A, B and C (`2026-12-10-t08-contract-gap-memo.md:157-173`)
   frame the same choice; C03:311 makes the weighted score optional, so this is a
   product question about what the screener claims, not a contract requirement.
2. **Does `ScannerResult.score` stay a `float`?** It is a wire field at
   `chart.py:1270` and a pinned type at `test_scanner_pipeline_contracts.py:161`.
   Quantizing to 8 places is compatible with float; a `Decimal` score is a
   migration.
3. **T06 letter, and does the coverage half unblock step 4?** The decision line at
   `2026-12-09-t06-session-minutes-memo.md:409` is still blank. Steps 4 and 5
   cannot be verified without it, and step 4 needs a ruling on whether
   `market_data/src/tradex_market_data/coverage.py` is created in T06 or in T08.
4. **Is the live and paper strict opt-in approved, refused, or deferred behind a
   soak?** This is the live-path question, and it is a decision, not a suggestion.
   The mitigating fact is that `as_of` is already wired at `startup.py:1123`, so the
   only change is what happens when a scan reads nothing.
5. **Do you accept more background gap sync?** A stricter lake gate raises
   `has_gap`, and `duckdbService.ts:220`, `:302`, `:423`, `:456` react to it by
   triggering sync. If that is unwanted, the gate and the sync trigger need to be
   decoupled, which is a BFF change and therefore outside this card's Files list.
6. **Who owns `run()` on the session scanner?** `startup.py:1473` promises
   `session._scanner_engine.run(definition)` works, and nothing calls it. Either
   name the card that adds the caller, or delete the promise, because an
   unwired engine with undecided failure semantics is exactly the shape that
   becomes a live incident later.
7. **Is the missing-universe fallback at `nifty500_technical.py:32-38` intended?**
   It replaces a 500-symbol universe with three names and reports success. If
   intended, the coverage object must say so; if not, step 8 is a two-line fix.
8. **Should T08 split into T08a (scanner) and T08b (lake coverage)?** The 3 day
   estimate at blueprint`:885` is not reachable in one slice given steps 4, 5 and
   the T41 dependency.
