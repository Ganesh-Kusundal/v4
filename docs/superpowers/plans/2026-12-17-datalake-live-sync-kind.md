# Datalake Live-Sync Kind Fix Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the live-sync write path emit the lake's canonical `kind="equity"`, migrate the rows it already mislabelled, and stop `lake stats` reporting a known venue ceiling as missing data.

**Architecture:** One literal is the bug. `MinuteBarAggregator` tags regular `NSE:` instruments with the broker's raw segment code `"EQ"`, while every other writer in the lake uses the canonical `"equity"`. Because `kind` is a plain column (not a Hive partition) and no production read filters on it, the split has not yet dropped or duplicated data — it is a latent schema break that the first `kind`-filtering reader turns into silent truncation. Fix the writer, relabel the existing rows through the atomic partition rewriter that already exists, then correct the one measurement that is currently crying wolf.

**Tech Stack:** Python 3.13, pandas, DuckDB, pytest, `tradex lake` CLI.

**Spec:** No separate spec. The evidence is the read-only lake check run 2026-12-17, inlined in §Findings below.

## Global Constraints

- Tests use `--import-mode=importlib --timeout=120` (`pyproject.toml:3`); `testpaths` includes `market_data/tests` and `trading/tests`.
- Package imports are gated by `tests/test_import_boundaries.py`. `market_data` may import `tradex_domain`, `tradex_config`, `tradex_observability` (`tests/test_import_boundaries.py:106-109`) and nothing looser.
- Never write to the lake outside `tradex_market_data.paths.lake_lock`. `LakeWriter.rewrite_parquet` takes it internally (`lake_writer.py:152`); do not add a second lock.
- Keep the lake's canonical `kind` values: `"equity"` and `"index"` (`parquet_storage.py:322` documents the store as `kind="equity"`-only; `sync_service.py:257` and `live_sync.py:119` both write `"equity"`).
- Commit style: `fix(scope): imperative subject` — see `git log` (`fix(research): fill records name their signal; ...`).
- Ponytail discipline: smallest complete diff. No new modules, no new CLI subcommands, no abstraction for a one-time migration.

---

## Findings (measured 2026-12-17, all read-only)

`tradex lake stats`: 27,522 files, 4.6 GB, 208,898,335 rows, 511 symbols, 1220 sessions, `2022-01-03 09:15 → 2026-12-16 15:29`. Fresh as of 00:18 IST on the 17th. No stale symbols.

Integrity clean: 0 duplicate `(symbol, timestamp, kind, timeframe)` rows, 0 `high<low`, 0 non-positive prices, 0 negative volume, 0 null timestamps.

Three shapes are reported by the breakdown, and the third one is the bug:

```
('1m', 'equity', 'NSE', 207795055, 501)
('1m', 'index',  'IDX',    990280,  10)
('1m', 'EQ',     'NSE',    113000, 500)   <- live_sync, 2026-12-16 only
```

`EQ` spans 11:39–15:29; `equity` on the same day stops at 15:14 and holds only one symbol after 11:38. Live sync took over mid-session on 2026-12-16 and switched the label. The two sets do not overlap, which is why nothing broke.

Not bugs, do not "fix":

- **2025-10-21 at 60 bars/day (13:45–14:44)** is the Diwali Muhurat session. Real. `SPECIAL_SESSIONS` (`market_calendar.py:95`) does not list it, but `NSE_HOLIDAY_YEARS = frozenset({2026})` and `cli.py:677` refuse any sync window outside 2026, so the only consumer that could be fooled (`gap_detector.py:77`) cannot reach that date.
- **466,984 symbol-days missing the 15:30 bar** is the documented broker convention, already carved out by `lake_stats`.
- **2026-01-01's 5,385 "missing" bars** are 359 symbols × 15 stamps = exactly 15:15–15:29 — `DHAN_LIMITS.last_1m` (`config/src/tradex_config/broker_limits.py:39`), a venue ceiling, not lost data. That is Task 3.

---

### Task 1: Emit the canonical `kind` from the live aggregator

**Files:**
- Modify: `market_data/src/tradex_market_data/live_sync.py:81` (dead default, wrong value)
- Modify: `market_data/src/tradex_market_data/live_sync.py:161` (the live bug)
- Test: `market_data/tests/test_live_sync.py:46` and `:172` (stale fixture payload)

**Interfaces:**
- Consumes: nothing new.
- Produces: `MinuteBarAggregator.ingest()` / `.flush_due()` return rows whose `kind` is `"equity"` for `NSE:` instruments and `"index"` for `IDX:` benchmarks. `rows_to_frame` (`live_sync.py`) is unchanged; it already passes `kind` through.

- [x] **Step 1: Write the failing test**

`test_minute_bar_aggregator_ohlc_and_delta_volume` (`market_data/tests/test_live_sync.py:16`) already drives the plain `NSE:RELIANCE` branch — the exact branch that writes `"EQ"` — but asserts only the `kind` *column's presence* at line 61-64, never its value. `test_minute_bar_aggregator_supports_benchmark_symbols:214` asserts `kind == "equity"`, and passes, because GOLDBEES reaches `kind` through the `_benchmark_map` branch (`live_sync.py:119`), which was always correct. That asymmetry is why the suite is green against a live bug.

Add one line after `market_data/tests/test_live_sync.py:46`:

```python
    assert bar["symbol"] == "RELIANCE"
    assert bar["kind"] == "equity"
```

- [x] **Step 2: Run the test to verify it fails**

Run: `.venv/bin/pytest market_data/tests/test_live_sync.py::test_minute_bar_aggregator_ohlc_and_delta_volume -v`
Expected: FAIL — `AssertionError: assert 'EQ' == 'equity'`

- [x] **Step 3: Fix both literals**

`live_sync.py:161` is the path that produced the 113,000 bad rows:

```python
                elif inst.startswith("NSE:"):
                    sym = inst.split(":", 1)[1].strip()
                    exchange, kind = "NSE", "equity"
```

`live_sync.py:81` is currently unreachable — both construction sites (`:187`, `:206`) pass `kind=` explicitly — but leaving the wrong value there lets the next caller reintroduce the bug:

```python
    exchange: str = "NSE"
    kind: str = "equity"
```

No other change needed: the volume guards at `live_sync.py:127` and `:169` compare against `"index"`, so they are unaffected.

- [x] **Step 4: Run the test to verify it passes**

Run: `.venv/bin/pytest market_data/tests/test_live_sync.py -v`
Expected: PASS, all tests in the file.

- [x] **Step 5: Correct the stale fixture payload**

`market_data/tests/test_live_sync.py:172` hand-builds a flush row with `"kind": "EQ"`. It does not assert the aggregator's output, so it does not enforce the bug — but it documents the wrong value to the next reader. Change it to `"kind": "equity"` and re-run the file.

- [x] **Step 6: Confirm nothing else writes `EQ`**

Run: `.venv/bin/pytest market_data/tests trading/tests/datalake -q`
Expected: PASS. The remaining `"EQ"` literals belong to *series* codes, not the lake's `kind` column, and must stay: `symbol_resolve.py:120` (`"series": "EQ"`), `instrument_loader.py:316` (`elif "EQ" in segment`), and `market_data/tests/test_lake_writer.py:174`.

- [ ] **Step 7: Commit**  *(not done: the operator chose apply-and-verify without committing.)*

```bash
git add market_data/src/tradex_market_data/live_sync.py market_data/tests/test_live_sync.py
git commit -m "fix(market-data): live sync writes kind=equity, not the raw EQ segment code"
```

---

### Task 2: Relabel the 113,000 already-written `EQ` rows

**Files:**
- No repo files change. One-off command over `data/ohlcv/symbol=*/year=2026/month=12/*.parquet`.
- Reuses: `LakeWriter.rewrite_parquet` (`market_data/src/tradex_market_data/lake_writer.py:142`), which is the existing tmp+replace+fsync single-partition rewriter and takes `lake_lock` for you.

**Interfaces:**
- Consumes: Task 1 must be deployed first, or the next live session re-adds `EQ` rows behind the migration.
- Produces: a lake whose `kind` column holds only `"equity"` and `"index"`.

- [ ] **Step 1: Confirm no live writer holds the lake**

Run: `lsof data/.lake.lock data/.sync.lock`
Expected: no output. If a `tradex sync`/`serve` process holds them, stop and let it finish — `lake_lock` serialises but does not prevent a mid-session relabel racing the aggregator's in-memory bars.

- [ ] **Step 2: Back up only the affected partitions**

```bash
mkdir -p .run-logs/lake-backup-2026-12-17
cd data/ohlcv && find . -path "*/year=2026/month=12" -type d \
  | tar czf ../../.run-logs/lake-backup-2026-12-17/month-2026-12.tar.gz -T -
cd ../.. && tar tzf .run-logs/lake-backup-2026-12-17/month-2026-12.tar.gz | wc -l
```

Expected: a count of 200+ directories. The full lake is 4.6 GB; one month is what the migration touches, so that is what gets a copy. Follows the existing `.run-logs/lake-backup-2026-12-14*` convention.

- [ ] **Step 3: Dry-run the count**

```bash
.venv/bin/python - <<'PY'
from pathlib import Path
import pandas as pd
hits = []
for p in sorted(Path("data/ohlcv").glob("symbol=*/year=2026/month=12/*.parquet")):
    df = pd.read_parquet(p)
    if "kind" in df.columns and df["kind"].eq("EQ").any():
        hits.append((p, int(df["kind"].eq("EQ").sum())))
print(f"{len(hits)} of {len(list(Path('data/ohlcv').glob('symbol=*/year=2026/month=12/*.parquet')))} files hold EQ rows, {sum(n for _, n in hits)} rows total")
PY
```

Expected: roughly 500 of ~511 files. If it reports 0, stop — there is nothing to migrate and the finding was wrong.

- [ ] **Step 4: Apply the relabel**

```bash
.venv/bin/python - <<'PY'
from pathlib import Path
import pandas as pd
from tradex_market_data.lake_writer import LakeWriter

writer = LakeWriter()
changed = rows = 0
for path in sorted(Path(writer.root / "ohlcv").glob("symbol=*/year=2026/month=12/*.parquet")):
    df = pd.read_parquet(path)
    if "kind" not in df.columns or not df["kind"].eq("EQ").any():
        continue
    n = int(df["kind"].eq("EQ").sum())
    df["kind"] = df["kind"].where(df["kind"] != "EQ", "equity")
    assert not df["kind"].eq("EQ").any(), path  # self-check: the only column touched
    writer.rewrite_parquet(path, df)
    changed += 1
    rows += n
print(f"rewrote {changed} partition file(s), relabelled {rows} row(s)")
PY
```

`rewrite_parquet` keeps the file's row order and every other column verbatim; only `kind` is mapped. Expected: `relabelled 113000 row(s)`.

- [ ] **Step 5: Verify the lake reports two shapes**

Run: `.venv/bin/tradex lake stats`
Expected: `shape` line reads `... · 1m equity NSE, 1m index IDX` — the `1m EQ NSE` entry is gone, row count unchanged at ~208,898,335.

Then confirm from the files themselves:

```bash
.venv/bin/python -c "
import duckdb; con=duckdb.connect()
print(con.execute(\"select kind, count(*) from read_parquet('data/ohlcv/**/*.parquet', hive_partitioning=true) group by 1 order by 2 desc\").fetchall())"
```

Expected: `[('equity', ...), ('index', 990280)]` and no `EQ`.

- [ ] **Step 6: No commit**

Nothing in the repo changed. If a `docs/` note is wanted later it belongs in CLAUDE.md's datalake section, which already refuses to carry lake measurements.

---

### Task 3: Stop reporting the Dhan venue ceiling as missing bars

**Files:**
- Modify: `market_data/src/tradex_market_data/lake_stats.py` (constants block `:60-80`, `_PER_DAY_SQL` `:130-159`, `measure` `:239-266`, `render` `:300-325`)
- Test: `trading/tests/scripts/test_datalake_stats.py`

**Interfaces:**
- Consumes: `DHAN_LIMITS.last_1m` from `config/src/tradex_config/broker_limits.py:39` (already `time(15, 14)`; `market_data` already imports `tradex_config` in six modules including `gap_detector.py:35`).
- Produces: two new report keys, `tail_short_bars_total` and `days_with_tail_shortfall`, and a redefined `interior_short_bars_total` measured over 09:16–15:14 instead of 09:16–15:29. `cli_lake._cmd_stats` passes the dict through unchanged, so `--json` gains the keys without edits.

Why this is a bug and not a tuning: `lake_stats` is the tool CLAUDE.md points agents at instead of asserting numbers (`CLAUDE.md:370-390`), and its stated reason for existing is that a source convention must not be laundered into a gap figure — it says so at `lake_stats.py:23-28`. Yet it measures interior density to 15:29, a stamp only Upstox and live polling can serve. The audit already got this right: `cli_lake.py:185` measures "09:16-15:14, the window both brokers can serve". So this task makes the reporter agree with its sibling, and removes the false alarm that made 2026-01-01 the lake's worst day.

- [x] **Step 1: Write the failing test**

Append to `TestMeasure` in `trading/tests/scripts/test_datalake_stats.py`. Reuse the existing `_bars(symbol, day, minutes, start_minute=15)` helper (`:37`), which emits bars from 09:15, and `ParquetStorage.upsert`, which writes `kind="equity"`.

```python
    def test_bars_past_the_dhan_ceiling_are_a_ceiling_not_a_hole(self, tmp_path):
        """Dhan's NSE 1m series stops at 15:14 (measured, broker_limits.py:39).

        A symbol stored only to the ceiling holds the complete *fetchable*
        session. Counting its absent 15:15-15:29 tail against interior density
        is what made 2026-01-01 the lake's worst day at 5,385 bars, all of them
        a venue limit no backfill can reach.
        """
        store = ParquetStorage(tmp_path)
        from datetime import datetime, timedelta

        def session(symbol: str, last: str) -> pd.DataFrame:
            start = datetime(2026, 7, 1, 9, 16)
            end = datetime.fromisoformat(f"2026-07-01 {last}")
            stamps = [start + timedelta(minutes=i) for i in range(int((end - start).total_seconds() // 60) + 1)]
            return pd.DataFrame([
                dict(symbol=symbol, exchange="NSE", kind="equity", timeframe="1m",
                     timestamp=s, open=100, high=101, low=99, close=100, volume=1000)
                for s in stamps
            ])

        store.upsert(session("HDFCBANK", "15:29"))   # Upstox- or live-sourced tail
        store.upsert(session("RELIANCE", "15:14"))   # Dhan-only: complete for its venue
        report = measure(tmp_path)
        assert report["interior_short_bars_total"] == 0
        assert report["days_with_interior_shortfall"] == 0
        assert report["tail_short_bars_total"] == 15
        assert report["days_with_tail_shortfall"] == 1
```

- [x] **Step 2: Run the test to verify it fails**

Run: `.venv/bin/pytest trading/tests/scripts/test_datalake_stats.py::TestMeasure::test_bars_past_the_dhan_ceiling_are_a_ceiling_not_a_hole -v`
Expected: FAIL — `KeyError: 'tail_short_bars_total'`, and `interior_short_bars_total == 15` under today's band.

- [x] **Step 3: Import the existing ceiling constant**

In the constants block after `lake_stats.py:75` (`INTERIOR_CLOSE_STR`), add. Import at the top with the other imports:

```python
from tradex_config.broker_limits import DHAN_LIMITS
```

```python
#: The venue ceiling: Dhan's NSE 1m series stops here, whatever window is asked
#: for (measured; ``broker_limits.DHAN_LIMITS.last_1m``, also the audit's window
#: at ``cli_lake.py:185``). Stamps past it are counted as their own bucket, never
#: as interior shortfall — they are unfetchable, not missing.
CEILING_STR: str = DHAN_LIMITS.last_1m.isoformat(times="seconds")  # "15:14:00"
CEILING_LABEL: str = DHAN_LIMITS.last_1m.strftime("%H:%M")
```

`times="seconds"` keeps the `HH:MM:SS` shape the other `*_STR` constants use (`lake_stats.py:60-65`), which the SQL string interpolation requires.

- [x] **Step 4: Split the tail out of the interior band**

In `_PER_DAY_SQL` (`lake_stats.py:130-159`), change the `per_symbol` interior filter's upper bound and add a tail count:

```sql
           count(*) FILTER (
               WHERE CAST(timestamp AS TIME)
                     BETWEEN TIME '{INTERIOR_OPEN_STR}' AND TIME '{CEILING_STR}'
           ) AS interior_bars,
           count(*) FILTER (
               WHERE CAST(timestamp AS TIME) > TIME '{CEILING_STR}'
                     AND CAST(timestamp AS TIME) <= TIME '{INTERIOR_CLOSE_STR}'
           ) AS tail_bars,
```

In the same query's `per_day` CTE, add the tail yardstick beside the existing ones and extend the final projection:

```sql
           max(tail_bars) * count(*) - sum(tail_bars) AS tail_short_bars
```

```sql
SELECT d, interior_len, syms, interior_bars, open_missing, close_missing, short_bars, tail_short_bars
FROM per_day
ORDER BY short_bars DESC, d
```

`interior_len` needs no change: it is already `max(interior_bars)`, now bounded by the ceiling, so a Dhan-only symbol measures complete against the densest symbol's own fetchable span.

- [x] **Step 5: Surface it in `measure`**

In `lake_stats.py`, extend the `days` list comprehension to unpack the eighth column (`sb, tsb`), add `"tail_short_bars": int(tsb)` to each day dict, and add two rollups beside the existing ones (`:252-266`):

```python
            "tail_short_bars_total": sum(d["tail_short_bars"] for d in days),
            "days_with_tail_shortfall": sum(1 for d in days if d["tail_short_bars"] > 0),
```

Leave `worst_days` filtering on `short_bars` — the interior figure is the one that means repairable loss.

- [x] **Step 6: Report it beside the other edge conventions**

In `render`, after the `for label, count_key, stamp, why in (...)` loop (`lake_stats.py:313-325`), add its own block rather than a fourth tuple:

```python
    tail = report["tail_short_bars_total"]
    if tail:
        noun = "symbol-day" if tail == 1 else "symbol-days"
        out.append(f"  tail bar   {tail:,} {noun} short after {CEILING_LABEL}, "
                   f"inside {CEILING_LABEL}–{INTERIOR_CLOSE_LABEL} "
                   f"(Dhan's NSE 1m series stops at {CEILING_LABEL}, Upstox serves "
                   "to 15:29) — a venue ceiling no backfill reaches, counted here "
                   "and not in density")
```

Not folded into the loop above it because that block's template renders a single stamp (`"missing the {stamp} bar"`, `"{why} — a session-edge stamp"`) and this is a 15-stamp range with a different cause. Reusing it would print "missing the 15:14+ bar … a session-edge stamp", which is the kind of confident-but-wrong line this tool exists to avoid.

- [x] **Step 7: Update the module docstring so the reasoning survives**

`lake_stats.py:23-28` explains the two session-edge carve-outs. Add the ceiling as the third, one sentence, naming why: interior density is measured 09:16–15:14 because stamps past a venue ceiling are not repairable gaps.

- [x] **Step 8: Run the whole file**

Run: `.venv/bin/pytest trading/tests/scripts/test_datalake_stats.py -v`
Expected: PASS. The pre-existing `test_density_is_measured_against_the_day_s_own_session` and `test_close_stamp_is_not_density` use 09:15–09:19 stamps only, so they are far from the ceiling and unaffected.

- [x] **Step 9: Re-measure the real lake and compare**

Run: `.venv/bin/tradex lake stats`
Expected: interior shortfall drops well below the 49,090 previously reported; a `tail bar` line appears; 2026-01-01 leaves the worst-days list. Record the before/after in the commit body — this task's whole purpose is that the headline number becomes one you can act on.

- [ ] **Step 10: Commit**  *(not done: the operator chose apply-and-verify without committing.)*

```bash
git add market_data/src/tradex_market_data/lake_stats.py trading/tests/scripts/test_datalake_stats.py
git commit -m "fix(market-data): count the Dhan 15:14 ceiling apart from interior density"
```

---

### Task 4: Decide whether JSWDULUX needs a ranking tie-breaker

**Files:**
- Investigate only: `brokers/src/tradex_brokers/upstox/adapter.py:192` (`_row_claim_priority`), `brokers/src/tradex_brokers/common/base.py:588-647` (`load_instruments`)
- Reference fixtures to copy if a fix is warranted: `brokers/tests/test_upstox_adapter.py:826-895`

**Interfaces:**
- Consumes: nothing.
- Produces: a decision, recorded in the commit or a one-line note. Code only if the evidence demands it.

This is a verification task with a gate, deliberately not a code task. `tradex lake audit` reports `JSWDULUX` resolving to `NSE_EQ|INE133A01029` where the universe expects `INE133A01011`. The existing ranking rule (`_row_claim_priority` → `1 if series in CASH_SERIES else 0`, `CASH_SERIES = {"EQ", "BE"}` at `domain/src/tradex_domain/universe.py:45`) already fixes the CHOLAFIN shape — equity vs a *different series* sharing the symbol. Here both candidate rows are `NSE_EQ`, so the priorities tie at 1, `entries.sort` (`base.py:601`) is stable, and last-registration-wins hands the key to whichever row the vendor printed last. Same issuer, same segment: unlike a debenture, this may return perfectly good history.

Do not add an ISIN-suffix rule (`011` vs `029`) on one symbol's evidence. A tie-breaker in `_row_claim_priority` re-owns keys across both brokers' full masters, and a wrong rule silently re-points *working* symbols — the exact failure class CLAUDE.md:150-175 documents as taking weeks to notice.

- [x] **Step 1: Ask whether history actually comes back**

Run: `.venv/bin/tradex lake reconcile --symbols JSWDULUX --broker upstox --from 2026-12-01 --to 2026-12-16`
Expected: a coverage report for the resolved key. Non-empty, agreeing bars → the collision is cosmetic; the audit line is informational and the task ends at Step 3.

- [ ] **Step 2: If empty or disagreeing, fix the rank and pin it with a test**  *(not reached: Step 1 came back agreeing, so no rank change and no fixture.)*

Add the two real master rows to `brokers/tests/test_upstox_adapter.py` beside the existing `_CHOLAFIN_EQUITY` / `_CHOLAFIN_DEBENTURE` fixtures (`:828-836`), asserting `registry.provider_key(InstrumentId.equity("NSE", "JSWDULUX"))` returns the universe's ISIN under both row orders — the same both-orders assertion `:849-850` makes for CHOLAFIN. Then change the rank in the shared code (`upstox/adapter.py:192`), not at a call site.

- [x] **Step 3: Record the outcome**

Either way, write what Step 1 showed into the PR/commit description. A known, measured, non-blocking mismatch is a fine end state; an unexamined one is not.

---

## Execution outcomes (2026-12-17)

- **Task 1 — applied, not committed** (operator's choice). `live_sync.py:161` now
  writes `kind="equity"`; `test_live_sync.py:47` pins it, and the assertion was
  verified genuinely red (`assert 'EQ' == 'equity'`) before it was green.
- **Task 2 — deferred by the operator** until the fixed writer is committed and
  deployed. The 113,000 `EQ` rows are untouched; no production reader filters on
  `kind`, so nothing is lost in the meantime.
- **Task 3 — applied, not committed.** Ceiling now comes from
  `DHAN_LIMITS.last_1m` (`15:14:00`) and the 15:15–15:29 tail has its own count.
  Real lake, before → after: `49,090 bars missing inside 09:16–15:29, on 379 of
  1220 days` → `43,417 bars missing inside 09:16–15:14, on 376 of 1220 days`, plus
  `tail bar  5,673 symbol-days short after 15:14`. 2026-01-01 (−5,385) left the
  worst-days list; the worst day is now 2022-05-17 (−791). **The plan's own
  prediction was wrong**: only 5,673 bars were ceiling-related, so 2022's
  scattered interior loss is real missing data, not a reporting artifact.
  Clean branch of `render()` also fixed — it described 09:16–15:14 as "the full
  session", the same overclaim the task exists to remove.
  Checks: `test_datalake_stats.py` 17 passed; `market_data/tests
  trading/tests/datalake trading/tests/scripts tests/test_import_boundaries.py`
  968 passed, 2 failed (both pre-existing `test_yahoo.py` network tests).
- **Task 4 — closed with no code.** The premise did not hold against today's
  master: Upstox lists **one** JSWDULUX row (`NSE_EQ|INE133A01029`, series `EQ`)
  and emits no "more than one key" warning for it, so `entries.sort` never
  engaged. `tradex lake reconcile --symbols JSWDULUX --broker upstox --from
  2026-12-01 --to 2026-12-16` → **11 days compared, 0 disagree**. The expected
  `INE133A01011` comes from `Dependencies/nifty500_list.csv:262`, a snapshot
  older than the ISIN re-log; Dhan resolves the same symbol to one `EQ` row.
  The audit line is therefore stale-universe data, informational only.
  Caveat on that evidence, since it changes what it proves: `reconcile` compares
  daily **closes**, not bar counts — a key pointing at the wrong issuer would
  have returned a different close or nothing, which is the failure being ruled
  out, but agreement says nothing about interior density.
  Sibling collisions in the same load prove the existing rule works rather than
  needs extending: `ELECTCAST` (`INE086A13016` → `INE086A01029`) and `MOTHERSON`
  (`INE775A08105` → `INE775A01035`) are `_row_claim_priority` handing the key to
  the cash row. `IMC1` has only `N2`/`N3` rows — all tie at priority 0 — which an
  ISIN-suffix rule would not fix either.

## Deliberately not done

- **Corporate actions.** The largest real risk found, and out of scope for a lake fix. The whole mechanism exists and is tested (`replay/tests/test_backtest_corporate_actions.py`, `trading/tests/parity/test_corporate_action_parity.py`) but is fed nothing: the only production construction is an empty in-memory `CorporateActionStore()` (`interfaces/src/tradex_interfaces/routes/restrictions.py:26`), `startup.py:1540` passes `corporate_actions=None`, and `pipeline.py:405` returns early on `None`. Combined with `ADJUSTMENT_POLICY = "unadjusted"` (`window_loader.py:83`), backtests book phantom P&L on ex-dates. Evidence the audit already caught these as artifacts, not moves: TITAGARH 2024-01-01 at **4.77× on falling volume** (0.78×), ABFRL 2025-05-22 at 0.334× on 2.14× volume. Wiring this needs a vendor feed, a store, and a parity story — its own spec, not a line here.
- **`SPECIAL_SESSIONS` for the 2025-10-21 Muhurat session.** Gated off: `NSE_HOLIDAY_YEARS = {2026}` and `cli.py:677` refuse the only consumer's window. Diwali 2026 fell on a Sunday and the lake holds no short or weekend 2026 session, so there is no observed 2026 case to record and the repo's own rule forbids guessing dates (`market_calendar.py:84-88`). If NSE announces a weekend/evening 2027 session, `_in_session` (`parquet_storage.py:320`) will reject its bars outright — revisit with evidence, not before.
- **2022's 40,694 interior short bars over 162 days** — 94% of what Task 3 leaves, now *measured* rather than predicted (2023/24/25/26: 808 / 898 / 969 / 48). The Dhan ceiling accounts for only 5,673 symbol-days lake-wide, so 2022 is genuine scattered interior loss, not an artifact. `reconcile --apply` cannot close it: agreement is `lake_close / source_close` (`reconcile.py:63-67`), so a day 200 bars short that closes at the same price reports **agree**, and only `disagree` days become rewrite targets (`reconcile.py:235`). The repair path is the gap detector plus backfill, and Upstox still serves 2022 (measured on RELIANCE 2022-05-17), so the bars are reachable — spending those API calls is an ops decision, not a code change. Note when measuring it: `--from D --to D` is misleading, because the lake read returns nothing for a same-day window while the source fetch returns the session, so a day the lake fully holds prints as `source_only=1`.
- **`data/fundamentals/fundamentals.parquet` holding 9 rows for 511 symbols.** A coverage gap, not corruption. `tradex lake sync-fundamentals` already exists to close it (`cli_lake.py:631`); running it is an ops decision, not a code change.
- **Read-path filtering on `kind`.** No production reader filters today (only tests), which is why the split leaked nothing. Not adding a filter, and not adding a defensive normaliser — that would be designing for a hypothetical.

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-12-17-datalake-live-sync-kind.md`. Two execution options:

**1. Subagent-Driven (recommended)** — a fresh subagent per task, review between tasks.

**2. Inline Execution** — execute in this session with checkpoints.

Tasks 1 and 3 are independent. Task 2 must follow Task 1's deploy. Task 4 gates on its own Step 1.
