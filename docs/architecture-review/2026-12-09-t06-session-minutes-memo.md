# T06 decision memo — which minutes a trading session owns

**Date:** 2026-12-09 · **Author:** A1 analyst · **Status:** awaiting a decision · **Code changed:** none
**Revision 2026-12-10:** citation precision only — no option, number or recommendation changed. Two `ledger:` pointers were resolved against the current file (§21 records the same), evidence commands E13 and E14 were added so the 662/186 and 3,588-of-3,606 figures each carry a printed command, and E9's Oct–Dec counts were made explicit. The `ledger:624` digest (`7cf9c1f0…35436`, 357 lines) is revision 1; revision 2 is longer and its digest is deliberately not quoted here — pin it with `shasum -a 256` on this file if the decision record needs a fixed digest.
**Question owned:** card T06 (`docs/specs/0008-tradex-convergence-execution-blueprint.md:863-871`), routed from `docs/architecture-review/2026-12-09-blueprint-task-ledger.md:388` ("A session's own minutes are still an open policy question"). Ledger pointers below are given as `ledger:N`; that file grows under review lanes, so resolve them by the quoted heading rather than the number.

## 1. The question, in plain words

The NSE cash session runs 09:15 to 15:30, but the broker's 1-minute API stops handing back stamps at 15:14. Our lake was filled at different times by different paths, so a recorded trading day holds anywhere from 60 to 376 one-minute bars: some days stop dead at 15:14, most run on to 15:29 or 15:30 and carry the closing prints, a few are cut short at midday. The question is what a *session* is, in our own terms: **which of those recorded minutes belong to the session — the 360 the broker serves, or everything the lake holds up to 15:30 — and is a day that never got a closing print (its last bar is the 15:14 bar) a complete day or a hole-filled one?** Everything downstream inherits the answer: a fifteen-minute bar near the close, a daily bar's closing price and volume, whether a day appears in a backtest at all, and whether the daily bar a backtest trades is the daily bar the trader sees on the chart.

## 2. Why it is undecided

Two doors in one module answer the same recorded day differently, and both answers are pinned by passing tests.

- The **served grid**: `session_slot_bounds` (`market_data/src/tradex_market_data/market_provider.py:97-110`) returns 09:15 .. 15:14+60s, built from `SESSION_LAST_1M = BROKER_LIMITS.dhan_last_1m` (`market_provider.py:76`, `config/src/tradex_config/broker_limits.py:25`) and `MARKET_OPEN` (`domain/src/tradex_domain/market_calendar.py:16`). `bucket_slots` (`market_provider.py:113-133`) turns that into the minutes a bucket *requires*; a minute outside the grid returns an **empty** requirement (`market_provider.py:131-133`), which `_qualified_candles` refuses outright (`market_data/src/tradex_market_data/window_loader.py:187-192`). Minutes *inside* the grid that are present but extra are not just tolerated, they ride into the aggregate, because the aggregation runs over the whole bucket chunk rather than over `expected` (`window_loader.py:196-204`). That is `COMPLETION_POLICY = "qualified-closed-buckets/v2"` (`window_loader.py:96`, explained at `window_loader.py:85-95` and `window_loader.py:166-173`).
- The **display door**: `ParquetStorage.read` keeps everything in 09:15–15:30 inclusive (`market_data/src/tradex_market_data/parquet_storage.py:315-325`, applied at `:1252-1256`) and `load` resamples it (`window_loader.py:254-300`).

The exact disagreement, on real recorded data, one session, ITC 2026-03-02 (375 bars, 09:15–15:29) — the command is E8 in the evidence block below:

```
M1 display 375 last 15:29 | causal 360 last 15:14
M5 display  75 last 15:25 | causal  72 last 15:10
M15 display 25 last 15:15 | causal  24 last 15:00
D1 display   1             | causal   1             | OHLCV identical
```

So the causal door drops the last 15 recorded minutes at every intraday width while counting them in the daily bar. The pieces do not add to the whole: for that same ITC session the 360 causal minute bars sum to 19,608,560 volume against the causal daily bar's 21,922,920 — **10.6% of the day's volume is in the daily bar and in no intraday bar**; RELIANCE 2026-05-05 is 22,212,444 against 23,445,055 (5.3%). Any VWAP, turnover or volume-scaled feature therefore means two different things on the same door at two different widths.

Both answers are pinned, in the same file, by tests that assert *opposite* invariants:

- `trading/tests/datalake/test_market_window_loader.py:652-682` `test_the_minute_view_stops_at_the_served_ceiling` asserts `len(display)==375` and `len(causal)==360` (`:679-680`) and says in its docstring that this pins today's answer so T06 can be seen to change it (`:656-661`).
- The same file asserts the opposite invariant on the other fixture: `test_a_daily_bucket_closes_with_its_session_not_at_midnight` requires the daily bar's close and volume to equal the 360-minute view (`:401-406`) — true only because the December capture is 360-shape (`:206-208`).
- `test_the_daily_bar_carries_the_closing_print` (`:626-650`) requires the daily close to be the 15:29 print and *not* the 15:14 price (`:649-650`).

Two more paths hold a third and fourth opinion, which is why this is a programme question rather than a one-line fix: the repair path treats everything past 15:14 as unfetchable and calls it the close (`market_data/src/tradex_market_data/gap_detector.py:13-18`, `:191`, `:266-268`; `sync_service.servable_bounds` caps every request at 15:14, `market_data/src/tradex_market_data/sync_service.py:40,64-71`; tests at `trading/tests/datalake/test_session_grid_calibration.py:237-246` and `trading/tests/datalake/test_sync_service.py:208-215,365-372`), while the density band that scores lake quality treats 09:16–15:29 as expected interior (`test_session_grid_calibration.py:164-174`, `len(interior) == 374`).

**The daily bar is also not stable under today's rule.** `bucket_close` closes a D1 bucket at `MARKET_CLOSE` = 15:30 (`market_provider.py:136-147`, `:146`), but the 15:30 stamp that rides along in the aggregate only becomes available at 15:31 (`market_provider.py:177,195-201`). RELIANCE 2026-05-05, the same bucket, three decision instants:

```
D1 as of 15:29: no bar
D1 as of 15:30: (00:00, close 1463.0, vol 23393024)
D1 as of 15:31: (00:00, close 1467.7, vol 23445055)   <-- the emitted bar mutates
D1 as of 16:00: (00:00, close 1467.7, vol 23445055)
```

This affects every session that carries a 15:30 print whose price differs from 15:29: **186 of the 662 sessions that carry such a stamp** (E13) — and those are exactly the 186 whose 15:30 row carries volume; the other 476 are zero-volume repeats of the 15:29 price. It contradicts the door's own promise that "the answer cannot change when the lake later grows" (`window_loader.py:22`).

### Corrections to the inherited brief (measured, not assumed)

1. **The branch is `main`, not `feat/intraday-edge-rebuild`** (`git branch --show-current` → `main`).
2. **The session-shape distribution is not 2025–2026.** The inherited `{60:3, 196:3, 289:1, 346:1, 351:1, 360:115, 374:6, 375:2817, 376:659}` (3,606 sessions) reproduces exactly for RELIANCE+ITC+TCS across **all recorded years 2022–2026** (E1 below). Restricted to 2025+2026 it is `{60:3, 196:3, 289:1, 351:1, 360:115, 374:3, 375:1081, 376:188}` (1,395 sessions). The rest of this memo uses the all-year figure.
3. **"470 carry one or two" zero-volume late bars → 474.** Measured: 177 sessions carry exactly 1, 297 carry exactly 2, 106 carry exactly 14 (reproducing the inherited 106), 2 carry 15; 582 sessions carry at least one, out of 3,484 that carry late rows at all (E2).
4. **The inherited "0 causal vs 21 display" figure mixes two windows, and the ledger it comes from has already corrected its own version of it.** The ledger's claim is "display 46, causal 0" for RELIANCE 2026-09-01..12-01 (`ledger:485`, §15a); the "21 display" in the brief is a September-only window that no file states. Re-deriving the pre-correction rule (`present == bucket_slots(...)`) on the current tree for RELIANCE gives **30 daily bars for 2026-09-01..12-01** (display 46) and **6 for September alone** (display 21), because 30 sessions in that window are 360-shape and satisfy set equality. The "0" reproduces exactly for the all-375/376 regime: **RELIANCE 2026-05-01..09-01 → display 85, v1 0, v2 84** (E5) — and the ledger now records the same correction at `ledger:487`, with the same numbers. The partitions involved were written 2026-10-06 (month=09) and 2026-11-09 (month=10, 11) — `stat -f "%Sm %N" -t "%Y-%m-%d" data/ohlcv/symbol=RELIANCE/year=2026/month=*/data.parquet` — before the 2026-12-09 measurement, so this is a window misattribution rather than stale data. Everything else inherited checks out: 45 causal vs 46 display Sep–Dec with exact agreement on all 45 shared bars and 2026-10-22 as the single refusal (`ledger:495`); the ITC March fixture is byte-identical to `data/ohlcv/symbol=ITC/year=2026/month=03/data.parquet`, sha256 `305c027f…e8ad`, 7,125 rows, 19 sessions of exactly 375, zero zero-volume rows, 09:15–15:29 (E4).
5. **The 196-bar session of 2026-10-22 is not a per-symbol hole.** RELIANCE, ITC and TCS all hold exactly 196 bars ending 12:30, and so do INFY and SBIN; the three 60-bar sessions (2025-10-21, ending 14:44) are likewise market-wide (E6). Neither date is in the only calendar this checkout has, `NSE_HOLIDAYS_2026` — six entries, 2026 only (`domain/src/tradex_domain/market_calendar.py:54,63-65`). And 2026-03-03, which has no session at all for ITC, INFY or HDFCBANK, is also missing from it (E6, E11, E12). Today's rule calls those days "sessions with holes"; the shape of the evidence says they are short sessions and closed markets. **That distinction is the part of the question this memo cannot answer.**
6. **`history_as_of` has no production caller** — `grep -rn "history_as_of(" --include="*.py"` outside `market_data/` and `trading/tests/` returns nothing; chart, stream, scanner and agent tools all use the display door (`interfaces/src/tradex_interfaces/routes/chart.py:211,1246`, `routes/stream.py:203`, `strategy/src/tradex_strategy/core/scanner.py` via `runtime/src/tradex_runtime/startup.py:1094`, `interfaces/src/tradex_interfaces/agent/tools.py:148,273`). Nothing a trader is running today is wrong because of this; every backtest that switches to the decision door will be.

### Evidence commands (all read-only; run from the repository root)

```bash
# E1 session-shape distribution, RELIANCE+ITC+TCS, all recorded years
.venv/bin/python - <<'PY'
import glob, collections, pandas as pd
cnt = collections.Counter()
for s in ("RELIANCE","ITC","TCS"):
    for f in glob.glob(f"data/ohlcv/symbol={s}/year=*/month=*/data.parquet"):
        ts = pd.read_parquet(f, columns=["timestamp"])["timestamp"]
        for day, n in ts.dt.date.value_counts().items(): cnt[int(n)] += 1
print(dict(sorted(cnt.items())), "sessions:", sum(cnt.values()))
PY
# -> {60:3, 196:3, 289:1, 346:1, 351:1, 360:115, 374:6, 375:2817, 376:659} sessions: 3606

# E2 zero-volume rows past 15:14 per session
.venv/bin/python - <<'PY'
import glob, pandas as pd, collections
c = collections.Counter(); last_zero = 0
for s in ("RELIANCE","ITC","TCS"):
    for f in glob.glob(f"data/ohlcv/symbol={s}/year=*/month=*/data.parquet"):
        df = pd.read_parquet(f, columns=["timestamp","volume"]).sort_values("timestamp")
        df["t"] = pd.to_datetime(df.timestamp).dt.time
        for day, g in df.groupby(df.timestamp.dt.date):
            late = g[g.t > pd.Timestamp("15:14").time()]
            c[int((late.volume == 0).sum())] += 1
            last_zero += int(g.iloc[-1].volume == 0)
print(dict(sorted(c.items())), "sessions ending on a zero-volume row:", last_zero)
PY
# -> {0: 3024, 1: 177, 2: 297, 14: 106, 15: 2} ; 522 end on a zero-volume row

# E3 what the tail minutes are: real trading, not filler
.venv/bin/python - <<'PY'
import glob, pandas as pd
rows = []
for s in ("RELIANCE","ITC","TCS"):
    for f in glob.glob(f"data/ohlcv/symbol={s}/year=*/month=*/data.parquet"):
        df = pd.read_parquet(f, columns=["timestamp","volume"]).sort_values("timestamp")
        df["t"] = pd.to_datetime(df.timestamp).dt.time
        for day, g in df.groupby(df.timestamp.dt.date):
            late = g[g.t > pd.Timestamp("15:14").time()]; tot = int(g.volume.sum())
            rows.append((len(late), int((late.volume>0).sum()), 100.0*late.volume.sum()/tot if tot else 0.0))
x = pd.DataFrame(rows, columns=["late","traded","share"])
print("sessions with a tail:", int((x.late>0).sum()), "| tail fully traded:", int((x.traded==x.late).sum()),
      "| tail volume share median %.2f p90 %.2f max %.2f" % (x.share.median(), x.share.quantile(.9), x.share.max()))
PY
# -> sessions with a tail: 3484 | tail fully traded: 3024 | median 8.65% of the day's volume (p90 14.35%, max 76.49%)

# E4 the full-shape fixture
shasum -a 256 trading/tests/fixtures/recorded/ohlcv_ITC_2026_03_1m.parquet
cmp trading/tests/fixtures/recorded/ohlcv_ITC_2026_03_1m.parquet data/ohlcv/symbol=ITC/year=2026/month=03/data.parquet
# -> 305c027fafa65efc33abec6fefa5542a7ef6c698f0152953e87c65433eabe8ad ; identical

# E5 the two completion rules, side by side, on the live lake
.venv/bin/python - <<'PY'
import warnings, pandas as pd, tradex_domain.timeframe as TF
warnings.simplefilter("ignore")
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.research import select_available_observations
from tradex_domain.timeframe import to_wall_seconds
from tradex_market_data.market_provider import ParquetMarketProvider, bucket_slots
from tradex_market_data.window_loader import MarketWindowLoader
L = MarketWindowLoader(provider=ParquetMarketProvider(base_path="data")); i = Equity.of("NSE","RELIANCE")
def v1(o):
    b = {}
    for x in o: b.setdefault(TF.bucket_wall_seconds(to_wall_seconds(x.interval_start), 86400), []).append(x)
    return sum(1 for st, ch in b.items() if set(bucket_slots(st, Timeframe.D1)) == {to_wall_seconds(y.interval_start) for y in ch})
for a, z in (("2026-05-01","2026-09-01"), ("2026-09-01","2026-12-01")):
    o = L.provider.read_observations(i, pd.Timestamp(a).to_pydatetime(), pd.Timestamp(z+" 12:00").to_pydatetime(), snapshot_id="s")
    d = L.load(i, Timeframe.D1, pd.Timestamp(a).to_pydatetime(), pd.Timestamp(z+" 12:00").to_pydatetime())
    print(a, z, "display", len(d.candles), "v1", v1(o), "v2",
          len(L.history_as_of(i, Timeframe.D1, pd.Timestamp(a).to_pydatetime(), pd.Timestamp(z+" 12:00").to_pydatetime(), "s").candles))
PY
# -> 2026-05-01 2026-09-01 display 85 v1 0  v2 84
# -> 2026-09-01 2026-12-01 display 46 v1 30 v2 45

# E6 the truncated families are market-wide, not per-symbol
.venv/bin/python - <<'PY'
import pandas as pd
for sym, day, ym in [("RELIANCE","2026-10-22",("2026","10")),("ITC","2026-10-22",("2026","10")),
                     ("INFY","2026-10-22",("2026","10")),("SBIN","2026-10-22",("2026","10")),
                     ("LT","2025-10-21",("2025","10")),("SBIN","2025-10-21",("2025","10"))]:
    d = pd.read_parquet(f"data/ohlcv/symbol={sym}/year={ym[0]}/month={ym[1]}/data.parquet", columns=["timestamp"])["timestamp"]
    g = d[d.dt.date == pd.Timestamp(day).date()]
    print(sym, day, len(g), g.max().time())
PY
# -> 196 12:30:00 on all four of 2026-10-22 ; 60 14:44:00 on both 2025-10-21 rows

# E7 the cost of excluding the tail from every aggregate
.venv/bin/python - <<'PY'
import glob, pandas as pd
p = []
for s in ("RELIANCE","ITC","TCS"):
    for f in glob.glob(f"data/ohlcv/symbol={s}/year=*/month=*/data.parquet"):
        df = pd.read_parquet(f, columns=["timestamp","close","volume"]).sort_values("timestamp")
        df["t"] = pd.to_datetime(df.timestamp).dt.time
        for day, g in df.groupby(df.timestamp.dt.date):
            sv = g[g.t <= pd.Timestamp("15:14").time()]
            if len(sv): p.append(abs(float(g.iloc[-1].close)-float(sv.iloc[-1].close))/float(sv.iloc[-1].close)*100)
x = pd.Series(p); print("sessions:", len(x), "close changes:", int((x>0).sum()),
      "median %.4f%% p90 %.4f%% max %.4f%%" % (x.median(), x.quantile(.9), x.max()))
PY
# -> sessions: 3606 close changes: 3382 median 0.0940% p90 0.3219% max 3.3661% (ITC 2026-08-31: 255.5 vs 264.4)

# E8 the two doors at every width, one session, and the pieces-vs-whole volume gap
.venv/bin/python - <<'PY'
import warnings, pandas as pd
warnings.simplefilter("ignore")
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity
from tradex_market_data.market_provider import ParquetMarketProvider
from tradex_market_data.window_loader import MarketWindowLoader
L = MarketWindowLoader(provider=ParquetMarketProvider(base_path="data")); i = Equity.of("NSE","ITC")
D = pd.Timestamp("2026-03-02").to_pydatetime()
dec = pd.Timestamp("2026-03-02 15:31").to_pydatetime()          # one session only
d1 = L.history_as_of(i, Timeframe.D1, D, dec, "snap").candles[0]
for tf in (Timeframe.M1, Timeframe.M5, Timeframe.M15, Timeframe.D1):
    a = L.load(i, tf, D, pd.Timestamp("2026-03-03").to_pydatetime())
    b = L.history_as_of(i, tf, D, dec, "snap")
    print(tf.name, "display", len(a.candles), a.candles[-1].timestamp.strftime("%H:%M"),
          "| causal", len(b.candles), b.candles[-1].timestamp.strftime("%H:%M"))
m1 = L.history_as_of(i, Timeframe.M1, D, dec, "snap").candles
print("causal M1 volume sum", sum(int(c.volume.value) for c in m1), "vs causal D1 volume", int(d1.volume.value))
for tf in (Timeframe.M1, Timeframe.M5, Timeframe.M15):          # the 09:50 reference scenario
    w = L.history_as_of(i, tf, D, pd.Timestamp("2026-03-02 09:50").to_pydatetime(), "snap")
    print("09:50", tf.name, len(w.candles), w.candles[-1].timestamp.strftime("%H:%M"))
PY
# -> M1 display 375 15:29 | causal 360 15:14      M5 display 75 15:25 | causal 72 15:10
# -> M15 display 25 15:15 | causal 24 15:00       D1  display 1        | causal 1  (OHLCV identical)
# -> causal M1 volume sum 19,608,560 vs causal D1 volume 21,922,920  (10.6% of the day)
# -> 09:50 M1 35 bars (last 09:49), M5 7 (09:45), M15 2 (09:30)

# E9 the recent regime is the 360-bar shape (the availability risk for option B)
.venv/bin/python - <<'PY'
import glob, pandas as pd
rows=[]
for s in ("RELIANCE","ITC","TCS"):
    for f in glob.glob(f"data/ohlcv/symbol={s}/year=*/month=*/data.parquet"):
        d = pd.read_parquet(f, columns=["timestamp"])["timestamp"]
        for day, g in d.groupby(d.dt.date):
            tt = set(pd.to_datetime(g).dt.time)
            rows.append((str(pd.Timestamp(day).to_period("M")), len(g),
                         sum(t > pd.Timestamp("15:14").time() for t in tt)))
x = pd.DataFrame(rows, columns=["ym","n","ntail"])
print(pd.DataFrame({"360-shape": x[x.n==360].groupby("ym").size(), "sessions": x.groupby("ym").size()})
      .dropna().tail(4).astype(int).to_string())
q = x[x.ym.isin(["2026-10","2026-11","2026-12"])]
print("Oct-Dec 2026 sessions:", len(q), "| carrying any minute past 15:14:", int((q.ntail>0).sum()))
PY
# -> 2026-09: 18 of 63 | 2026-10: 57 of 60 | 2026-11: 30 of 30 | 2026-12: 10 of 11  (57+30+10 = 97 Oct-Dec)
# -> Oct-Dec 2026 sessions: 101 | carrying any minute past 15:14: 0
#    confirmed per-session: Oct-Dec 2026 sessions 101, qualifying on the 360 grid 97,
#    of those qualifying ones carrying any minute past 15:14: 0

# E10 the prior-day bar a 09:50 decision carries, under A/C
.venv/bin/python - <<'PY'
import pandas as pd
g = pd.read_parquet("data/ohlcv/symbol=ITC/year=2026/month=03/data.parquet", columns=["timestamp","close","volume"])
g = g[pd.to_datetime(g.timestamp).dt.date == pd.Timestamp("2026-03-02").date()].sort_values("timestamp")
sv = g[g.timestamp.dt.time <= pd.Timestamp("15:14").time()]
print("2026-03-02 close/vol whole session:", g.iloc[-1].close, int(g.volume.sum()),
      "| through 15:14 only:", sv.iloc[-1].close, int(sv.volume.sum()))
PY
# -> 314.7 / 21,922,920  vs  315.4 / 19,608,560

# E11 the in-repo calendar does not describe the lake
.venv/bin/python - <<'PY'
import pandas as pd
from tradex_domain.market_calendar import NSE_HOLIDAYS_2026
print(len(NSE_HOLIDAYS_2026), "dates; 2026-03-03 in set:", pd.Timestamp("2026-03-03").date() in NSE_HOLIDAYS_2026,
      "; 2026-10-22 in set:", pd.Timestamp("2026-10-22").date() in NSE_HOLIDAYS_2026)
PY
# -> 6 dates; 2026-03-03 in set: False ; 2026-10-22 in set: False
#    yet the lake holds no session at all on 2026-03-03 for ITC, INFY or HDFCBANK (E12)

# E12 cross-symbol shape check for the event dates
.venv/bin/python - <<'PY'
import pandas as pd
for sym, day, ym in [("RELIANCE","2026-10-22",("2026","10")),("ITC","2026-10-22",("2026","10")),
                     ("INFY","2026-10-22",("2026","10")),("SBIN","2026-10-22",("2026","10")),
                     ("LT","2025-10-21",("2025","10")),("SBIN","2025-10-21",("2025","10")),
                     ("INFY","2026-03-03",("2026","03")),("HDFCBANK","2026-03-03",("2026","03"))]:
    d = pd.read_parquet(f"data/ohlcv/symbol={sym}/year={ym[0]}/month={ym[1]}/data.parquet", columns=["timestamp"])["timestamp"]
    g = d[d.dt.date == pd.Timestamp(day).date()]
    print(sym, day, len(g), g.max().time() if len(g) else "-")
PY
# -> 2026-10-22: 196 / 12:30 for all four symbols ; 2025-10-21: 60 / 14:44 for both
# -> 2026-03-03: 0 bars for INFY and HDFCBANK (market closed, date absent from the calendar)

# E13 the 15:30-print population behind the daily-bar mutation (section 2, option A/B/D)
.venv/bin/python - <<'PY'
import glob, pandas as pd
carry = differ = vpos = 0
for s in ("RELIANCE","ITC","TCS"):
    for f in glob.glob(f"data/ohlcv/symbol={s}/year=*/month=*/data.parquet"):
        g = pd.read_parquet(f, columns=["timestamp","close","volume"]); g["t"] = pd.to_datetime(g.timestamp).dt.time
        for day, x in g.groupby(pd.to_datetime(g.timestamp).dt.date):
            a30 = x[x.t == pd.Timestamp("15:30").time()]
            if not len(a30): continue
            carry += 1; vpos += int(float(a30.iloc[-1].volume) > 0)
            a29 = x[x.t == pd.Timestamp("15:29").time()]
            differ += int(len(a29) and float(a30.iloc[-1].close) != float(a29.iloc[-1].close))
print("15:30 rows:", carry, "| differs from 15:29:", differ, "| carries volume:", vpos, "| zero-volume:", carry-vpos)
PY
# -> 15:30 rows: 662 | differs from 15:29: 186 | carries volume: 186 | zero-volume: 476

# E14 how many sessions qualify on the 360 served minutes today (comparison table, option A risk)
.venv/bin/python - <<'PY'
import glob, pandas as pd
grid = {t.time() for t in (pd.Timestamp("1970-01-01 09:15") + pd.Timedelta(minutes=i) for i in range(360))}
tot = qual = 0
for s in ("RELIANCE","ITC","TCS"):
    for f in glob.glob(f"data/ohlcv/symbol={s}/year=*/month=*/data.parquet"):
        d = pd.read_parquet(f, columns=["timestamp"])["timestamp"]
        for day, g in d.groupby(d.dt.date):
            tot += 1; qual += int(grid <= set(pd.to_datetime(g).dt.time))
print("sessions:", tot, "qualify on the 360-minute served grid:", qual)
PY
# -> sessions: 3606 qualify on the 360-minute served grid: 3588

# E15 which sessions the hole rule refuses, and what the holes are (options A, B, D "Families")
.venv/bin/python - <<'PY'
import glob, pandas as pd
gt = {t.time() for t in (pd.Timestamp("1970-01-01 09:15") + pd.Timedelta(minutes=i) for i in range(360))}
for s in ("RELIANCE","ITC","TCS"):
    for f in glob.glob(f"data/ohlcv/symbol={s}/year=*/month=*/data.parquet"):
        d = pd.read_parquet(f, columns=["timestamp"])["timestamp"]
        for day, g in d.groupby(d.dt.date):
            tt = set(pd.to_datetime(g).dt.time)
            if len(g) >= 360 and not gt <= tt:
                print(s, day, len(g), "missing:", [m.strftime("%H:%M") for m in sorted(gt - tt)],
                      "| last", max(tt).strftime("%H:%M"))
PY
# -> 2026-01-02: 374 bars, missing 09:15, last 15:29   (all three symbols)
# -> 2022-11-23: 374 bars, missing 10:18, last 15:29   (all three symbols)
# -> 2022-01-27: 375 bars, missing 14:15, last 15:30   (all three symbols)
#    = the 6 sessions of shape 374 plus the 3 single-hole 375s in E1's distribution
```

## 3. Options

Every option changes `bucket_slots` (`market_provider.py:113-133`) and/or `_qualified_candles` (`window_loader.py:185-204`) and/or `bucket_close` (`market_provider.py:136-147`), and any option other than A must bump `COMPLETION_POLICY` to `qualified-closed-buckets/v3` (`window_loader.py:96`) because the policy string rides in the cache identity (`window_loader.py:379-388`). None of them touches the gateway or broker lanes.

### A. Status quo — certify on the served minutes, aggregate whatever arrived

**Rule.** A session owns 09:15–15:14; it is complete when those 360 minutes are present; a day's aggregate additionally takes whatever the capture holds past the ceiling; a day with no closing print is complete.

**Delta.** None. The behaviour is `market_provider.py:97-133` plus `window_loader.py:187-204`.

**Aggregates vs the chart.** D1 matches the chart exactly (verified on 45 of 45 shared RELIANCE bars, E5). M1/M5/M15 are short by 15–16 minutes and by a median 8.65% of the day's volume (E3), so a 15:20 candle exists on the chart and nowhere in the decision path, and the intraday pieces do not sum to the daily whole.

**Families.** 360 (115 sessions): complete, daily close = the 15:14 price. 374 (6): refused — they miss a required minute (2026-01-02 misses the 09:15 open, 2022-11-23 misses 10:18) while carrying a real 15:29 close, and three 375-shape sessions miss 14:15 on 2022-01-27 (E15). 375 (2,817) and 376 (659): complete, daily close = the last recorded print. 196-bar 2026-10-22: refused, as intended. 60/289/346/351: refused (E1, E15).

**Tests.** All 19 in `test_market_window_loader.py` keep passing (measured: `19 passed`), as do the 50 in `test_session_grid_calibration.py`, `test_market_provider.py` and `test_sync_service.py` together (measured: `50 passed`). Nothing new required.

**09:50 decision.** 35 M1 bars (last 09:49), 7 M5, 2 M15 — correct (E8) — plus the prior session's D1 bar carrying the 15:29 or 15:30 print. The defect is not at 09:50; it is that a D1 bar can change under the strategy's feet if it is read between 15:30 and 15:31 (186 sessions, E13), and that the intraday and daily views disagree by construction.

**Effort.** 0 days.

**Risk.** High and structural. The two-door parity claim T08/T21 must assert (blueprint `:851`, AC02 at `:1350`) is false at every width but D1, and the mutation breaks the "cannot change" promise at `window_loader.py:22`. Choosing A without recording it as a choice is how the next agent "fixes" one door and silently breaks the other.

### B. Own and require the printed session — no closing print, no day

**Rule.** A session owns 09:15–15:29 (15:30 where present) and is complete only when all of it is present; a day whose last bar is 15:14 is incomplete.

**Delta.** `session_slot_bounds` returns the close instead of the served ceiling (`market_provider.py:110`, with `_SESSION_SERVABLE_END_WALL` at `:85` becoming `_SESSION_CLOSE_WALL + 60`); `bucket_slots` unchanged in shape (`:129-133`); `_qualified_candles`' subset test at `window_loader.py:189` now bites the tail; `bucket_close` for D1 becomes day + 15:31 (`market_provider.py:146`).

**Aggregates vs the chart.** The best of the options: pieces = whole at every width and the daily close is the exchange's closing print. But only for captures that have the print.

**Families.** 360 (115) → **refused**. 374 (6) and the 3 single-hole sessions (E15) → refused. 375/376 → qualified. 196/60/289 → refused.

**Tests.** `test_the_minute_view_stops_at_the_served_ceiling` (`:652`) is deleted or inverted; `test_a_daily_bucket_closes_with_its_session_not_at_midnight` (`:360-406`) breaks — its fixture (`ohlcv_ITC_2026_12_1m.parquet`, 6 sessions of exactly 360, E-verify at `:53-56`) produces no daily bar at all, and `test_an_incomplete_session_yields_no_daily_bar` (`:408`) silently stops being about the 289-bar session because now *nothing* is complete. `test_session_grid_calibration.py:240-246` and `test_sync_service.py:208-215,365-372` all contradict the option: they assert a 15:14-ending session is complete and that the tail is never fetched.

**09:50 decision.** Intraday counts unchanged; the *prior* day is missing whenever the prior day was captured 360-shape, i.e. always, recently.

**Effort.** ~3 days of code and test rework, and it cannot be made to work: `sync_service.servable_bounds` caps at 15:14 (`sync_service.py:64-71`) and the gap detector refuses to chase the tail because "no broker serves it" (`gap_detector.py:266-268`). There is no repair path for the minutes this rule demands.

**Risk.** Highest, and measured rather than argued. The lake's most recent regime *is* 360-shape: Sep 2026 18/63, Oct 57/60, Nov 30/30, Dec 10/11 sessions, and **0 of the 97 sessions that qualify today in Oct–Dec 2026 carry a 15:29/15:30 print** (E9). Adopting B silently blanks the causal daily series for the whole last quarter — for RELIANCE, 24 qualified days become 0.

### C. Served-grid purity — 15:14 is the close, everywhere

**Rule.** A session owns exactly 09:15–15:14; nothing outside that grid is aggregated anywhere; a day with no closing print is complete and its close is the 15:14 price.

**Delta.** One line at the aggregate: build from `expected` instead of from the whole chunk (`window_loader.py:196-204`). `bucket_slots`, `session_slot_bounds` and `bucket_close` stay as they are.

**Aggregates vs the chart.** Fully self-consistent and fully stable, and the daily bar now disagrees with the chart's daily bar for most days: measured on 3,606 sessions, the daily close changes on **3,382 (93.8%)**, median |Δ| 0.094%, p90 0.322%, max 3.366% (ITC 2026-08-31: 255.5 under A, 264.4 under C), and the day's volume drops by a median 8.65% (E7). It also breaks `test_the_daily_bar_carries_the_closing_print` (`:626-650`) and `test_the_causal_daily_bar_agrees_with_the_display_daily_bar` (`:599-624`) — the two tests that were written to prove the 15a correction.

**Families.** 360/374/375/376 all qualify on the same 360 minutes, so all four produce the same *kind* of bar; the tail is display-only. Note the tail is not filler: 3,024 of the 3,484 tailed sessions have every tail minute traded (E3), so C discards 15 real minutes and, for 376-shape days, the 186 genuine 15:30 prints.

**Tests.** Two `TestFullSessionCapture` tests rewrite, `TestHistoryAsOf` untouched, the sync and gap suites untouched.

**09:50 decision.** Identical intraday view; the prior day's D1 close is 315.4 rather than 314.7 for ITC 2026-03-02 (0.22% apart, E10) — a systematically stale close feeding any gap, range or overnight feature.

**Effort.** ~1 day. **Risk.** Medium: no availability cliff, no mutation, maximal reversibility, but the backtest's daily close stops matching the trader's chart and the venue's close for 94% of days, which is exactly the parity failure this programme exists to remove.

### D. Two grids, stated honestly (recommended)

**Rule.** A session is *certified* on the minutes the venue reliably serves (09:15–15:14), so a day with no closing print is complete; a session *owns* every minute the lake is allowed to hold (09:15–15:30 inclusive, the store's own mask at `parquet_storage.py:315-325`), so those minutes are bars at every width and not just inside the daily total; and the daily bucket closes only when the last ownable minute has closed.

**Delta.** (i) `session_slot_bounds` gains a second, explicit return — the certified range stays as at `market_provider.py:110`, and a new `owned_slot_bounds` (same function family, `:97-110`) returns day+09:15 to day+15:31; (ii) `bucket_slots` (`market_provider.py:129-133`) keeps the certified test for **D1 only** and uses the owned grid for intraday widths, so a 15:20 M1 bucket requires only {15:20} and a 15:15 M15 bucket requires 15:15–15:29; (iii) `bucket_close` for D1 becomes `day_wall + _SESSION_CLOSE_WALL + 60` (`market_provider.py:146`) so the emitted bar cannot mutate; (iv) `COMPLETION_POLICY` → `v3` (`window_loader.py:96`). No new component, no rewrite; the certified/owned split is the distinction the docstrings already make in prose (`market_provider.py:102-108`, `window_loader.py:44-47`).

**Aggregates vs the chart.** Both doors return the same bars for the same session at every width: M1 375 (or 360 for a 360-shape day, because the missing minutes are genuinely absent, not refused), M5 75/72, M15 25/24, D1 unchanged and equal to the chart's D1. Pieces sum to the whole by construction.

**Families.** 360 → complete; its intraday view ends at 15:14, matching the capture. 375/376 → complete, tail minutes visible as bars, daily close the last print. 374 and the 3 single-hole sessions (E15) → refused (a required minute is missing) — same as today. 196/60/289 → refused today and under D; whether they *should* be is option E's question. **Residual:** the lone 15:30 minute cannot complete an M5 or M15 bucket, so 662 sessions keep a 1-minute pieces/whole gap (0.2% of a session) instead of 15 minutes (8.65% of the day's volume). The variant that ends ownership at 15:29 removes even that, at the cost of the 186 traded 15:30 prints; that sub-choice is one line and is worth 60 seconds of the decider's time, not a second memo.

**Tests.** `test_the_minute_view_stops_at_the_served_ceiling` (`:652-682`) inverts to equal counts and should be renamed to say so; `test_a_daily_bucket_closes_with_its_session_not_at_midnight` (`:360-406`) moves its `at_close` instant from 15:30 to 15:31 (lines `:377-378`) and its 360-equality assertions (`:401-406`) then hold for *both* fixtures rather than only the December one. New tests needed, all on recorded data: (1) causal M1 == display M1 for the March capture and for a 360-shape October day; (2) sum of causal M1 volume == causal D1 volume for a 375-shape session (currently false by 10.6%, E8); (3) D1 at 15:30 equals D1 at 15:31 equals D1 at 23:00 for RELIANCE 2026-05-05 (currently 1463.0 then 1467.7); (4) a 360-shape session is still complete. The sync/gap suites (`test_sync_service.py:208-215`, `test_session_grid_calibration.py:237-246`) stay green: the fetch-side ceiling is a *broker* fact and D does not pretend otherwise.

**09:50 decision.** Byte-identical to A: 35 M1 / 7 M5 / 2 M15 (E8). D changes nothing a 09:50 strategy sees except that its prior-day D1 bar is now guaranteed stable and its intraday bars add up to it.

**Effort.** ~2 days (one function split in `market_provider.py`, one call site in `window_loader.py`, four tests, the policy bump, and a re-run of the two-door parity across the three symbols).

**Risk.** Medium-low. The failure mode is subtle: a session whose tail is *partly* recorded (e.g. 15:15–15:20 present, the rest absent) now shows tail bars while still certifying on the served 360, so its intraday view is complete-looking but short. That is honest (the data really is missing) and the gap detector already classifies tail minutes as non-fetchable edges (`gap_detector.py:13-18`), but it means D's parity is per-capture rather than guaranteed, and it should be stated in the docstring at `window_loader.py:24-47`.

### E. Calendar-first — the session's minutes come from a per-date record

**Rule.** No fixed grid: for each date, a qualified session record supplies open, last 1-minute stamp and close, and both certification and ownership read it; a market-wide early stop (2026-10-22) is a *short session* that produces a daily bar, not a hole.

**Delta.** `session_slot_bounds`/`bucket_slots`/`bucket_close` take a calendar argument (`market_provider.py:97-147`), `window_loader.py:185-214` resolves it per bucket day, the `W1` refusal lifts (`window_loader.py:371-376`), and `market_calendar.py:54` is superseded by dated evidence.

**Aggregates / families / 09:50.** The only option that can be right about 2026-10-22, 2025-10-21, 2026-03-03 and a Diwali muhurat session, and the only one that makes the loader's "Known gap" paragraph (`window_loader.py:24-33`) disappear. 360/374/375/376 stop being families to choose between — each day gets its own answer.

**Tests.** All 19 loader tests plus the grid-calibration and sync suites need a fixture calendar; new ones needed for half days and for a session record that disagrees with the capture.

**Effort.** ~5 days of code, **and it cannot start from this checkout**: the only calendar here is six hardcoded 2026 dates (`market_calendar.py:54-65`) that already disagree with the lake (2026-03-03 has no session for ITC, INFY or HDFCBANK and is not in the set, E11), and the blueprint makes T06 depend on T05, which is blocked for want of dated membership and corporate-action evidence (`blueprint:853-861,863-871,1190-1194,1252-1255`; `ledger:167` and `:172`, which name dated membership and corporate actions as exactly that blocker).

**Risk.** Highest schedule risk and the only option with an external dependency. Approving E today means approving a card that cannot run.

## 4. Comparison

| Option | Chart fidelity | Causality risk | Data availability risk | Effort | Reversibility |
|---|---|---|---|---|---|
| **A** status quo | D1 only; M1/M5/M15 short by 15 min and a median 8.65% of day volume | **Mutation** on 186 sessions (E13); pieces ≠ whole on 3,484 | none (3,588 of 3,606 qualify, E14) | 0 d | n/a — it is the current state |
| **B** require the closing print | best when the print exists | low | **catastrophic**: 0 of the 97 Oct–Dec sessions that qualify today carry a print (E9); last quarter's D1 series empties; repair path refuses the tail by design | 3 d | poor — unfetchable data |
| **C** served-grid purity everywhere | daily close ≠ chart on 3,382 of 3,606 sessions (median 0.094%, max 3.37%) | lowest: stable, self-consistent | none | 1 d | high |
| **D** certified grid + owned session (recommended) | doors agree at every width; residual 1 minute on 662 sessions | none after the closure fix; tail bars appear only where recorded | none — a no-print day stays complete | 2 d | high — the split is additive, A is one constant away |
| **E** per-date calendar | correct by construction, incl. half days | low | blocked on evidence this checkout lacks | 5 d + blocked | low |

## 5. Recommendation

**Choose D.** It is the smallest rule that makes the two doors tell the same story about the same bar at every width, and it is the only option that does all three of: keeps the 115 360-shape days and every recent day qualified (so no backtest loses its last quarter), makes the intraday pieces add up to the daily whole (removing the 10.6% volume discrepancy that today would surface as a VWAP or turnover feature that cannot be reproduced from the same door at a finer width), and stops the daily bar from mutating under a strategy that already saw it (186 sessions). It also keeps the distinction the code already states in prose but does not implement — that 15:14 is what the *vendor serves*, which is a fetch fact, while 15:30 is what the *market traded*, which is a data fact (`market_provider.py:102-108` versus `parquet_storage.py:315-325`) — and it costs two days with no new component and no rewrite.

**Runner up: C.** If the decider wants one number to be right rather than two doors to agree — the daily close as the vendor serves it, fully stable, zero availability risk, one day of work — C is defensible and honest, and it is far more defensible than A. Its price is that the backtest's daily close stops matching the chart's for 94% of sessions, which is the specific defect the 15a correction was written to end (`ledger:483-497`, §15a), so it should be chosen only with a written statement that the daily bar is a *served* bar, not the exchange close.

**What would change my mind:** dated evidence that the venue's official close is the 15:30 print and that a daily bar must reconcile to it for PnL and contract-note purposes (T05-class evidence, `blueprint:853-861`). That pushes to B-on-the-historical-window or to E, and it also makes D's "cut ownership at 15:29" sub-variant wrong for 186 sessions. The weaker version of the same argument — that 15:15–15:29 is vendor carry-forward and should be dropped — does **not** hold against the lake: 3,024 of the 3,484 tailed sessions have every tail minute traded, carrying a median 8.65% and up to 76.5% of the day's volume (E3).

## 6. What this decision unblocks, and what still waits

**Proceeds on this decision alone** (the coverage half of T06, `blueprint:863-871`): the `bucket_slots`/`bucket_close`/`_qualified_candles` rule change and `COMPLETION_POLICY` bump; the four new parity tests named in option D, all of which run on the two recorded fixtures already in the tree; the per-member coverage report over partitions resolved from requested dates rather than current-relative directories (the new `market_data/src/tradex_market_data/coverage.py` the card names); the `test_the_minute_view_stops_at_the_served_ceiling` inversion, which is the visible marker `ledger:388` and `test_market_window_loader.py:656-661` asked for; and the T08 dependency on the same contract (`blueprint:885`). Roughly two days of the card's three.

**Still waits, and approving this memo does not start it:** the calendar half of T06. Lifting the `W1` refusal (`window_loader.py:371-376`) and distinguishing a venue short session from a hole requires a dated session calendar and dated evidence for it. T06 as a card depends on T05 (`blueprint:865`, and the dependency edges at `:1190-1194` plus the schedule table row for T06 at `:1255`), and T05 is blocked in this checkout: there is no dated historical index membership and no corporate-action evidence here (`ledger:167` "There is no historical dated membership", and `ledger:172`, which names exactly that evidence as the blocker for T05 and T06; the only calendar present is six hardcoded 2026 dates at `market_calendar.py:54-65`, which already disagrees with the lake at 2026-03-03). Concretely: **do not promise 2026-10-22 (196 bars, market-wide) or a Diwali half day as part of this decision.** Those days stay refused under A through D and only E can adjudicate them. The T08 admission-shortcut removal (`blueprint:871`) inherits the same limit and should be scoped against the coverage half only.

**Decision:** ____ (option letter, date, by whom)
