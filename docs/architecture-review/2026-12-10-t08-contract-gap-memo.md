# T08 readiness: the scanner does not execute the screen contract that already exists

**Date:** 2026-12-10
**Author:** A0 (blueprint coordination lane)
**Status:** Memo only. No source file was changed by this work.

## Why this memo was written, and what happened to the first attempt

T07 landed the decision clock on the chart scanner. The next card in the
sequence is T08, which the blueprint calls "Unify screener predicates, ranking
and Top N" at
`docs/specs/0008-tradex-convergence-execution-blueprint.md:883-891`. A read only
lane was dispatched to prepare it. That lane returned a report describing a
saved memo and a ledger update, and **neither file exists**: no `*t08*` path is
present anywhere in the tree, and the ledger carries no reference to it. Its
three findings were therefore treated as unverified claims and re derived from
the source here. One of them was wrong, and the wrong one was mine to begin
with, because the brief I handed that lane told it to look for something that
does not exist. The ledger records this in section 24.

The real finding is bigger than the one I asked for. T08 does not need a new
scoring design. The design already exists in the tree, is fully validated, and
has no production consumer at all.

## Finding 1: the C03 screen contract is published, audited, and executed by nobody

`domain/src/tradex_domain/research.py` carries the complete C03 shape, which is
task T01's deliverable and is marked VERIFIED in the ledger:

- `ScreenExpression` at `:755-810`. A node is a branch (`kind` of `all` or `any`
  with children) or a leaf (a declared `feature_id`, a `PredicateOperator` of
  `gt/gte/lt/lte/eq/between`, and `Decimal` bounds). It rejects a leaf without an
  operator, a branch with a feature, a `between` with unordered bounds, and a
  branch with no children.
- `ScreenSpec` at `:812-860`. Requires an `expression`, non empty
  `feature_definitions`, non empty `rank_terms`, a positive `top_n`, a
  `decision_schedule` of local times, optional `warmup_requirements` and optional
  `score_weights`, and rejects a rank term, a warmup requirement, or an
  expression feature that is not a declared feature.
- `ScreenSpec.expected_score` at `:873-895`. The score is the declared weighted
  sum, quantized to eight places with half even rounding. A screen with no weights
  has no score. A row whose weighted feature is missing has an unknown score, not
  a zero.
- `verify_screen_row_score` at `:919-963`. This is the audit: it raises when a row
  carries a score the screen does not define, carries no score while the screen
  defines weights, carries a score while a weighted feature is missing, or carries
  a score that is not the screen's own weighted sum.

Search the whole tree for consumers of `ScreenSpec`, `RankTerm`, `ScreenRow` or
`verify_screen_row_score`, excluding the file that defines them, and every hit is
in one place: `trading/tests/contracts/test_research_contracts.py`, 46
references. **No production module imports the screen contract.** The scanner
that serves the trading UI does not use it.

So C03 exists twice. Once as a validated contract that is tested against itself,
and once as a `Condition` list with a float score that the running code uses.
T08's job is the convergence, not the invention.

## Finding 2: what the scanner does today, precisely

`strategy/src/tradex_strategy/core/scanner.py`, current tree:

- Input shape is `ScannerDefinition.conditions: list[Condition]` at
  `domain/src/tradex_domain/strategy.py:93-95`, where `Condition` at `:83-89` is a
  flat record of `name`, `params`, `operator` defaulting to `">"`, and a
  `threshold` that may be `None`. There is no nesting, so **`all` versus `any`
  cannot be expressed at all**, and there are no feature declarations, no rank
  terms, no weights and no decision schedule.
- Admission is OR, at `scanner.py:648`: `if conditions and not
  result.matched_conditions: continue`. Any single matched condition admits a
  candidate.
- Score is at `:990`: `score = matched_count / len(conditions) if conditions else
  1.0`. It is a plain float ratio of how many conditions happened to match. This
  is exactly what C03 forbids in words: the blueprint says a score is "a
  configured weighted sum of explicitly declared features, with weights stored in
  ScreenSpec, never an implicit mixture of units"
  (`docs/specs/0008-tradex-convergence-execution-blueprint.md:311`). Comparing an
  RSI condition against a volume condition and averaging them mixes units.
- Ordering is at `:689`: `results.sort(key=lambda item: (-item[0].score,
  item[0].instrument.symbol))`, then `rank=i + 1` at `:696`.

(The four anchors above are the post-T07 ones, hash `c07b7f0a`, 1231 lines. This
section first cited `:537`, `:846`, `:551` and `:558`, which were correct on the tree
before the must-fix landed and are stale now.)

Two corrections here, one against the blueprint and one against my own brief.

**Second correction (2026-12-10, later the same night): this section's own verdict on
blueprint `:889` was wrong too.** It declared "ignored rank/limit" stale because
`rank` is assigned and `top(definition, limit)` slices. Both halves of that
reasoning fail on the current tree. `ScannerDefinition.rank_by`
(`domain/src/tradex_domain/strategy.py:96`) and `limit` (`:97`) are **never read by
the engine**: a grep for `rank_by` and for `.limit` in
`strategy/src/tradex_strategy/core/scanner.py` returns nothing, so the rank basis is
hardcoded to the score regardless of what a screen declares, and `run()` applies no
limit. `top()` exists at `scanner.py:806` with its own `limit: int = 20` parameter,
but the served path never calls it, `interfaces/src/tradex_interfaces/routes/chart.py:1228`
calls `engine.run(definition)` and takes everything. The only place `limit` reaches
the wire is the scanner listing at `chart.py:988`, which displays the configured
value the engine then ignores. So blueprint `:889` describes the tree accurately and
**belongs in T08's scope as a defect**, which is what the readiness lane found and
A0's first pass did not. What remains true of this section is the narrower point:
`rank` values are assigned deterministically, so the *numbering* is not the bug; the
declared rank rule and the configured limit are.

The defects worth fixing therefore are three, not two: no rank terms and no weights
so the ranking basis is undeclared, ties fall to `instrument.symbol` where C03
requires the immutable instrument ID (blueprint `:311`), and the declared `limit` is
displayed but unenforced.

**Correction (2026-12-10, later the same night): the 25 percent gate is real.** This
section originally asserted "There is no 25 percent admission shortcut anywhere".
That was wrong, and the wrongness was a scope error, not a measurement error: A0
grepped `interfaces/src/tradex_interfaces/routes/chart.py` for a threshold, found
none, checked that file's history, found none, and then wrote the conclusion for
the whole repository. The gate lives in the *other* route, the lake route, which is
what blueprint `:871` means by "the route". Its own card, T06, opens by saying A1
returns data and coverage APIs "not a competing query implementation"
(`:870`) — the query implementation is
`interfaces/src/tradex_interfaces/routes/lake_query.py`, verified present at five
sites:

| Line | Expression | Enclosing function |
| --- | --- | --- |
| `:497` | `HAVING count(*) >= {max(50, universe_count // 4)}` | `_run_breadth` (`:439-524`) |
| `:1012` | `f"HAVING cnt >= {max(25, universe_count // 4)} "` | `_run_run_intraday_screener` (`:930-1088`) |
| `:1025` | `HAVING count(*) >= {max(25, universe_count // 4)}` | same, the `full_coverage_date` arm |
| `:1227` | `HAVING count(*) >= {max(25, universe_count // 4)}` | `_run_backtest_intraday_screener` (`:1090` onward) |
| `:1342` | `[recent_files, max(25, universe_count // 4), lookback_days]` | same, the parameter list for that SQL |

The denominator is a directory count: `universe_count` comes from
`_recent_parquet_files` (`:400-426`, which globs `symbol=*` and returns
`len(existing_symbols)` at `:426`) and from `_latest_lake_date` (`:1730-1746`). So
"25 percent of the symbols that have any partition" is used as a proxy for
"this date has enough data", which is exactly the aggregate-coverage failure T07
just fixed in the scanner, in SQL form. It also silently rewrites the answer:
`:1077` returns `as_of_date` falling back to the gate's own date, and
`full_coverage_date` is popped at `:1060` so the client never sees which date the
gate chose.

So T08's scope is **not** to be revised down. Blueprint `:871` is accurate and
the work is real, in `lake_query.py` rather than in `chart.py`. The correct
disposition for the original finding is narrower than what this section said: the
`chart.py` scanner has no percentage gate (the OR at `scanner.py:537` is its
admission rule), **and** the lake route has four of them. The statement that
"any T08 estimate that assumed this work exists should be revised down" is
withdrawn. What remains true from the original section is the last paragraph's
warning about inherited claims, since it pointed at `:889`, which the tree does
contradict.

One thing the scanner gets right, so that nobody "fixes" it: unknown handling in
values is correct. `:849-855` leaves an unwarmed indicator out of
`indicator_values` rather than reporting `0.0`, with the comment that `0.0` is a
value that passes a "below" threshold, which is how an unwarmed RSI once matched
the entire universe. That matches the C03 stance that a missing feature is
UNKNOWN, never a disguised zero.

## Finding 3: the live scanner is still permissive, and paper never reaches it

Production constructs `ScannerEngine` in exactly two places.

- `interfaces/src/tradex_interfaces/routes/chart.py:1221`, which passes
  `require_decision_clock=True` at `:1225` (this section first cited `:1205` and
  `:1209`; the file grew by the T07 must-fix and A0 re-read it).
- `runtime/src/tradex_runtime/startup.py:1124-1128`, which passes `market`,
  `min_call_interval` and `as_of`, and **not** the flag, so it takes the default
  `False` at `scanner.py:329`.

**A0's framing of this site as "the live and paper call site" was wrong, and the
readiness lane caught it.** `_compose_scanner` returns `None` unless
`wire_strategies` is true (`startup.py:1086`, parameter default `True` at `:434`),
and no server entry point passes true for paper:
`interfaces/src/tradex_interfaces/fastapi_app.py:653` computes
`wire = bool(config.execution.strategy_ids) if mode == "live" else False`, boots
paper with `wire_strategies=False` at `:654-656`, live with `wire` at `:657-660`,
and every other mode with `False` at `:661-664`; `cli.py:489` repeats the same
expression; `runtime/src/tradex_runtime/session_impl.py:625` and `:731` both pass
`False`. So the unanchored engine at `:1124` is constructed **only on a live boot
that declares strategy ids**, and the backtest/replay branch just above it
(`:1087-1099`) is reachable only from a direct `boot(..., wire_strategies=True)`,
which tests do (e.g. `trading/tests/interface/test_safety_wiring.py:115`). The
decision this section asks for is therefore a live-trading decision only, not a
paper one, and the opt-in question is latent on today's tree because no production
caller invokes `run()` on the session engine at all
(`session_impl.py:113` stores it; `cli.py:267-269` prints an empty list).

That is the whole surface, not the "thirteen sites" the earlier report guessed
at. The rest are test constructions. **Two corrections, both from the readiness
lane and both verified by A0 afterwards.** The count is seven strict test
opt-ins, not six: six literals in
`trading/tests/strategy/test_scanner_timeframe.py` (`:167`, `:194`, `:251`,
`:259`, `:288`, `:317`) plus one in the new untracked
`trading/tests/strategy/test_scanner_data_honesty.py:165`, whose `_engine`
helper at `:78` also threads the flag through a parameter. And the default this
section cited as `scanner.py:271` has moved with the T07 must-fix: the parameter
is `require_decision_clock: bool = False` at **`:329`**, stored at **`:399`**, and
the strict guards now sit at `:618` (clock), `:630` (universe), `:671` (provider)
and `:684` (data).

The live and paper path therefore keeps its old behaviour: a missing clock
silently means "now", and a scan that read no bars returns an empty list instead
of an error. `startup.py:1124` sits immediately after the block that builds the
order plumbing, and this blueprint's standing constraint is that live trading
safety mechanisms are preserved, not quietly tightened. Turning strict mode on
there can convert a currently silent empty scan into a raised error on a live
desk. **That is an availability and behaviour change on a trading path, and it
needs the engineer's explicit go ahead, not an implementation choice.** Note the
mitigating detail: `as_of=scanner_as_of` is already wired at `:1127`, and when the
clock exists the value is correct, so opting in mostly changes what happens when
the clock is *missing*, which is the case that should be loud.

## The decisions this actually needs, and where T08 stands

T08 as written cannot start, for one reason and one only: **the chart route's
request shape cannot produce a valid `ScreenSpec`.** The route builds a
`ScannerDefinition` from a symbol list plus `window_days`, while `ScreenSpec`
refuses to construct without declared features, rank terms, and a decision
schedule. So the first T08 question is not which score formula, it is which
surface adopts the contract first and what happens to the caller that does not
supply one.

Three coherent shapes, and the engineer picks one:

- **A. Adapter, scanner unchanged.** Add a mapping inside the scanner from a
  `Condition` list to a synthetic `ScreenSpec` (each condition becomes a declared
  feature, all terms get weight 1, order of conditions becomes the rank terms) and
  emit C03 shaped rows. Oldest callers keep working, nothing is refused, and the
  "implicit mixture of units" survives, now laundered into a contract that claims
  it does not. Lowest risk, weakest honesty.
- **B. Contract at the boundary, strict for new callers.** The route accepts a
  `screen_id` that resolves to a stored `ScreenSpec`, keeps the legacy `conditions`
  request working, and refuses a legacy request only where it would emit a score
  that `verify_screen_row_score` would reject. This is the option that matches the
  blueprint's own words and the constraint that research surfaces must not carry
  independent trading logic. It needs a place to store screen specs, which is a
  real design question, not a free one.
- **C. Replace at the boundary.** The route only speaks `ScreenSpec`. Every legacy
  caller breaks. Cleanest contract, and it collides with the standing constraint
  "do not break existing Vibe Trading functionality without a documented migration
  plan".

**Recommendation: B**, with the tie breaker and the rank basis fixed regardless of
which option is chosen, because those two are small and unarguable. `scanner.py:551`
should order by declared rank terms and break ties on immutable instrument id, not
on symbol. That is a few lines, it aligns with C03:311, and it does not depend on
the storage question.

**Blocking items, in order:**

1. The option letter above. Nothing in T08 can be written without it.
2. The T06 grid decision is **not** a blocker for the ranking and admission work
   here, and should be separated from it. The earlier claim that T08's admission
   work should be "scoped against the coverage half only" is unverifiable as
   written, because it referred to an admission rule that does not exist. What
   genuinely couples to T06 is the `decision_schedule` field of `ScreenSpec`, which
   validates local times and will eventually have to agree with the served session
   grid.
3. Whether the strict opt in at `startup.py:1124` is approved, refused, or deferred
   behind a recorded soak run. This is a live trading path.

## What T08 will need regardless of the option

Tests that must be red before any of this is built, all against real recorded data
and none with fabricated prices, in line with the project's binding no synthetic
data rule:

- A test that the score a producer emits passes `verify_screen_row_score` for the
  screen that produced it. It does not exist for any production path, and it will
  fail against `scanner.py:846` today, because a condition count ratio is not a
  weighted sum of declared features.
- A test that a candidate with one matched condition out of five is not ranked
  above a candidate with five out of five once weights exist. Today, at `:537`,
  both are admitted on equal terms.
- A test that ties break on instrument id and not on symbol, at `:551`.
- A test that a missing weighted feature yields an unknown score rather than zero,
  on the scanner side. The domain already enforces this at `:942-957`; the scanner
  has no equivalent because it has no weights.
- A recorded positive case that exercises selection, which the blueprint requires
  at `:313` ("At least one recorded positive case must exercise selection in
  qualification tests") and which the lake can supply.

## Not checked

This lane did not read the Vibe frontend to enumerate which callers depend on the
scanner response shape, so the migration cost of option B and the breakage of
option C are estimated, not measured. It did not run any test, so nothing here
claims a green or a red. It did not examine the SQL feature path that blueprint
`:889` also folds into T08 ("a SQL compiler over the same definitions"), so the
effort figures in the ledger for T08 remain what the plan guessed, not what the
code shows. The `services/duckdb-analytics` surface, which is untracked, may
already hold part of that compiler and was not opened here.
