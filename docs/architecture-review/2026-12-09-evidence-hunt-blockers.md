# Evidence hunt: the three blocked cards (T05, T13, T11)

Date: 2026-12-09. Author: A6 evidence scout. Scope: read-only.

One file changed: this report. No code, no data file, no manifest edit, no git
operation that writes. Every command below was a read.

## 0. Headline

The manifest `trading/tests/fixtures/recorded/manifest.json` is right about the
three blockers in their strong form. I could not find a dated fee schedule, a
dated corporate-action dataset, or a captured broker order stream. Those three
classes stay **UNAVAILABLE**.

But the manifest missed four real things. Two of them are genuine evidence that
is already on disk or already in git and simply was not inventoried:

1. A **438-row dated NSE delisting ledger** exists in git history. It was deleted
   on 2026-10-22 as "dead weight", not as false evidence. It is recoverable.
2. **Five dated vendor instrument-master captures** exist in `runtime/` (three
   Dhan, two Upstox). These are real `vendor_api_capture` artefacts whose date is
   machine-generated at fetch time, not hand-authored. The manifest does not list
   them at all.

Two more are "build on this, do not start from scratch" findings: an existing
dated-snapshot store, and three dated constituent snapshots in git history that
the manifest counts as two.

Net effect on the ten downstream cards: **nothing is fully unblocked**. T05 moves
from "no dated evidence of any kind" to "three dated artefacts, all partial". T13
and T11 stay fully blocked, and this hunt confirms rather than weakens that.

## 1. What was searched

### 1.1 Directories walked

`data/` (full), `services/duckdb-analytics/` (full source, `.venv` excluded),
`brokers/` (full non-cache tree), `domain/`, `execution/`, `strategy/`,
`config/`, `market_data/`, `runtime/` (including every SQLite database, opened
read-only), `gateway/` (read only, not modified), `trading/tests/parity`,
`trading/tests/fixtures`, `trading/tests/execution`, `trading/tests/replay`,
`trading/tests/datalake`, `trading/tests/contracts`, `docs/` including
`docs/archive`, `vibe-trading/` (source and `.data`, `node_modules` excluded),
`Dependencies/`, `.run-logs/`, `.qoder/sessions/`, `graphify-out/`,
`.worktrees/` (both), and `docs/architecture-review/2026-12-09-blueprint-baseline.tar.gz`
(listed and read through the pipe; nothing extracted to disk).

Outside the repository I also checked `/Users/apple/projects/v4` (a symlink to
this same tree, same inode), `/Users/apple/projects/v4-copy` (empty `runtime/live`),
and the parent legacy tree `/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/`
with its `v3/`, `data/`, `src/` and `archive/` directories.

Git was used read-only only: `log`, `show`, `diff`, `cat-file`, `ls-tree`,
`rev-list`, `merge-base`, `worktree list`, `branch`. No checkout, no stash, no
reset, no worktree creation.

### 1.2 Term lists used

Corporate actions: `corporate_action`, `CorporateAction`, `ex_date`, `exdate`,
`record_date`, `split_ratio`, `bonus_issue`, `right_issue`, `adjustment`,
`split`, `bonus`, `dividend`.

Membership: `constituent`, `membership`, `nifty500`, `nifty_500`, `universe`,
`UniverseSnapshot`, `valid_from`, `valid_to`, `known_at`, `as_of`, `delist`,
`delisted`, `delist_date`.

Fees: `stt`, `ctt`, `sebi`, `stamp`, `transaction_charge`, `brokerage`, `gst`,
`ipf`, `research fund`, `dp charges`, `rate card`, `rate_card`, `fee_schedule`,
`FeeSchedule`, `effective_from`, `effective_date`, `w.e.f`, `with effect`,
`circular`, plus the literals `0.00345`, `0.0002`, `0.03%`, `Rs 20`.

Orders: `order_book`, `trade_book`, `tradebook`, `holdings`, `contract_note`,
`contract note`, `fill`, `partial`, `PART_TRADED`, `filled_quantity`,
`tape`, `scrip master`, `api-scrip-master`.

File-type sweeps: every `*.csv`, `*.parquet`, `*.jsonl`, `*.sqlite`, `*.db`,
`*.xlsx`, `*.pdf`, `*.zip`, `*.tar.gz` outside `.venv`, `node_modules`, `__pycache__`
and the tooling caches. Outside `data/ohlcv` the whole repo holds only 12 CSVs,
4 parquet files, 6 JSONL files and 5 SQLite files. The CSV set is exactly the
four `Dependencies/nifty*_list.csv` files plus eight copies inside `.worktrees/`.
There are no PDFs and no XLSX files in the repository at all.

## 2. Measured data-lake inventory

All numbers below were measured by listing directories and reading parquet
footers/metadata, not taken from the manifest or from docs.

### 2.1 `data/` layout (complete)

| Path | What it is | Measured |
|---|---|---|
| `data/ohlcv/` | 1-minute NSE equity bars, hive layout `symbol=/year=/month=/data.parquet` | 501 symbol dirs, 27,129 partition files, 4,868,803,913 bytes |
| `data/fundamentals/fundamentals.parquet` | Yahoo fundamentals snapshots | 9 rows, 5,476 bytes, sha256 `5bd2d31a95cbc244276fc967bff3fd722c06ca268543e0eba357ca17692eac87` |
| `data/logs/` | 26 sync/gap-repair run logs, e.g. `sync2022.log`, `fill_gaps_2026-09-17_r4.log` | text logs only |
| `data/.universe_metadata.json` | universe sync change log | 145 bytes, see §2.5 |
| `data/.sync_blacklist.json` | sync blacklist | 3 bytes, contents `{}` |
| `data/backfill_2025.json` | backfill progress marker | `{"done": ["Q1"]}` |
| `data/.sync.lock` | lock file | 0 bytes |

There is **no** corporate-actions dataset, **no** membership-history dataset,
**no** orders/trades/fills dataset and **no** fee-schedule dataset anywhere
under `data/`. `data/ohlcv` and `data/fundamentals` are the only two datasets.

### 2.2 OHLCV coverage

Partition files per year: 2022 → 4,997; 2023 → 5,138; 2024 → 5,440;
2025 → 5,793; 2026 → 5,761. Files per symbol: median 59, max 60 (a full five
years of months), min 1.

Schema (from `data/ohlcv/symbol=ITC/year=2026/month=12/data.parquet`):
`symbol, exchange, kind, timeframe, timestamp, open, high, low, close, volume`.
There is no adjustment-factor column, no corporate-action column, no
membership column.

A random sample of 60 partitions across the lake returned `kind` values of
`equity` only (455,187 rows sampled), `timeframe` of `1m` only, and an overall
timestamp span of `2022-01-03 09:15:00` to `2026-11-30 15:14:00` (IST-naive).
Timestamps are tz-naive IST wall time; `services/duckdb-analytics/src/duck_analytics/catalog.py:6-8`
states this and forbids TIMESTAMPTZ.

### 2.3 The lake mirrors today's list — this is the survivorship finding, measured

`data/ohlcv` contains 501 symbol directories. Set-compared against
`Dependencies/nifty500_list.csv`:

- universe symbols with no lake partitions: **0**
- lake symbols not in the universe list: **1** → `NIFTY`

So the lake is exactly today's 500 constituents plus the `NIFTY` benchmark
(`data/ohlcv/symbol=NIFTY/year=2026/month=12/data.parquet`, 15,213 bytes, the
only partition for that symbol). Every symbol that has 2022 data has it because
it is in the list **today**. This is the cleanest available measurement of the
bias F3 describes, and it is worth quoting in T05's own write-up.

### 2.4 Fundamentals: a dated store, but 9 rows

`data/fundamentals/fundamentals.parquet` columns are
`instrument_id, effective_as_of, source, float_shares, shares_outstanding, face_value, sector, industry, isin`.
All 9 rows carry `effective_as_of = 2026-11-27` and `source = yahoo`. Instruments:
TCS, SBILIFE, POLYCAB, MUTHOOTFIN, CHOLAFIN, SHREECEM, ICICIGI, MRF, TITAN.
`shares_outstanding`, `face_value` and `isin` are null in every row. 9 of 500
symbols. Too thin to qualify coverage, and it does not touch the three blockers.

### 2.5 `data/.universe_metadata.json` is a real machine-written change log

Full contents:

```json
{
  "universe_name": "nifty500",
  "last_refreshed": "2026-11-08T19:09:44.444570+00:00",
  "total_symbols": 500,
  "added": [],
  "removed": []
}
```

Written by `market_data/src/tradex_market_data/universe_sync.py` on
2026-11-08. It records that the sync ran and observed **zero** additions and
**zero** removals. That is a genuine dated record of "no change", not a
membership history. It is the only machine-generated membership-change record in
the checkout, and the manifest does not mention it.

## 3. Blocker 1 — T05 "Add historical membership and action provenance"

T05 needs (a) dated historical index membership and (b) dated corporate actions.
Neither exists in the strong form. Here is what does exist and was missed.

### 3.1 FOUND — the NSE delisting ledger, deleted from git and recoverable

**Path (as it was):** `Dependencies/nse_delistings.csv`
**Git blob:** `d5320d4b1af185aea996585d0658de9f0a5f1299`, 9,264 bytes
**sha256 of the blob content:** `bc428548ab0034d944357eb95db000a7b75370e3b78d223de4199a49debf50c3`
**Rows:** 439 lines = 1 header + 438 data rows. 437 distinct symbols.
**Header:** `symbol,delist_date,series`
**Date range:** `2002-04-15` (`CABOTINDIA`) to `2024-10-17` (`CELESTIAL`, `JIKIND`)
**`series` column:** blank in all 438 rows.

First and last data rows, verbatim:

```
symbol,delist_date,series
CABOTINDIA,2002-04-15,
...
CELESTIAL,2024-10-17,
JIKIND,2024-10-17,
```

**Provenance.** This is a hand **transcription** of a vendor file, not a capture
of it. The commit that populated it, `b447664b` (2026-09-28, "fix(ac-4): source
the delisting ledger and make the entry half load-bearing"), says so plainly:

> "Data. `Dependencies/nse_delistings.csv` was header-only on the claim that 'a
> vendor does not serve it for past dates'. NSE publishes it itself. Transcribed
> 438 rows from the 'List of delisted Companies' workbook (sheet `delisted`),
> spanning 2002-04-15 to 2024-10-17, every row carrying a real date."

The source URL is recorded in the deleted test
`market_data/tests/test_pit_universe_artifacts.py` (blob `ead9f6f2`, deleted by
`00fd74f8`):

```
#: https://nsearchives.nseindia.com/web/sites/default/files/inline-files/List%20of%20delisted%20Companies.xlsx
#: sheet ``delisted`` — 438 data rows, 2002-04-15 … 2024-10-17.
```

**Why it was removed.** Not because it was discredited. It lost its reader. The
same cleanup plan states it directly, at
`docs/superpowers/plans/2026-10-22-v4-predeploy-remediation.md:3477`:

> "`nse_delistings.csv` lost its last reader and only test when Task 5 deleted
> `tradex_research.pit`; grep finds no consumer, so the 438 data rows are dead
> weight"

`git rm` happened in commit `afa76e38` (2026-10-22, "refactor(wp5): delete dead
modules, helpers, and duplicate constants"), which **is** an ancestor of the
current `HEAD` — verified with `git merge-base --is-ancestor afa76e38 HEAD`.
The file is not on disk in this tree, in either `.worktrees/`, or in the baseline
tarball (see §7.4).

**Corroboration.** `docs/audits/2026-09/pending-work-inventory.md:96-97` recorded
the same counts contemporaneously: "`wc -l Dependencies/nse_delistings.csv` →
**439** (1 header + 438 data rows), and `load_delistings()` returns **437**
unique symbols — `VIKASHMET` appears twice." My own recount reproduces 438 / 437
exactly.

**Does it carry the date dimension T05 needs?** Yes, per row: `delist_date` is a
real effective date on 438 rows spanning 22 years. That is more date coverage than
anything else found in this hunt.

**What it does NOT do.** I checked it against both the universe and the lake:

- symbols appearing in both the ledger and `Dependencies/nifty500_list.csv`: **0**
- symbols appearing in both the ledger and `data/ohlcv`: **0**

So it cannot correct a single existing backtest. It contains no Nifty 500 exit.
It is the *exit-side* record for the whole NSE cash market, useful as a
survivorship guard input and as proof the pipeline works, but it does not answer
"which symbols were in the Nifty 500 on 2023-06-30".

**Verdict on T05(a): partially unblocks.** It supplies a real dated exit ledger
and a working precedent for `ActionEvidence`-shaped provenance. It does not supply
per-member `valid_from`/`valid_to` for the index, and it is a transcription
without the source file, so `ActionEvidence.source_hash`
(`domain/src/tradex_domain/research.py:694` requires a sha256) has nothing to
point at. To be admissible it needs re-transcription **with** the NSE workbook
stored beside it.

### 3.2 FOUND — three dated constituent snapshots, not two

The manifest's `conclusions.historical_dated_membership` says the nifty500 file
was "committed on 2026-08-12", had `membership_asof` added on 2026-09-27, and was
edited on 2026-11-17. It omits a commit. There are **four** commits and **four**
distinct blobs for `Dependencies/nifty500_list.csv`:

| Commit | Date | Blob |
|---|---|---|
| `84f70c2c` | 2026-08-12 | `0aeaaa20a167451b3926012b874e949903af0f3f` |
| `7b630244` | 2026-09-22 | `5262b1d2aff15061f832f4dd13ebf6929670b5a4` |
| `da7ae71e` | 2026-09-27 | `27fc17150901561b34ed70ddf51f561302d5b739` |
| `8cbb99c1` | 2026-11-17 | `c569b2953e7f8a6f710a30f0d9950c06edbee8d0` |

`84f70c2c` and `7b630244` are both **vendor exports** (five columns, before
`membership_asof` was authored in). Diffing them at ISIN level:

- 500 ISINs in each; ISINs present in both: **500**
- ISINs added: **0**. ISINs dropped: **0**
- symbols that changed for the same ISIN: exactly one —
  `INE545A01024` went from `HEG` to `HEGAM` (H.E.G. Ltd.)

So between the 2026-08-12 capture and the 2026-09-22 capture, the Nifty 500 had
no composition change, and one constituent changed trading symbol while keeping
its ISIN. That is a genuine, dated, two-capture-bracketed membership event. It is
the first real member-level date evidence in this checkout, and it is free — it
is already in git.

The second such event is the one the manifest does record, `ICICIPRULI` →
`ICICILIFE` in commit `8cbb99c1` (2026-11-17), with the same ISIN
`INE726G01019`. `Dependencies/nifty500_list.csv.backup` (sha256
`9db586eed9f2d8aeef232abba5cbe2c2a6450391a85b75499f1ce5024b9a7d5c`, 38,284 bytes,
mtime 2026-12-08T10:12:13Z) is the pre-rename copy.

`nifty50`, `nifty100`, `nifty200` have only two commits each (`84f70c2c`,
`da7ae71e`) and no content change between them.

**Verdict on T05(a): partially unblocks.** Two dated rename events with ISIN
anchors across 2026-08-12 → 2026-11-17, and a proven-stable ISIN set across the
first bracket. That is enough to make `UniverseMember.valid_from/valid_to`
(`domain/src/tradex_domain/research.py:561-565`) real for those two members. It
is nowhere near enough for a 2022-2026 backtest, and the lake has no member that
left the index in that window, so no composition change can be recovered here at
all.

### 3.3 FOUND — dated vendor instrument masters (the manifest missed these entirely)

Five files in `runtime/`, all gitignored, none listed in
`machine_local_inventory`:

| Path | Bytes | sha256 | Rows | mtime (UTC) |
|---|---|---|---|---|
| `runtime/dhan-instruments-2026-12-03.json` | 27,886,369 | `aa8635003f230329c0bb64b9df85c47f26ffbca9c31955a3fd6ea7aa7eaaaa1b` | 220,372 | 2026-12-03T05:09:17Z |
| `runtime/dhan-instruments-2026-12-06.json` | 28,106,394 | `ea53cefbe8ec64844f135de321eab0c7af7d90411ef7aa32923dee8318f2df03` | 222,101 | 2026-12-06T17:36:21Z |
| `runtime/dhan-instruments-2026-12-09.json` | 28,300,823 | `cd7e305ea23ab123ef047f9ae8969b8a8bcf4b66042b3b0c0d390f683551c782` | 223,548 | 2026-12-09T04:24:58Z |
| `runtime/upstox-instruments-2026-12-03.json` | 3,814,637 | `ea3a389e8b821762916ff843db2a67d7c567846a535a4ad0fbedabebac66a01b` | gzip JSON | 2026-12-03T05:09:49Z |
| `runtime/upstox-instruments-2026-12-09.json` | 3,853,636 | `9422ffb9b1aa2f8a5d07f8adddc3f7daee36c038e0e63a4c6fd8a2bc11fc1558` | gzip JSON | 2026-12-09T04:25:10Z |

**Provenance: these are genuine recorder captures.** `runtime/src/tradex_runtime/live.py:266`
builds `MasterFileCache(root, prefix=f"{provider}-instruments-", suffix=suffix)`,
and `runtime/src/tradex_runtime/master_lifecycle.py:63-68` derives the filename
date from the fetch clock:

```python
def cache_path(self) -> Path:
    today = datetime.fromtimestamp(
        self._clock(), tz=UTC,
    ).date().isoformat()
    return self._dir / f"{self._prefix}{today}{self._suffix}"
```

The bytes come from `brokers/src/tradex_brokers/common/instrument_loader.py:56-58`:

```python
DHAN_INSTRUMENT_MASTER_URL = "https://images.dhan.co/api-data/api-scrip-master.csv"
UPSTOX_INSTRUMENT_MASTER_URL = (
    "https://assets.upstox.com/market-quote/instruments/exchange/complete.json.gz"
)
```

**This matters more than its content.** The `membership_asof` column in the
constituent CSVs was rejected by the manifest because it was repository-authored
(commit `da7ae71e`). The date on these five files is **not** authored; it is
written by the cache at download time. That makes them the only artefacts in this
checkout carrying an honest, machine-generated `known_at`. They are also a working
daily-capture mechanism that already runs.

**What is in them.** Dhan header, verbatim:
`SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_EXPIRY_CODE,SEM_TRADING_SYMBOL,SEM_LOT_UNITS,SEM_CUSTOM_SYMBOL,SEM_EXPIRY_DATE,SEM_STRIKE_PRICE,SEM_OPTION_TYPE,SEM_TICK_SIZE,SEM_EXPIRY_FLAG,SEM_EXCH_INSTRUMENT_TYPE,SEM_SERIES,SM_SYMBOL_NAME`

NSE equity rows on 2026-12-09: 10,160 in segment `NSE/E`, of which 2,826 are
series `EQ`. Upstox keys: `segment, name, exchange, expiry, instrument_type,
asset_symbol, underlying_symbol, instrument_key, lot_size, freeze_quantity,
exchange_token, minimum_lot, asset_key, underlying_key, tick_size, asset_type,
underlying_type, trading_symbol, strike_price, isin, security_type, qty_multiplier,
last_trading_date, price_quote_unit`.

**What they are not.** No fee column in either (see §4). No index-membership
column: these are the full exchange listings, not a constituent list. The Dhan
master has no ISIN column, so it cannot be joined to the NSE constituent exports
by ISIN; only by symbol.

**Measured usefulness.** Diffing 2026-12-03 against 2026-12-09 on NSE equity:
41 security-ids removed, 53 added. Restricting to the 500 universe symbols:
present in both masters, **all 500**; additions **0**, removals **0**. The churn
is in non-universe segments (bond series `SG`, `N2`, `N0`, `BE`, `MF`). So over a
six-day window these masters record nothing about the Nifty 500.

**Verdict on T05(a): does not unblock, but is the capture mechanism.** They prove
a daily, dated, vendor-side snapshot pipeline already exists and runs unattended.
T05's `universe_history.py` should ride that same `MasterFileCache` path rather
than invent one.

### 3.4 FOUND — corporate actions: still nothing, and the code says so

`market_data/src/tradex_market_data/corporate_actions.py` (124 lines, sha256
`40a2263bcaaff12773a57d97a8c0b40cf6c0e2bed34a5ec407dded743eb472de`) defines
`CorporateAction` with `instrument, action_type, ex_date, amount, ratio` and a
`CorporateActionStore`. There is no loader, no file reader, no endpoint call, no
table. The store is populated only in tests.

The application says this out loud at
`interfaces/src/tradex_interfaces/routes/restrictions.py:8-9`:

> "Production note: ``corporate_action_store`` starts empty. Nothing seeds it
> today (only tests populate it), so ``exDates`` is empty until a seeding"

Every `ex_date` literal in the repository is inside a test. I checked all of
them. Examples: `trading/tests/replay/test_backtest_corporate_actions.py:156`
`ex_date=f"2026-09-{day:02d}"` and `:165`, and
`trading/tests/parity/test_corporate_action_parity.py` builds
`CorporateAction("NSE_REL", "SPLIT", "2024-06-01", ratio=2.0)`-style literals.
Per the manifest's own `generator_sources` list, `trading/tests/replay` and
`trading/tests/parity` are **generators**. Correctly: these are hand-authored
fixtures, legitimate as tests, and they are not captures. They cannot count.

Two datalake-side deletions confirm the absence rather than hiding it:
`trading/src/tradex_trading/datalake/corporate_actions.py` (removed in `388b39fc`)
was only a re-export shim, and `market_data/tests/test_corporate_actions.py`
(removed in `a0f30db1`) tested arithmetic on invented ratios.

**Verdict on T05(b) corporate actions: UNAVAILABLE, confirmed.** See §6.2.

### 3.5 Reusable infrastructure T05 and T13 should build on

- `market_data/src/tradex_market_data/fundamentals/store.py` (21,194 bytes) is an
  existing, dated-snapshot parquet store keyed by `effective_as_of`, with a
  declared schema (`pa.field("effective_as_of", pa.date32())` at line 72),
  latest-wins resolution (line 316), atomic tmp+replace writes, and corrupt-file
  quarantine. The module docstring explains why it is **not** built on
  `ParquetStorage`, which is OHLCV-hive-specific. This is the exact shape T05
  needs for dated membership snapshots and T13 needs for dated rate cards. It is
  already written, already tested (`market_data/tests/test_fundamentals_store.py`),
  and already handles the "row with no usable date" case by dropping it.
- `domain/src/tradex_domain/research.py` already declares every target contract:
  `UniverseMember` with `valid_from/known_at/valid_to` at line 550, `UniverseSnapshot`
  with `decision_at/effective_session/source_version/membership_hash` at line 585,
  `ActionEvidence` with `ex_date/known_at/source_ref/source_hash/original_values/adjustment_policy`
  at line 670, `FeeComponent` with `evidence_ref` at line 1317, and `ChargedFill`
  with `fee_schedule_id` at line 1335. `UniverseSnapshot.__post_init__` already
  rejects a member whose `known_at` postdates the decision (line 613) and one whose
  `valid_to` predates it (line 619). T05 and T13 are loader-and-data work, not
  model work.
- `market_data/src/tradex_market_data/catalog.py:206-253` has a `_delisted.json`
  ledger API (`mark_delisted`, `is_delisted`, `delisted_instruments`) that reads
  and writes `data/_delisted.json`. That file **does not exist on disk**. So the
  exit-side mechanism is present and unpopulated — another way to land §3.1.

## 4. Blocker 2 — T13 "Qualify fee schedules and charged-fill itemization"

**Nothing found. T13 stays UNAVAILABLE.** This section records the negative
result with its coverage, because a searched-and-absent answer is the deliverable.

### 4.1 The rates are constants with no date dimension — confirmed at the source

`execution/src/tradex_execution/fees.py`, 16,802 bytes, sha256
`d35075b9e99ce6d61a479f747b55249186caffca5690f8f51c3f9ba7a88bc804`, mtime
2026-10-23T05:16:07Z. Lines 75-82, verbatim:

```python
_STT_INTRADAY_SELL = Decimal("0.00025")
_STT_DELIVERY = Decimal("0.001")
_BROKERAGE_RATE = Decimal("0.0003")  # 0.03%
_BROKERAGE_CAP = Decimal(20)  # Rs 20 per order cap
_EXCHANGE_RATE = Decimal("0.0000345")  # 0.00345% NSE txn charges
_GST_RATE = Decimal("0.18")  # 18% on (brokerage + exchange + sebi)
_SEBI_RATE = Decimal("0.000002")  # Rs 20 per crore
_STAMP_DUTY_RATE = Decimal("0.00003")  # 0.003%
```

The schedule is keyed by product only: `INTRADAY_SCHEDULE` at line 177 and
`DELIVERY_SCHEDULE` at line 192. There is no `effective_from`, no `valid_to`, no
schedule version, and no selector by date. A `FeeCalculator` at line 245 takes
flat percent defaults at lines 267-272.

The only date anywhere in the file is prose, at lines 32-33:

> "**Delivery**: 0.1% on **both** sides. That is the regime in force since
> 1 October 2024; before it, delivery STT was sell-side only"

That is a claim about a regime, written by a repository author, with no cited
notice, no attachment, and no hash. It cannot be an `evidence_ref`.

The module also states its own gaps at lines 42-45: "**not** modelled, and listed
here so the gap is a stated decision rather than an omission (each needs a dated
rate card, not a guess): DP charges … IPF, the NSE research fund, NSE clearing
charges, and the BSE rate table."

### 4.2 Every other place a fee number lives, checked

- `vibe-trading/backend/services/intradayFees.ts` (124 lines, sha256
  `042e7600cdc4bb30e0f72b23401c0404629fec11d02bd7f229939d702268ee61`). Its header
  comment disqualifies it itself, at line 13: "generated from the Python schedule
  on 2026-12-08." Same numbers (0.03% capped Rs 20, exchange 0.00345%, SEBI
  0.0002%, stamp 0.003%, STT sell-only 0.025%, GST 18%), expressed as integer
  fractions. A port of the constant set, not an independent source.
- `brokers/src/tradex_brokers/common/rate_table.py`. **Name collision — this is
  not fee data.** Its docstring line 1: "Unified rate-limit tables for all broker
  adapters", and the rows are `rate_per_second`, `capacity`, `min_interval`,
  `cooldown_seconds`. `DHAN_RATE_TABLE` / `UPSTOX_RATE_TABLE` / `PAPER_RATE_TABLE`
  are API throttles. Anyone grepping "rate table" for T13 will hit this and must
  not mistake it for a schedule.
- `execution/src/tradex_execution/fee_processor.py` (4,439 bytes) books the
  computed components onto charged fills. It consumes `fees.py`; it is not a
  source of rates.
- Dhan and Upstox instrument masters (§3.3): no fee column in either header.
  Dhan's published scrip master does not carry brokerage or STT. So the one
  genuine dated vendor capture we have does not answer T13.
- `docs/`: I swept every `.md`, `.txt`, `.csv`, `.json`, `.html` under `docs/`
  (612 markdown files) for a line containing both a fee-component word
  (STT/CTT/SEBI/stamp/brokerage/GST/transaction charge/IPF/research fund) and a
  date or effective-date word. 25 lines matched; none is a rate schedule with an
  effective date. The nearest are `docs/specs/0006-intraday-edge-rebuild/flows.md:240`
  and `rationale.md:54`, which restate the Python schedule for the frontend
  port, and `docs/specs/0008-tradex-convergence-execution-blueprint.md:939`,
  which restates the requirement.
- No PDF, XLSX, DOC or CSV of any exchange circular or broker schedule exists
  anywhere in the repository (§1.2 file sweep).
- Not in git history either: `git log --all --diff-filter=D --name-only` for fee
  terms returned only `docs/superpowers/plans/2026-10-22-v4-predeploy-remediation.md`
  prose and deleted Python modules, no rate-card file.
- `trading/tests/execution/test_fees_product_aware.py`,
  `trading/tests/execution/test_fees_pricing.py`,
  `trading/tests/execution/test_engine_fee_schedule_gate.py`,
  `trading/tests/parity/test_backtest_capped_fee_parity.py`,
  `trading/tests/replay/test_backtest_fees.py` and
  `trading/tests/parity/test_golden_all_costs_parity.py` all assert against the
  same constants. Under `generator_sources`, `trading/tests/execution` is a
  generator. A test that asserts a hardcoded constant equals itself is not
  evidence of the constant's date.

### 4.3 Verdict

T13 needs a rate with an effective date on it. There is not one such rate in this
checkout, in its git history, in `data/`, in `runtime/`, or in `vibe-trading/`.
The manifest's `fee_schedule.evidence` entry is correct as written. **UNAVAILABLE
stands.** See §6.3 for the exact capture.

## 5. Blocker 3 — T11 "Preserve logical orders across partial and zero fills"

**Nothing found. T11 stays UNAVAILABLE.** I re-verified the manifest's claims
rather than trusting them, and added three machine-local files it never listed.

### 5.1 Live event journals: re-measured, including the WAL

The manifest recorded 305 Dhan and 180 Upstox events. The WAL files are much
larger than one would expect (`runtime/live/dhan.sqlite-wal` 366,712 bytes,
`runtime/live/upstox.sqlite-wal` 2,686,272 bytes against 221,184 and 53,248 byte
main DBs), so I checked whether un-checkpointed events were missed. They were
not. Opened read-only via URI `mode=ro`:

| DB | rows in `events` | min/max `sequence` | `sqlite_sequence.seq` | span |
|---|---|---|---|---|
| `runtime/live/dhan.sqlite` | 305 | 1 … 305 | 305 | 2026-11-06T07:11:20Z → 2026-12-03T09:49:08Z |
| `runtime/live/upstox.sqlite` | 180 | 1 … 180 | 180 | 2026-11-09T06:55:53Z → 2026-12-03T10:07:25Z |

Contiguous sequences equal to the row counts and to `sqlite_sequence` prove the
WAL holds nothing additional. `journal_mode` is `wal` on both.

Event types: Dhan `ReconciliationResult` 304, `CashAccountInitialized` 1. Upstox
`ReconciliationResult` 179, `CashAccountInitialized` 1. The single row on the
`orders` stream in each is `CashAccountInitialized`, not an order event — I
decoded the pickled payload and it is a decimal cash amount (`Decimal('0.34')`
for Dhan at 2026-12-02T12:23:45Z, `Decimal('-708.00')` for Upstox at
2026-12-02T12:23:53Z). `correlation_id` is null in all 485 rows across both
journals.

**Order, fill, modification, cancellation and rejection events: zero.** The
manifest is correct.

The `.worktrees/gateway-yahoo-portfolio/runtime/live/` copies are earlier
snapshots of the same two journals (Dhan 142 events: 141 `ReconciliationResult`
+ 1 `CashAccountInitialized`; Upstox 95 events: 94 + 1). Same file sizes for the
main DBs. No additional event type anywhere.

### 5.2 Machine-local stores the manifest did not list

`machine_local_inventory` has 5 entries. These exist too and were unlisted:

| Path | Size | Content | Evidence value |
|---|---|---|---|
| `runtime/dhan.idempotency.db` | 12,288 B | one table `idempotency(correlation_id,status,result,request_hash,created_at)`, **0 rows** | none — but it is the live Dhan order-submission ledger, and it is empty. It proves real Dhan orders were never durably journaled here. |
| `runtime/workspace.sqlite` | 36,864 B | `workspace(layout_id,data,revision,updated_at)`, 6 rows | UI layout blobs, not orders |
| `runtime/agent_sessions.db` | 4,096 B | `agent_entities` 7, `agent_events` 8, `agent_messages` 8, `agent_reports` 0, `agent_runs` 0, `agent_sessions` 3, `agent_tool_calls` 0 | session bookkeeping, no fills |
| `runtime/live/session.db` | 20,480 B | `orders` **0 rows**, `idempotency` 0 rows | matches the manifest |
| `runtime/paper.idempotency.db` | 966,656 B | `idempotency` **1,697 rows** | generator; see §5.6 |

### 5.3 No tape was ever written, anywhere

`runtime/tapes` does not exist in this tree, in either `.worktrees/`, or in the
sibling trees `/Users/apple/projects/v4-copy` or the parent legacy directory.
The recorder is real code gated on an env var:
`runtime/src/tradex_runtime/tape_recorder.py:9` — "`TRADEX_RECORD_TAPE=1` enables
recording" — and the constant lives at
`domain/src/tradex_domain/constants.py:120`, `TAPE_RECORD_ENV_VAR = "TRADEX_RECORD_TAPE"`.
Nothing anywhere on this machine sets it. There is no `.jsonl` tape file in the
repo outside `.qoder/sessions/` (6 workflow journals, scanned for
`PART_TRADED`, `partially_filled`, `filled_quantity`, `order_update`: zero hits).

`.run-logs/gateway.log` (755,253 B, mtime 2026-12-09T16:27) and
`.run-logs/core.log` (235,887 B) are the real 2026-12-09 service logs. Grepping
them for order/fill/trade/ack/reject lines returns 707 and 1,149 hits, but they
are all tracebacks from `brokers/src/tradex_brokers/dhan/ws_streams.py` receive
loops and startup lines such as `tradex_execution.reconciliation [...] venue
position adoption: no changes (venue=0 positions)`. No order lifecycle line. The
manifest's `recorded_edge_case.quiet_but_healthy_order_stream` reasoning holds.

`vibe-trading/.data/order-proposals.json` (1,353 B, mtime 2026-12-09T20:24) holds
3 records, all `"state": "proposed"`, one with `instrument_id` `NSE:ORDTEST`.
`vibe-trading/.data/intraday-edge-state.json` (4,644 B) has `activeDemo: "custom"`
and zero occurrences of `fill`, `receipt` or `order`. These are pre-venue quotes
in the quote/commit flow, from a demo workspace. Not fills, not captures.

The legacy parent tree holds one other candidate:
`/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/data/message_log.sqlite`
(20,480 B, 1 row). Its single row is `message_type='LoggedEvent'` with payload
`{"type": "test_message_log_replay:LoggedEvent", ... "name": "logged",
"timestamp": "2024-06-01T12:00:00+00:00"}`. That is a unit-test residue with a
fixture date. Not a broker capture. The same tree's `data/lake/bars/*.jsonl` are
legacy bar files (TATASTEEL, RELIANCE, HDFCBANK, plus five futures), and
`v3/runtime/dhan-instruments-2026-08-03.csv` / `-08-04.csv` plus
`src/runtime/dhan-instruments-2026-08-04.csv` are older instrument masters — the
same artifact class as §3.3, two months earlier, outside this repository.

### 5.4 The one file that could be mistaken for a partial-fill capture

`trading/tests/parity/goldens/recon_startup_drift.json` (3,670 bytes, sha256
`77687e4feae2aab0f85663a32aa615254cc74ab3d1665089944de014ece6ff13`, mtime
2026-12-09T14:54:10Z) opens with:

```json
"description": "Recorded local vs broker snapshots for startup reconciliation (no live venue).",
```

It contains a partial fill — order `shared-partial`, `quantity: 10`,
`filled: 5`, `status: "PARTIALLY_FILLED"`, on both the local and the broker side
with a deliberate mismatch. A reader scanning for `PARTIALLY_FILLED` will find
this file first.

**It is hand-authored, and the file itself says so in the same breath** — "no
live venue". It is read only by `trading/tests/parity/test_recon_golden.py:30`.
It sits under `trading/tests/parity`, which is listed in the manifest's
`generator_sources`. It is a legitimate test golden. It is **not** a capture and
must not be offered as T11 evidence. I flag it because the word "Recorded" in a
`description` field of a golden file is exactly the trap the integrity rules exist
to stop, and because the same file's `critical_kill_trip_fixture` comment says
"ReconciliationEngine does not emit CRITICAL today", confirming the values are
constructed. Consider renaming that key to `"Constructed"` in a later, separate
change; I did not touch it.

`trading/tests/parity/test_live_tape_parity.py` is the same class of artefact and
labels itself honestly at line 4: "recorded-shape provider order-update tapes
(real Dhan/Upstox field names as mapped by each client's `_stream_order_from_row`)".
"Recorded-shape" means shaped like a capture. The module docstring also states
these "are replayed through the production chain" and the values are literals
with `_CORR = "strat-tape-1"`. `test_recording_bridge_guard.py` and
`test_tape_roundtrip.py` exercise the recorder against authored rows.
`brokers/tests/test_dhan_client.py:1028` `test_trade_book` and
`brokers/tests/test_upstox_client.py:919` `test_get_trade_book` go through mock
transports (`brokers/tests/test_upstox_adapter.py:623`:
`transport.get_trade_book.return_value = [{"trade_id": "T1"}]`). All generators.
None can be promoted.

### 5.5 Verdict

There is no venue-reported partial fill, no zero-fill acknowledgement, no
rejection report, no restart-with-intervening-fill, and no session-close exit
fill anywhere on this machine. **T11 stays UNAVAILABLE**, along with the other
six `recorded_edge_case.*` entries. See §6.4.

### 5.6 Manifest drift noted (not a blocker, but the next reader should know)

`machine_local_inventory.machine.paper_idempotency_residue` records 823,296 bytes
and 1,465 rows. Measured now: 966,656 bytes and 1,697 rows. The manifest itself
anticipates this — its `verification_policy.environment_scope` says a file that
changed after capture "is reported as changed rather than failed", and this entry
carries "appended to by paper runs". The paper broker is a generator, so the
drift has no evidentiary effect. It does mean the manifest's snapshot date
(`generated_utc: 2026-12-09T15:30:06Z`) is already behind the working tree, and
the file has grown from the 736 lines named in my brief to 776 lines. Another
writer touched it during this hunt. Do not treat its row counts as frozen.

## 6. What remains UNAVAILABLE, and the exact capture that fixes each

### 6.1 Still-unavailable classes

| Class | Status after this hunt |
|---|---|
| `corporate_action.evidence` | **UNAVAILABLE.** Nothing found. No dated action data in any file, table, git blob or fixture. |
| `fee_schedule.evidence` | **UNAVAILABLE.** Nothing found. Confirmed across code, docs, git history, vendor masters and test fixtures. |
| `broker_capture.order_stream` | **UNAVAILABLE.** 485 live events re-measured; zero order events. No tape anywhere on disk. |
| `recorded_edge_case.partial_fill` / `.zero_fill` / `.rejected_order` / `.restart_with_intervening_fill` / `.terminal_exit_at_session_close` / `.quiet_but_healthy_order_stream` / `.never_ready_order_stream` | **UNAVAILABLE.** All seven remain absent. |
| `universe_membership.historical_series` | **PARTIALLY improved, still UNAVAILABLE in the required form.** Two dated vendor exports and two dated renames now exist; no per-member `valid_from/valid_to` for the index, and no add/remove event for the Nifty 500 at all. |
| `calendar.versioned_artifact` | **UNAVAILABLE.** Not targeted by this hunt; nothing found while searching the other two. |

### 6.2 Unblock action — T05 corporate actions

**Who holds it:** the operator. Only the operator can authorise a vendor pull.
**What to capture:** corporate actions for the 500 instruments in the lake, for
2022-01-03 to the capture date.
**How:**

1. The lake was captured from Dhan (`data/logs/sync2022.log` etc. record the
   path). Dhan's corporate-actions REST endpoint is the natural same-vendor
   source. Fetch per `SEM_SMST_SECURITY_ID`, which `runtime/dhan-instruments-2026-12-09.json`
   already supplies for all 500 universe symbols (§3.3), so the id mapping does
   not need to be invented.
2. Store the **raw response bytes** first, uncompressed, under
   `data/corporate_actions/raw/<capture-date>/<security-id>.json`, and record the
   sha256 of each raw file. The raw body is the evidence; a parsed table is not.
3. Write a parsed sibling with the columns `ActionEvidence` requires
   (`domain/src/tradex_domain/research.py:670-697`): `action_id, instrument_id,
   action_type, ex_date, known_at, source_ref, source_hash, original_values,
   adjustment_policy`. `known_at` must be the fetch timestamp from the recorder,
   not an authored date — that is the mistake `membership_asof` made.
4. Reuse `FundamentalsStore`'s shape (§3.5): declared arrow schema, atomic write,
   quarantine on decoder failure, `effective_as_of`-style date column.
5. Seed `CorporateActionStore.add_typed` from it and delete the "Nothing seeds it
   today" note at `interfaces/src/tradex_interfaces/routes/restrictions.py:8-9`.
6. Add a manifest entry with `capture_method: "vendor_api_capture"` and
   `evidence_class: "recorded"`.

**Alternative, cheaper and weaker:** an RTA (Registrar and Transfer Agent) or NSE
corporate-announcements scrape for a bounded symbol set. Acceptable if the raw
response body and its hash are stored.

### 6.3 Unblock action — T13 dated fee schedule

**Who holds it:** the operator, and it needs two separate sources because no
single document carries all components.
**What to capture:**

1. **Exchange rate circulars.** NSE publishes its transaction-charge and
   SEBI-charge circulars as PDF. Capture the PDF byte-for-byte for each component
   and each financial year the backtest touches. Keep the circular reference
   number and the "effective from" date from the document, not from memory.
   Minimum set to unblock the current model: NSE cash-segment transaction charges
   (replaces `_EXCHANGE_RATE`), SEBI turnover fees (replaces `_SEBI_RATE`), and
   the STT notification for the 2024-10-01 boundary the docstring at
   `execution/src/tradex_execution/fees.py:32-33` asserts but does not cite.
2. **The broker's own schedule.** Dhan and Upstox publish pricing pages. Capture
   the page as a file with the fetch date. That covers `_BROKERAGE_RATE`,
   `_BROKERAGE_CAP`, GST and stamp duty, which are broker-policy items, not
   exchange items.
3. **A redacted contract note** — T13's own acceptance criterion demands it
   (`docs/specs/0008-tradex-convergence-execution-blueprint.md`, T13
   "Tests/acceptance": "Reconcile against authorized dated notices and redacted
   actual contract-note examples to the documented rounding boundary"), and
   `docs/architecture-review/2026-12-09-blueprint-task-ledger.md:428` repeats it.
   A single real contract note, with the account number and client id redacted,
   gives the itemization and the rounding boundary that no rate card can.

**How to land it:** store under `data/fee_schedule/<source>/<effective-from>/...`,
one directory per effective date, raw file plus sha256, and a parsed rate table
keyed by `(exchange, segment, product, side, component, effective_from,
effective_to, rate, basis, rounding_rule, evidence_ref, source_hash)`. Then give
`FeeSchedule` (`execution/src/tradex_execution/fees.py:124`) an effective-date
selector so `ChargedFill.fee_schedule_id` (`research.py:1349`) and
`FeeComponent.evidence_ref` (`research.py:1324`) resolve to a real artefact.

Note: the manifest's own `capture_method_vocabulary.kinds_allowing_code_embedded_source`
does permit `fee_schedule` to be code-embedded. That is what makes a documented,
dated constant admissible as a *schedule* — but only if the date and the citation
are in the data, which they are not today. **Do not invent rates to fill the gap.**

### 6.4 Unblock action — T11 captured order cases

**Who holds it:** the operator, on a live broker account. This is the only one of
the three that cannot be produced from any document; it needs a real session.
**What to capture:** one live session with `TRADEX_RECORD_TAPE=1`.

1. Enable the recorder. `runtime/src/tradex_runtime/tape_recorder.py:9` documents
   the gate; `domain/src/tradex_domain/constants.py:120` names the variable. It
   writes `runtime/tapes/tape-<broker>-<date>.jsonl`. That directory does not
   exist yet — the recorder must be run, not written.
2. Place, on a real low-liquidity NSE equity, one limit order far from the touch
   so it produces the three required shapes in one session:
   a **zero-fill acknowledgement** (order accepted, `filled_quantity` 0, resting),
   then a **partial fill** (`PART_TRADED` on Dhan; on Upstox, status staying
   `open` with non-zero `filled_quantity`, which
   `trading/tests/parity/test_live_tape_parity.py` documents as the mapping gap),
   then either a **cancel** of the remainder or a **rejection**.
3. Keep `TRADEX_RECORD_TAPE=1` for a full session including the 15:15-15:30
   window so `recorded_edge_case.terminal_exit_at_session_close` is captured in
   the same run, and kill the process once mid-session after a fill so
   `recorded_edge_case.restart_with_intervening_fill` is captured too.
4. Export **both** the tape file and the matching `SQLiteEventStore` journal
   (`runtime/live/dhan.sqlite`), together with the session clock and broker
   identity, to a versioned path, and record the sha256 of each. The journal is
   the durable half; the tape is the venue half. Today the journal has 305
   events and the tape has zero bytes.
5. Add manifest entries with `capture_method: "broker_store_capture"` for the
   journal and `"vendor_api_capture"` for the tape, both
   `evidence_class: "recorded"`.
6. Only then does `replay/tests/test_recorded_order_lifecycle.py` (the file T11
   names in `docs/specs/0008-tradex-convergence-execution-blueprint.md`) have a
   real branch to enter.

**Sequencing note already recorded and still true:**
`docs/architecture-review/2026-12-09-blueprint-task-ledger.md:426` says T11's
mechanics are implementable now but its acceptance is not, and that
`replay/src/tradex_replay/backtest.py` is under a concurrent writer's lease
(rewritten 2026-12-09 20:24). The implementation can proceed; the acceptance
verdict must stay BLOCKED.

### 6.5 Unblock action — T05 historical membership (the cheapest real win first)

Two actions, in order of cost.

1. **Free, do this now:** recover `Dependencies/nse_delistings.csv` from git blob
   `d5320d4b1af185aea996585d0658de9f0a5f1299` (see §3.1), and re-capture the
   upstream NSE workbook
   (`https://nsearchives.nseindia.com/web/sites/default/files/inline-files/List%20of%20delisted%20Companies.xlsx`,
   sheet `delisted`) so the transcription has a hashed source to cite in
   `ActionEvidence.source_hash`. Keep the existing 438 rows, but verify them
   against the freshly captured workbook rather than trusting the transcription.
   This is a ~1 hour job and it converts an admitted gap into an admitted
   evidence-referring artefact. It does not unblock T05 on its own.
2. **The real fix, and it is a recurring job, not a hunt:** start capturing
   dated constituent snapshots on the cadence the index provider publishes them.
   NSE and Nifty Indices publish constituent lists with effective dates. Use the
   `MasterFileCache` date-by-filename mechanism from §3.3 — it already produces an
   honest `known_at` — and store each snapshot plus the provider's own effective
   date, with per-member `valid_from`/`valid_to` derived from consecutive
   snapshots. This is forward-looking: it cannot recover 2022-2025 membership, and
   **no artefact on this machine can**. Historical membership for 2022-2025 must
   come from the provider's dated archives. That is the honest answer to T05(a),
   and it is why the manifest's conclusion that strict Nifty 500 status remains
   unavailable is correct.

## 7. Surprising, and not one of the three blockers

**7.1 The task brief's branch does not exist as a ref.** The brief said branch
`feat/intraday-edge-rebuild`. `git branch -a` lists 32 refs and none is it. The
reflog explains: `refs/heads/main@{4}: merge feat/intraday-edge-rebuild:
Fast-forward` — the branch was fast-forward merged into `main` and deleted. The
work is present; the name is not. Anyone told to "check out that branch" will
fail. `HEAD` is `cc5659c0`.

**7.2 `services/duckdb-analytics/` holds no data the lake lacks.** The brief
described roughly 3.5k lines that might carry membership or corporate-action
tables. Measured: 2,051 lines across 13 source files and 7 test files. There is
no database file. `DuckDBCatalog.connection`
(`services/duckdb-analytics/src/duck_analytics/catalog.py:67`) calls
`duckdb.connect(":memory:")` and `_register_views` (line 76) creates exactly two
views, `ohlcv_raw` and `ohlcv`, both `read_parquet` over the glob from
`AnalyticsConfig.glob` (`config.py:55`), which defaults to
`$TRADEX_DATALAKE_ROOT/ohlcv/**/data.parquet`. The docstring is explicit: "The
service reads the same files; it never writes them" (`config.py:4-5`). Confirmed
negative. The service is worth knowing about anyway: `catalog.py:44-57`
`dataset_fingerprint` re-hashes every partition's path, size and mtime on access,
which is the closest thing to a lake-level manifest hash in the repo and is a
ready-made identity anchor for T05/T06 coverage claims.

**7.3 A name collision that will burn someone.** `brokers/src/tradex_brokers/common/rate_table.py`
sounds like a fee schedule and is an API throttler (§4.2). `brokers/.../common/resilience.py:68`
calls them "Per-broker rate-limit tables". If a fee-qualification agent greps for
`rate table` under `brokers/`, they will report a find that is not one.

**7.4 A 5.3 MB baseline archive is checked into `docs/`.**
`docs/architecture-review/2026-12-09-blueprint-baseline.tar.gz`, 5,310,504 bytes,
contains 1,975 entries: a source snapshot plus its own `manifest.json`. That
manifest records `"created_utc": "2026-12-09T14:09:34"`, `"branch":
"feat/intraday-edge-rebuild"`, `"head": "f9bf8133b9f1cb3e7c8150602af1d206596b2c6d"`
(commit exists, is an ancestor of `main`, message "feat(vibe): persist portfolio
connections and settings"), `"file_count": 1786`, `"bytes": 19813003`, and a
`scope` line noting it "includes eligible untracked and ignored DuckDB service
source". Its per-file hashes for the four constituent CSVs match the live files
exactly — I verified `nifty500_list.csv` extracts to
`1cef1ce83f5a8441d6e048ffe90b516c1fee194cb1a921350821086b0801677e`, the same
sha256 the recorded manifest carries. Good integrity practice, and worth citing
as a model. But it holds no `nse_delistings.csv` and no fee file — its
`Dependencies/` is the same four CSVs. It is a code snapshot, not an evidence
snapshot, and `excluded` says so: "runtime state; market lake; binaries".

**7.5 The delisting file's deletion was a mistake of scope, not of judgement.**
`docs/audits/2026-09/pending-work-inventory.md:96` already caught a false
"header-only" claim and corrected it to 439 lines. Two weeks later `afa76e38`
deleted the file anyway because its reader was gone. The dead-code rule removed
the data because the code went first. The convergence programme now needs that
data back. Worth writing down as a standing rule for the remaining cleanup waves:
**a sourced dataset outlives its first reader.** The same wave also deleted
`market_data/src/tradex_market_data/universe.py`
(`docs/superpowers/plans/2026-10-22-v4-predeploy-remediation.md:3440`) — the
package's own universe loader — while `domain/src/tradex_domain/universe.py`
survives.

**7.6 One dated, cited external document exists, and it is not a capture.**
`docs/investigation/icicipruli-resolution.md:10-12` states: "According to NSE
circular dated October 16, 2026 (Ref. No: 1871/2026), ICICI Prudential Life
Insurance Company Limited changed its trading symbol from **ICICIPRULI** to
**ICICILIFE**. The BSE notice dated October 22, 2026 confirmed this rename took
effect around that time." That is a real, dated, referenced external authority —
and it is prose in an investigation note with the circular itself absent. It is a
pointer. Capturing `NSE circular 1871/2026` as a hashed file is a one-hour task
that would turn §3.2's second rename from an assertion into evidence, and it is
the same exercise T13 needs for its notices. Its companion is
`docs/investigation/icicipruli-symbol-issue.md` (76 lines), which records the
operational failure the rename caused.

**7.7 The recorded manifest is a moving target, and it is not in git.** It was 736
lines when my brief was written and 776 when I read it, and its
`paper.idempotency.db` row counts are already stale (§5.6). `git status --short`
shows it as `?? trading/tests/fixtures/recorded/manifest.json` — **untracked**.
The whole evidence inventory for the programme currently exists only as one
uncommitted file on this machine, sha256
`879c00ee45255966af12a84d8407f42e78dc5ea7e452cdb43bc33a04bde3b66c`. The §3.1
delisting-ledger lesson is directly relevant: artefacts that are not committed get
deleted by cleanup waves that cannot see a reader. Someone should decide whether
this file is meant to be versioned. Its two pinned parquet fixtures do check out:
`trading/tests/fixtures/recorded/ohlcv_ITC_2026_12_1m.parquet` is 61,197 bytes,
sha256 `e3c43fddb37dc36d47eb1d7d3f7dfa339d7626763987bdd5ef8640fe571eeec3`, 2,449
rows, 2026-12-01 09:15 → 2026-12-09 14:03 — matching both the recorded hash and
the live source partition I hashed separately at
`data/ohlcv/symbol=ITC/year=2026/month=12/data.parquet`. The byte-identical-copy
claim holds for that fixture.

## 8. Coverage claim, honestly bounded

I did not read every byte of the 4.87 GB lake. I enumerated all 27,129 partitions,
read the full schema, and sampled 60 partitions for `kind`, `timeframe` and
timestamp span (§2.2). A partition holding corporate actions or membership data
would have to be an off-schema column in files whose schema I read, and the schema
is uniform across the sample; I judge the risk of missing one as low but not zero.

I did not open `.venv`, `node_modules`, `.mypy_cache`, `.ruff_cache`,
`.pytest_cache` or `.hypothesis` contents for evidence. Package-bundled test CSVs
(numpy validation sets) are third-party data and cannot be TradeX captures.

I did not run the test suite. I did not connect to any broker, endpoint or
network service, and I did not open `.env.local`, `runtime/dhan/token_state.json`
or `runtime/upstox/token_state.json` beyond listing their names and sizes.

I read `gateway/` and `brokers/` but changed nothing there. No file other than
this report was created or modified.
