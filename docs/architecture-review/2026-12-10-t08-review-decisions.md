# T08 review decisions, seven letters owed

**2026-12-10, from A0.** Both T08 slice reviews came back **approve with findings** (ledger
`docs/architecture-review/2026-12-09-blueprint-task-ledger.md` §31 and §32). Most findings are already
being fixed inside their own leases. Four could not, because each one either crosses a lease or contradicts
something this plan told a lane to do. A fifth, **D-E**, was added at 09:58 when T41 closed (ledger §35), and
**D-D has since been answered by the artifact rather than by a letter**, and a sixth, **D-F**, was added at 17:12
when a probe meant to size the test-hermeticity class instead found the test guards spelling the datalake path
themselves (ledger §39, premise corrected in §40). A seventh, **D-G**, was added at 17:25 when verifying Task
1U's write set showed the same relative literal still live in one library class and three operator scripts
(ledger §42). Each entry below has options, effort,
risk, a recommendation, and a blank line. Answer with letters. Two recommendations changed during the morning
and the memo says so at the entry: **D-C** moved from A to B, and **D-A**'s scope tripled.

**Line-number caveat, added at 10:10.** Everything cited here was verified in source by A0 on 2026-12-10
against hash `69f0dc52` (1284 lines) for `strategy/src/tradex_strategy/core/scanner.py`, and that file has
since moved to `c61df893` (1298 lines) when Task 1R landed (ledger §34). A0 re-checked every scanner citation in
this memo against the new file: `ScannerRankUnavailableError` is still at `:191`; the `rank_by` refusal that
D-A cites as `:629-634` is now `:633-637` (condition at `:633`, raise at `:634`); the `ValueError` arm D-A
cites as `:626-629` is now `:628-632`; and the coverage dict `_coverage` returns, which D-C's table cites as
`:1123-1134`, is now `:1136-1148`. `lake_query.py` is unchanged at
`efe89f04` (2180 lines, 08:47:51), so every citation in D-B, D-C and D-E still points where it was written.
`interfaces/src/tradex_interfaces/routes/lake_query.py`, plus the review reports. Where a number is the
reviewer's measurement rather than A0's, it says so.

---

## D-A. Who may edit `chart.py` to map the unmapped scanner refusals

**The situation.** The scanner engine raises two deliberate, named errors that the chart route does not
catch. One is new: `ScannerRankUnavailableError` (`scanner.py:191`), raised inside `_ranked()` at
`:629-634` when a screen declares a `rank_by` the evaluator does not implement. One is older: a plain
`ValueError` at `scanner.py:626-629` when `validate_scanner_definition` returns problems. The route imports
three of the five error classes (`chart.py:1179-1183`) and arms 502 for provider and universe
(`:1229-1232`) and 422 for data unavailable (`:1256`). Neither error above is caught, and
`interfaces/src/tradex_interfaces/fastapi_app.py` registers exactly two handlers, `:251` for
`HTTPException` and `:293` for `RequestValidationError`, with no generic one. So a refusal leaves the route
as a bare Starlette 500 with no body, while every scanner test and `trading/scripts/e2e_smoke.py` read
`body["error"]["message"]`.

**Why A0 cannot just fix it.** `chart.py` is T07's file. T07 is IMPLEMENTED, A8 reviewed, A0 verified, and
its §22 must-fix increment landed and passed re-review screening. Editing a closed, reviewed lease to add an
error arm is exactly the "do not overwrite another agent's changes, integration happens at controlled
checkpoints" boundary, and my §28 ruling to leave it alone was reversed on the substance but not on the
lease.

**What is right about the mapping itself, so the letter is short.** Not 422: `ScannerRunRequest`
(`contracts.py:131-143`) carries only `id`, `window_days` and `as_of`, so the client cannot have sent the
bad `rank_by`. Not 503: this route reserves that for `no_session` and `live_orders_disabled`. So 500 with
`detail=str(exc)`, one `except` arm, plus the same arm widened to the pre-existing `ValueError`. A0's one
correction to the reviewer: the `ValueError` is a deployment-time misconfiguration rather than a request-time
input, so the fix buys a readable envelope, not a new client-facing meaning.

**D-A grew, and it happened while this memo was open.** A8's re-review of T07's §22 increment (ledger §36,
2026-12-10 10:07) reproduced both of its must-fixes and added **two more findings that live in `chart.py`**,
so answering D-A now buys three things rather than one arm:

- `chart.py:1215-1219` builds `BulkPrefetchMarketProvider` **outside** the `try` at `:1227`, and that
  constructor does the read itself (`market_data/src/tradex_market_data/market_provider.py:354`,
  `frame = self._store.read(...)` inside `__init__`). So a corrupt partition or an `OSError` from the lake is
  a bare 500 on the route whose own docstring at `:1171-1174` promises a 502 for dependency failure. A0
  verified the constructor line in source; A8 verified the reachability of an empty-but-non-raising root.
- The 502 arm covers only *raising* reads. A misconfigured root that answers empty for everything produces
  `ScannerDataUnavailableError` → 422 (`chart.py:1256-1259`) with no raise anywhere, which is
  indistinguishable from a genuinely empty window. A8's own note is that this needs a reachability signal,
  not a count, so it is a design question rather than an `except` clause, and it stays out of scope for the
  letter's first increment.

A0 recorded one correction against the same review: it recommends deduplicating the scanner's coverage lists,
which A0 measured would break `with_data + without_data == instruments`, an identity
`test_lake_coverage_gate.py:173-177` asserts on the sibling endpoint. That fix went to **Task 1S** in the
scanner's own lease and needs no letter.

- **Option A.** A T08 lane adds the one `except` arm in `chart.py`, with a test in
  `trading/tests/interface/test_chart_backtest.py`, and the increment is labelled a T07 follow-up in the
  ledger. Roughly 15 minutes, one route line plus one arm plus one test.
- **Option B.** Reopen T07 as IN_PROGRESS for this increment, so the reviewer who already knows that file
  gates it. Half a day because a re-review is due on T07 anyway (the §22 must-fix increment never got one).
- **Option C.** Leave it. The refusal is unreachable on the three shipped screens, all of which declare
  `rank_by="score"`, and `top()` has zero production callers.

**Recommendation: B, more firmly than when this memo was written.** The premise below it ("re-review is
already owed") has since been satisfied — §36 records A8 reading this exact increment and returning these
exact findings — which strengthens B rather than weakening it: the reviewer who named the two `chart.py`
items has already held the file. T07's lane owns the route, and the increment is now two mechanical arms
plus one open design question about how a route tells "unreadable" from "empty". A second lane editing a
reviewed route for three findings, one of which it may design differently, is how attribution gets lost in a
tree with this many concurrent writers.

**Decision:** ______

---

## D-B. Keep or delete the `CoverageReport` construction in the lake screener

**The situation.** Task 2 made `/api/lake/intraday-screener/run` the first production consumer of
`tradex_domain.research.CoverageReport` (`:1012-1031`). It validated the object, took two integers from it,
and returned a hand-built six-key dict instead (`:1035-1042`), so `calendar_version` and
`universe_snapshot_id` never reach the wire. A0's §29 said they did; the reviewer corrected that and A0
confirmed it in source.

**What is wrong with the object as built, in order of how much it matters.**

1. Its guards cannot fail here. `expected_members=len(members)` and
   `evaluated_members=len(members) - len(without_data)` come from the same set, so the
   `evaluated_members <= expected_members` rule at `research.py:646-666` is satisfied by construction. The
   docstring at `:966-970` tells the next reader that "the same T06 contract guards them: one disposition per
   member", and `per_member_status` is not validated at all.
2. `evaluated_members` here means "had a bar that day". C02's `evaluated` means "was assessed", which is all
   501. Same field name, opposite meaning, in the type that is supposed to be the shared vocabulary.
3. `missing_intervals=()` asserts there are no gaps in the declared window. On the live lake the gate day
   holds no bar for 241 of 501 members (501 minus the 260 A0 measured in §29). Blueprint `:295` says unknown
   data loss must invalidate rather than silently remove a candidate. So the disclosure object contains the
   exact silence the contract exists to prevent, and then gets thrown away.
4. `calendar_version="nse_holidays_2026"` at `:1022` is a code constant dressed as a version string. The
   project's own recorded manifest states no `calendar_version` string exists
   (`trading/tests/fixtures/recorded/manifest.json:323`, `:741`), and the count consults no calendar.
5. `universe_snapshot_id=f"lake:ohlcv:{len(members)}"` at `:1013` is a row count used as an identity, so two
   different 501-name universes share one id. Zero readers today, so it is decoration rather than a hazard.

**Why this is a letter and not a lane fix.** The plan told the lane to "reuse `CoverageReport` as the shape".
That instruction was A0's. Reversing it is A0's to propose and the engineer's to approve, and the type's first
production use sets the precedent every later C06 and C10 consumer will copy.

- **Option A. Delete the construction** (`CoverageReport` and `QualificationLevel` imports at `:976`, the
  build at `:1012-1031`, keeping the dict). About 15 lines removed, **zero change to what any client
  receives**, and the unsound `calendar_version`, `universe_snapshot_id` and `missing_intervals` all vanish
  with it. The disclosure stays honest because it was always the dict. Risk: the type loses its one
  exercised caller until C06 or C10 needs it, so a contract drift in `research.py` goes unnoticed a while
  longer.
- **Option B. Repair it in place.** `evaluated_members=len(members)`, a separate key for the had-data count,
  `calendar_version="unversioned_code_constant:NSE_HOLIDAYS_2026"`, a hashed membership id, and a real
  `missing_intervals` or an explicit reason map. Roughly half a day, and it forces the C02 wording question
  at the same time. Risk: it keeps an object whose output nobody reads, which is what created the false
  sense of validation.
- **Option C. Leave it exactly as shipped** and add a `shortcut:` comment naming the four defects. Cheapest,
  and it preserves the misleading "the contract guards this" docstring, which is the part A0 would rather not
  keep.

**Recommendation: A.** It deletes code rather than adding it, it removes the wrong precedent instead of
cementing it, and it changes nothing on the wire. If you want the type exercised, that belongs in a C06 or
C10 task where a caller actually consumes the report.

**Decision:** ______

---

## D-C. One field named `coverage`, two different types

**The situation.** Task 2 added `coverage` to the lake screener response. T07 added `coverage` to the chart
scanner response. The two now disagree on the same key:

| Key | chart scanner (`scanner.py:1123-1134`, documented at `contracts.py:328`) | lake screener (`lake_query.py:1035-1042`) |
| --- | --- | --- |
| `instruments` | int | int |
| `with_data` | int | int |
| `without_data` | **int** (a count) | **list of up to 501 names** |
| `reads_failed` | int | absent |
| `symbols_without_data` | list capped at `_COVERAGE_PREVIEW` | absent |
| `symbols_truncated` | bool | absent |
| `decision_clock` | ISO string or null | absent |
| `selected_date`, `date_source`, `policy` | absent | present |

Nothing reads either object yet. A0 grepped `vibe-trading/` (via the reviewer) and the routes: no consumer of
`coverage.without_data` anywhere. So this is not a live break; it is a vocabulary decision being taken twice
in two different directions, and the chart side has already been through A8 review.

**Why it matters even with no consumer.** Two sibling screening endpoints are the most likely pair to be
rendered by one component. If that component writes `coverage.without_data` into a badge as a number, one
endpoint shows `241` and the other shows an array, and the failure is silent because both are "truthy".

**Third sighting, found by a reviewer looking for something else.** A8's T07 re-review (ledger §36) walked
into the same collision while reading for a different question and reported it independently. A0 then counted
how far it is already pinned, and it is worse than "two shapes exist": **five green test sites hard-code the
two answers on one key.** The scanner emits the integer at `scanner.py:1139` (`"without_data":
len(without_data)`), and `trading/tests/interface/test_chart_backtest.py:581` asserts `coverage["without_data"]
== 0`. The lake emits a list, and three assertions depend on it being one:
`test_lake_coverage_gate.py:175` and `:208` both call `len(coverage["without_data"])` inside the identity
`with_data + len(without_data) == instruments`, `:193` asserts it equals a set difference of names, and
`test_lake_intraday_parity.py:524` sorts it. So the disagreement is now frozen in **both** directions by
passing tests, which is the strongest argument yet for settling it before a shared renderer exists. A0's
earlier "no consumer anywhere" stands with its scope fixed: **no production consumer, several test
consumers.**

- **Option A. Adopt T07's vocabulary in the lake object**: `without_data` as the count, plus
  `symbols_without_data` as the sorted, capped preview. **The cost of this went up this morning and A0 is
  correcting its own estimate.** The memo first said "20 minutes, a field with no consumer". It has four
  green assertions that require the list (`test_lake_coverage_gate.py:175`, `:193`, `:208`, and
  `test_lake_intraday_parity.py:524`), and all four live in files **T41 owns and §35 closed**, so option A
  is a route edit plus four test edits inside a lease that is not open. Still the right shape, but it needs
  T41 reopened or a new lease, and it should not be described as free.
- **Option B. Keep both shapes and rename the lake key** to something that says what it is, for instance
  `universe_presence`, since the lake genuinely enumerates membership while the scanner counts read outcomes.
  Now the cheaper of the two by a wide margin: one key rename on the lake side, four test sites updated the
  same way, and the `with_data + len(presence_missing) == instruments` identity stays intact. Call it 40
  minutes rather than 20.
- **Option C. Do nothing and document it** in `contracts.py` so the next author meets the disagreement
  on purpose.

**Recommendation: B, and A0 is reversing its own first answer here.** A0 wrote "adopt T07's vocabulary" when
it believed the lake field had no reader. It has four, all of them passing tests inside a task §35 closed, and
the underlying facts genuinely differ: the scanner counts **read outcomes** (it asked, the provider answered
nothing) while the lake enumerates **membership presence** (it listed the partitions on disk). Those are two
measurements, not one field typed twice, so one name was always the wrong goal. B costs less, breaks nothing,
and leaves A available later as part of a real C06/C10 coverage task rather than as a rename bolted onto slice
2. If the engineer still prefers A, the honest version of it reopens T41's lease for four test edits.

**Decision:** ______

---

## D-D. Goldens must normalize the new coverage block, or the parity baseline keeps moving

**ANSWERED BY THE ARTIFACT, ledger §35 — kept here so the record stays readable, and ratification is the only
thing still owed.** T41 captured the coverage block into `golden/intraday.json` (option A's outcome) but needed
no `<TODAY>` token: the suites pin `lake.datetime` to a `PinnedClock` returning `datetime(2026, 9, 30, 20, 0)`
and assert the pin reaches the route, so `selected_date` cannot rot with the calendar. That is better than what
this letter proposed. The interface baseline it was guarding is now quotable as **1 failed, 772 passed,
1 skipped, EXIT=1**, the single red being D-E, and `test_run_matches_golden` closed with the re-capture.

**The situation.** `trading/tests/interface/test_lake_intraday_parity.py:308` asserts
`route_body == _load_golden("intraday")["run"]`. The golden holds ten keys and no `coverage`, so Task 2's
additive key turned that case red for a new reason, and the directory baseline recorded in ledger §22 as
14 failed is now **15** (A0 measured the parity file alone at 4 failed, 6 passed, EXIT=1). T41 owns the
parity files and the goldens; slice 2 correctly refused to touch them and reported the collision instead.

Two of the three clock-dependent fields in the new block are a problem for a captured golden, and one is not:

- `without_data` ordering is **fine**. `_lake_universe_symbols()` at `:400-415` ends in `sorted(...)`, which
  is how A0's §29 golden-ordering worry got refuted.
- `selected_date` and `with_data` follow `datetime.now()` through the `months_back` window, exactly the
  dependence `trading/tests/interface/capture_lake_goldens.py` already normalizes for today's date with a
  `<TODAY>` token at `:26` and `:46`.

So the block is golden-able. What is needed is a decision about whether it belongs in a golden at all.

- **Option A. Extend the existing `<TODAY>` normalizer** to `coverage.selected_date` and
  `coverage.with_data`, and capture `coverage` into `golden/intraday.json["run"]` with the rest. Small, and
  it means the golden now pins the disclosure contract as well as the rows.
- **Option B. Strip `coverage` from the captured body** and let
  `trading/tests/interface/test_lake_coverage_gate.py` be the only place the disclosure is pinned. The parity
  test keeps testing parity, which is what its name says.
- **Option C. Re-capture with the raw clock-dependent values** and accept a golden that goes red as the lake
  advances. This is the disease T41 exists to remove, so it is only listed for completeness.

**Recommendation: A**, with one condition: the normalizer must be the same token mechanism the script already
uses, not a new bespoke exception in the test, or the parity test grows its own second definition of "what a
golden means". C is unacceptable under the no-synthetic rule as well as being unstable, since rewriting a
golden to a value the code produces today is fine, but writing a date the lake does not hold is not.

**Also owed here, and it is T41's, not a new decision:** the same run showed `test_run_matches_golden` among
the four failures, so T41's re-capture has to land before the interface baseline can be quoted as anything
other than "15, cause known, waiting on T41".

**Decision:** ______

---

## D-E. `/api/lake/momentum` returns different symbols on identical calls

**Found while closing T41, measured by A0 on 2026-12-10, not argued.** The route was asked the same
question twice over the same recorded parquet files with the clock pinned, and it answered differently.

Six identical `POST /api/lake/momentum` calls with the suite's own `WEAK_PAYLOAD` produced **two distinct
response bodies** (four copies of one, two of the other). They differ in exactly one place, row 5 of 5:
`RRKABEL` in the majority body, `KIRLOSENG` in the other. Widening the same call to `limit=40` shows why:
positions 5 and 6 both carry `momentum_score = -28.36`, and that is the only tie group of size 2 in the
top 40. The selection at `interfaces/src/tradex_interfaces/routes/lake_query.py:2005` is

```sql
ORDER BY l.momentum_score {order_dir}
LIMIT {limit}
```

with no second sort key, so which of the two tied names survives the `LIMIT` is DuckDB's physical order,
which is not defined and changes between runs of the same query. **The churn has two shapes, both
measured.** At `limit=5` it changes *membership* (the 5th slot flips between two tied names). At
`CLAMP_PAYLOAD`'s `limit=9999` it changes only *sequence*: three calls returned the same 50 rows every
time (`same_multiset_as_golden=True` on all three, `run-to-run same_multiset=True`), and call 2 was a
different **order** of the same 50. `STRONG_PAYLOAD` was stable across three calls, because nothing ties
at that boundary. The two other sites in the same file are `day_rank` at `:708` (`row_number() OVER
(PARTITION BY dt ORDER BY {order_expr})`, already owed as "unstable `day_rank`") and the screener's
`ORDER BY l.rank_score DESC LIMIT {limit}` at `:862`.

**The obvious alternative explanation is ruled out.** The lake did not move under the probe:
`find data/ohlcv -name '*.parquet' -newermt '-2 hours'` returns nothing, and `data_max_date` and
`universe_count` sit inside the 11 items the two distinct bodies agree on, so the inputs were identical
byte-for-byte. The nondeterminism is in the query, not the data.

**Why it is a decision and not just a fix.** It edits production SQL in `interfaces/`, which is under the
T08 lease and is already waiting on D-B and D-C in the same file, so A0 will not touch it unilaterally.
It also decides what T41's goldens can mean: an exact-equality golden for this endpoint freezes one of two
equally ordered answers, which is why **the interface directory now contains a case that passes or fails
according to the run** (the first full battery after the re-capture failed `test_weak_direction_matches_golden`,
a second battery on the same tree failed `test_route_clamps_match_golden`). The blueprint's rule for exactly
this case is that a genuine disagreement is reported, not absorbed, so A0 left the case red rather than
moving the expectation or changing a payload's limit to dodge the tie. A0 parsed the second red at `-vv` rather than trusting its short repr: identical top-level and row key
sets, 50 rows on both sides, **zero differing field values**, and one positional swap at index 30 between
`PFOCUS` and `GESHIP`, the only pair tied at `momentum_score 32.35`. A lane had called that a row-schema
mismatch; it is not one, and that is the direct evidence that **option B cannot work**, since re-capturing
freezes whichever of the two orders the engine returned that day.

**What the fix actually touches, checked column by column at 10:03 so option A is executable without a
second reading.** Three sites need a key, two need nothing, and one of the three is not what it looked like:

- **`:708` already sorts on two keys, so it needs a third.** `order_expr` is built at `:599` as
  `{rank_col} ASC, rel_vol DESC` and at `:602` as `{rank_col} DESC, pre_ret_pct {ret_dir}`. So its ties
  require both values equal, not one, and the `symbol` column is in scope: the `features` CTE that
  `filtered` selects from opens `SELECT symbol,` at `:679`. `symbol ASC` is expressible; the alias is not
  `l` here.
- **`:862`** reads `l.*` from the `latest` CTE at `:793`, whose projection opens `symbol,` at `:795`, so
  `l.symbol ASC` is valid.
- **`:2005`** reads from the `latest` CTE at `:1987`, which is `SELECT * FROM universe_eval`, and
  `universe_eval` projects `symbol` at `:1962`, so `l.symbol ASC` is valid there too.
- **`:1163` and `:1455` need no key of their own.** Both order on `day_rank`, and `row_number()` makes
  `day_rank` unique inside its `PARTITION BY dt`, while `day_filter` at `:1124-1131` forces exactly one `dt`
  on both branches (the coverage-count subquery or the literal `as_of_date`). So the picks query and the
  trade-row query inherit determinism from `:708` rather than adding a fourth sort.

**A0's honest limit on that list.** It comes from reading source, not from running the route. The tie *size*
is measured only for `:2005` (positions 5 and 6 at `-28.36`). Whether `:708` and `:862` tie in practice on
the recorded lake is unmeasured, which is why option A's stability test belongs on the momentum endpoint
that is known to flap and not spread across all three.

**How much of the golden suite this actually threatens, measured at 10:52 so the letter is cheap to answer.**
A0 parsed all 13 files in `trading/tests/interface/golden/` and counted duplicate values in every numeric
column of every case: **`momentum.json` is the only file with a tie in a column the route sorts on**, and only
in its `clamps` case, where exactly two rows share `momentum_score = 32.35` (that is the swap that made a
battery red). `vol_ratio` ties exist in three cases and are inert because nothing orders on them. The other
twelve goldens, `screener` included, have no tied numeric column anywhere. So option A's scope is one sort key
fixing one flapping case, not a re-anchoring of T41.

| Option | What it means | Effort | Risk |
| --- | --- | --- | --- |
| A | Add a `symbol ASC` tie-break to the three `ORDER BY` sites (`:708` as a third key, `:862` and `:2005` as a second), plus a stability test that calls the endpoint twice and asserts byte-equal bodies | 40 min | Wire order changes only where a tie already exists; three sites reviewed at once |
| B | Fold it into the already-owed `day_rank` decision and do all three sites in one pass with one review | same code, later | leaves one interface test red meanwhile |
| C | Accept the flap and mark the momentum case expected-fail | 5 min | ships a Top-N whose membership is a coin flip into the reference scenario, which asks for a **stable** Top 3 |
| D | Change the fixture's limit so it stops landing on a tie | 5 min | hides a production defect inside a test input; the tie still decides real screens |

**Recommendation: A.** The reference scenario's acceptance criterion is a stable Top 3, so this is not
cosmetic, and the cheapest honest version is the sort key plus the double-call test. B is acceptable if
the engineer wants one review for all three sites; C and D both leave the platform returning different
answers to the same question.

**Decision: A, applied 2026-12-12.** `interfaces/src/tradex_interfaces/routes/lake_query.py` now orders
momentum by `l.momentum_score {order_dir}, l.symbol ASC`. The other two sites had already been fixed in a
later edit — `order_expr` at `:648`/`:651` and `l.rank_score DESC, l.symbol ASC` at `:911` both carry a
`symbol` key — so momentum was the only one left. Proof: two uncached identical `WEAK_PAYLOAD` calls now
return byte-equal bodies (`test_identical_calls_return_identical_bodies`), and a tie group comes back in
symbol order (`test_tied_scores_are_ordered_by_symbol`). The tied slot at the limit boundary flips from
`RRKABEL` to `KIRLOSENG` (both at `-28.36`), so `golden/momentum.json` was re-captured: the diff is that
one row plus the provenance hash, and the deterministic answer is the one now frozen.

---

## D-F. Seven test guards that spell the datalake path, and 65 interface cases that cannot decline a missing lake

**Found at 17:08 while trying to measure something else, and A0's first reading of it was wrong.** The
question was how the remaining lake-dependent tests behave on a checkout without `data/`. A0 ran
`test_lake_candles_parity.py` with `TRADEX_DATALAKE_ROOT=/tmp/empty_lake` and, separately, from a cwd with no
`data/`, and got **18 passed** and **37 passed**. The tempting conclusion was that those files do not need the
lake. They do need it: `trading/tests/interface/test_lake_candles_parity.py:130-139` constructs its client with
`lake_client(lake_root: Path = DATA_ROOT)` and calls `mp.setenv("TRADEX_DATALAKE_ROOT", str(lake_root))`, where
`DATA_ROOT` is `Path(__file__).resolve().parents[3] / "data"` (`:54-56`). The harness overwrites the
environment A0 set, so neither probe was lake-less at all. The finding is not the pass count, it is the split
this reveals.

**The two notions, both currently in force.**

- **cwd-relative.** The three scanner test files ask `ParquetStorage("data/")`, a *relative* path, from inside
  their guards. Measured on this machine, which has a complete recorded lake: `test_scanner_data_honesty.py` and
  `test_scanner_timeframe.py` skip 4 and 5 cases respectively when pytest is started from `/tmp/nolake_probe`
  and pass everything when started from the repo root. Same tree, same data, different cwd, different signal.
- **absolute and self-pinned.** `interfaces/src/tradex_interfaces/routes/lake_query.py:119-123` reads
  `TRADEX_DATALAKE_ROOT` and otherwise falls back to `Path(__file__).resolve().parents[4] / "data" / "ohlcv"`,
  and the interface harnesses set that variable themselves. Those files are therefore immune to cwd, and with
  **zero `pytest.skip` sites** across 65 cases (`test_lake_candles_parity.py` 18, `test_lake_intraday_parity.py`
  20, `test_lake_momentum_parity.py` 8, `test_ingestion_contract.py` 19) they have no mechanism to decline. On a
  true fresh clone the answer is hard failure, not skip: the assertions need non-empty rows and the harnesses
  read recorded parquets directly (`ANCHOR_ROWS` at `:66-70`). That was an inference when this bullet was
  written, and the next paragraph measures it for two of the four files.

**A0 revised this letter at 17:25 after checking whether the production side already had an answer, and it
does.** `market_data/src/tradex_market_data/paths.py:26` defines `DATALAKE_ROOT` as `$TRADEX_DATALAKE_ROOT` or
`<repo>/data`, absolute either way, and that module's docstring names this exact failure ("every consumer used
to hand ParquetStorage the bare relative literal `data/`"). `trading/tests/interface/test_datalake_root.py`
already enforces the rule over the whole `tradex_interfaces` package with a parse-tree scan (`:160-183`) and
carries an end-to-end regression for serving from a foreign cwd. The split is therefore not two competing
designs: production has one anchored root and a test that defends it, and **seven test guards sit outside that
scan and still spell the path**. That makes the recommended option much smaller than the table below first
said, which is why the table's effort figures are superseded by this paragraph: option A is ~20-30 minutes
across seven files, with no conftest change at all. The second half of D-F, the 65 interface cases with no skip
mechanism and what they do on a clone, is untouched by that and stays with T42.

**Measured at 17:16, with no edit to any file under a lease.** `rsync` copied `trading/` and the root
`conftest.py` into `/tmp/lakeless`, which has no `data/` directory, and the two parity suites were run from
there with the repository's own interpreter and `TRADEX_RUNTIME_DIR` pinned to a temporary directory. Both
files derive `DATA_ROOT` from `Path(__file__).resolve().parents[3]`, so in the copy the harnesses' own
`setenv` pointed the route at a lake that does not exist, which is the clone condition. The two files returned
**21 failed, 5 passed, 0 skipped in 10.76s, EXIT=1** (ledger §41, evidence in `/tmp/lakeless_run.txt` and
`/tmp/lakeless_v.txt`). The five that pass are the four `unreadable_symbols_answer_unavailable` cases and
`test_empty_lake_answers_unavailable`, none of which needed a bar, so a later guard can be scoped per case and
keep them running on a clone. Fourteen failures are plain assertions, one is the test indexing an empty `bars`
list, and **six are `_duckdb.IOException: IO Error: No files found that match the pattern
"<root>/data/ohlcv/**/data.parquet"`, raised from `services/duckdb-analytics/src/duck_analytics/catalog.py:81`
where `_register_views` builds `ohlcv_raw` over `read_parquet(glob, hive_partitioning=true)`**. That last group
is a production path: an absent or empty lake makes the route raise a driver error instead of answering that
there is no data, which is the unguarded path the momentum module docstring says it reported rather than
anchored. `test_lake_intraday_parity.py` (20 cases) and `test_ingestion_contract.py` (19 cases) were not run,
so 39 of the 65 are still an inference.

This does not change the recommendation for the seven guards. It does add a second question that no option in
the table answers: whether the route should answer honestly when the lake is absent, instead of raising a
driver error. That is production code under the T08 lease, so it belongs with T42 and D-B rather than with a
test guard.

**Why this is a letter and not a fix.** Task 1S and Task 1T needed no approval because they moved a guard inside
one test file. Reconciling the roots cannot stay inside one file: either the conftest owns the root (touches
`trading/tests/conftest.py`, which every suite shares), or the interface harnesses stop calling `setenv` (they
sit inside T41's closed lease and D-C's), or the route's default changes (production `interfaces/`, under the T08
lease and D-B's). A0 will not pick among those unilaterally.

| Option | What it means | Effort | Risk |
| --- | --- | --- | --- |
| A | One shared helper in `trading/tests/conftest.py` resolving the lake once (honoring `TRADEX_DATALAKE_ROOT`, else the `__file__`-derived repo root), plus a non-autouse `skip_if_no_lake` that the guards call; migrate the three scanner files to it | 60-90 min, test-only | every suite sees the conftest change, so the regression sweep is the whole per-package run rather than one file |
| B | Keep both notions and document "always run pytest from the repo root", adding a guard that fails fast when `data/` is missing | 10 min | leaves the 65 unguarded interface cases red on a clone and keeps cwd as a hidden input to greenness |
| C | Make the route the single source: harnesses stop calling `setenv` and tests read the same resolved path the route uses | 45 min | edits interfaces harnesses under T41's lease and changes what T41's goldens were captured against |
| D | Fold it into T42 (pytest-config hermeticity), which is already owed, and do the conftest, the markers and the guards in one pass with one review | same code as A, plus config | T42 is blocked on its own approval, so this waits twice |

**Recommendation: A.** It is test-only, it removes cwd as a hidden input for the files this plan already owns, and
it makes T42 a small marker-and-config change instead of an archaeology project. B is a documentation patch over
a live inconsistency; C changes what a closed task's goldens mean; D is acceptable if the engineer wants T42
answered as one unit.

**Decision:** ______

---

## D-G. The relative lake literal is still live in one library class and three operator scripts

**Found at 17:25 while checking Task 1U's write set**, by searching the whole tree for a relative lake spelling
instead of only the seven files the card named. Task 1U's seven test guards are now anchored and A0-verified
(ledger §43), and under `trading/tests` the only remaining hits are prose. Four live sites remain outside the
tests.

- `market_data/src/tradex_market_data/universe_sync.py:112` sets
  `self._datalake_root = datalake_root or Path("data")`. `refresh_universe` reads `self._datalake_root /
  "ohlcv"` at `:127`, so with the default and a cwd that has no `data/`, `ohlcv_dir.exists()` is false,
  `datalake_symbols` is empty, and the delta reports the entire CSV universe as added with nothing removed.
  What `sync_all` does with that delta was not measured.
- `trading/scripts/sync_universe.py:88` builds `ParquetStorage("data")` and constructs
  `UniverseSyncManager(broker=broker, store=store)` at `:96` and `:110` with no `datalake_root`, so the store
  and the manager are both cwd-relative in the same run.
- `scripts/sync_icicilife.py:26` and `scripts/backfill_gap.py:26` build `ParquetStorage('data')`. All three
  scripts connect to a broker before touching storage, so they are operator tools, not services. None was run.

**Why the enforcing test does not see this.** `trading/tests/interface/test_datalake_root.py:160-183` scans the
modules of the `tradex_interfaces` package only, and `tradex_market_data.universe_sync` and the three scripts
sit outside that scan. So the sentence in D-F and ledger §40, that production has one anchored root and a test
that defends it, holds for the interface routes and for the market_data readers that call `datalake_root()`
(`catalog.py`, `window_loader.py`, `market_provider.py`, `fundamentals/store.py`), and does not hold for
`UniverseSyncManager`'s default.

**A second, smaller observation.** `market_data/tests/test_universe_sync_retry.py:8` and `:18` construct the
manager with no root, so those two cases read whatever `data/` the process cwd has. Not measured further.

| Option | What it means | Effort | Risk |
| --- | --- | --- | --- |
| A | Default `UniverseSyncManager` to `datalake_root()` and give the three scripts the same anchored root | ~15 min, production | changes a library default that two tests currently exercise with no root, so the sweep is the whole `market_data` package run |
| B | Leave the default, require callers to pass a root, and document it | ~10 min | `sync_universe.py` still runs cwd-relative end to end, which is the case that reports the whole universe as added |
| C | Extend the parse-tree scan in `test_datalake_root.py` beyond `tradex_interfaces` to `tradex_market_data` and the scripts | ~20 min | enforcement only: it turns the four sites red rather than fixing them, and it edits a shared test file |

**Recommendation: A plus C.** A removes the wrong answer, C stops the next one from landing. B documents a
defect that sits one command away from an operator. The route's driver error on an absent lake (ledger §41) is a
different question and stays with T42 and D-B.

**Decision:** ______

---

## Where each answer goes

| Letter | Blocks | Effort once answered |
| --- | --- | --- |
| D-A | slice 1's fix round item 2, **plus A8's two `chart.py` findings from §36** | 15 min (A) for the arm alone; half a day (B) covers all three, and the third needs a design answer |
| D-B | slice 2's merge | 20 min (A), half a day (B) |
| D-C | slice 2's merge, shape only | **40 min (B, recommended)**; option A now also reopens T41 for four test edits |
| D-D | the interface baseline returning to a quotable number | inside T41's existing lease |
| D-E | the last red in `trading/tests/interface`, and what a momentum golden can mean | 40 min |
| D-F | whether the suite gets one datalake root, and what a fresh clone does to 65 interface cases | ~20-30 min (A, revised at 17:25) for the seven guards, now **done and verified** (ledger §43); the clone behaviour is measured for two files as of 17:16, and the route's driver error on an absent lake is a separate T42/D-B question |
| D-G | whether `UniverseSyncManager` and three operator scripts stop resolving the lake against the process cwd | ~15 min (A) plus ~20 min (C), production plus one shared test file |

The rest of both reviews' findings are already in flight and need no letter: slice 1's coverage
`matched` disclosure, the retargeted refusal test, the `top()` override test, two stale comments and the
identity-gap docstring are dispatched as **Task 1R** in the plan; the three-line `date_source` fix
(`lake_query.py:1123` regex versus `:1191-1199` truthiness, with the `day is None` echo at `:1000-1009`) is
queued as **Task 2R** and deliberately held until D-B is answered, because both edits land in
`_lake_day_coverage` and doing them twice would touch the same function for one decision.
