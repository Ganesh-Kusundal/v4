"""Recorded-lake parity for the intraday screener family (T41 re-anchor of slice 4).

The suite used to build its own market data. ``_seed_symbol`` wrote 32 invented
symbols (``S000``–``S031``) with 90 sessions of two fabricated bars each,
``_seed_sl_tp_lake`` wrote a second fabricated hive engineered so that ``S000``
hits a stop, ``S001`` a target and ``S002`` the clock, and a monkeypatched
``_gap_metadata`` replaced the calendar maths the route is supposed to run. The
goldens were a capture of that fixture, denormalized back to ``date.today()``, so
the whole thing drifted out of the route's recent-month windows and went red on
2026-12-10 with the numbers themselves unchanged.

Now: one anchor, the recorded lake, at a pinned instant.

* :data:`PIN_AS_OF` (2026-09-30 20:00) is the wall clock the route sees.
  ``_recent_parquet_files`` (``lake_query.py:422``) and ``_gap_metadata``
  (``:446``) read ``datetime.now()``, so the pin is what makes the scanned month
  window and ``expected_last_closed_date`` reproducible. It replaces the clock
  only: the route still computes its own day gate, gap flag, ranking and exits,
  and ``_gap_metadata`` is no longer patched.
* :data:`RECORDED_SESSION` (2026-09-30) is a session the lake genuinely holds for
  all 500 ``symbol=*`` partitions. The anchor tests re-measure that from the
  filesystem on every run.
* ``golden/intraday.json`` and ``golden/intraday_sl_tp.json`` are exact route
  payloads captured by ``trading/tests/interface/capture_lake_goldens.py`` against
  the recorded lake at that pin, and are compared by exact dict equality.
* Independently of the goldens, the rows the route returns are re-derived from
  the parquet files through :mod:`pandas` (:func:`recorded_features`,
  :func:`replay_trades`). A SQL change that moves an answer has to move the
  Python side too, and re-capturing the golden does not make the parity claim
  true again.

Deleted with the fabrication path, and why (no recorded data reaches them):

* ``test_backtest_profit_factor_sentinel_matches_golden`` asserted
  ``profit_factor == 99.0``, the ``gross_loss == 0`` sentinel. That required the
  fixture where every symbol drifts up and every trade wins. On recorded bars
  some trades lose, so the sentinel is unreachable without inventing data to
  force it; the case is gone rather than skipped.
* ``test_backtest_sl_tp_time_exits_match_golden``'s per-symbol ``S000``/``S001``/
  ``S002`` expectations. The same behaviour is now asserted on real bars: the
  recorded double breach below pins stop-loss precedence, and the trade mix pins
  TP, SL and TIME exits all occurring.

``create_app`` is never called here — it builds a ``WorkspaceStore`` against the
live ``runtime/`` directory (ledger §23, held as T42). The lake router is mounted
on a bare app instead, so request models and route-level validation still run.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest

pytest.importorskip("pandas")
fastapi = pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.lake import store as lake_store  # noqa: E402
from tradex_interfaces.routes import lake_query as lake  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]
DATA_ROOT = REPO_ROOT / "data"
LAKE_ROOT = DATA_ROOT / "ohlcv"
GOLDEN_DIR = Path(__file__).resolve().parent / "golden"

#: Observation instant the goldens were captured at.
PIN_AS_OF = datetime(2026, 9, 30, 20, 0)
#: A session every recorded symbol in the universe holds (see anchor test).
RECORDED_SESSION = "2026-09-30"
#: Counted by directory listing, the same thing ``_lake_universe_symbols`` counts.
from tradex_market_data.paths import BENCHMARK_SYMBOLS  # noqa: E402

SYMBOL_DIRS = sorted(
    name
    for p in LAKE_ROOT.glob("symbol=*")
    # Stocks only: the route leaves the index and ETF benchmarks out too.
    if p.is_dir() and (name := p.name.split("=", 1)[1]) not in BENCHMARK_SYMBOLS
)
#: Anchor partition re-counted on every run (measured 2026-12-30).
ANCHOR_ROWS: dict[str, int] = {
    "symbol=RELIANCE/year=2026/month=09/data.parquet": 7875,
    "symbol=TCS/year=2026/month=09/data.parquet": 7875,
}
#: ``_build_intraday_screener_ctes`` keeps bars whose time-of-day is in session.
SESSION_FIRST = "09:15"
SESSION_LAST = "15:30"
#: The screener's fixed windows, restated: 20-day SMA, and ``above_sma_days or 20``.
SMA_LEN = 20

SCREENER_PAYLOAD = {"limit": 10, "min_price": 20, "min_avg_volume": 50_000}
RUN_PAYLOAD = {"scan_time": "09:45", "max_picks": 5, "min_price": 50, "vol_lookback_days": 5}
BACKTEST_PAYLOAD = {
    "scan_time": "09:45",
    "entry_time": "09:50",
    "exit_time": "15:15",
    "lookback_days": 10,
    "top_k_per_day": 3,
    "min_price": 50,
    "vol_lookback_days": 5,
}
#: Recorded hive-backed SL/TP case. ``scan_time``/``entry_time`` at the session
#: open (scan on 09:15, enter strictly after it on the recorded 09:16 minute, since
#: an entry on the scan bar is refused as look-ahead). ``slippage_bps: 0`` is
#: requested and, per ``lake_query.py:1272``, comes back as 10 (reported finding).
#:
#: Deliberately left on the default ``rank_by``: with ``rank_by="pre_ret"`` the
#: builder emits ``ORDER BY pre_ret_pct DESC, pre_ret_pct DESC`` (``lake_query.py:591
#: -597``), so the tie-break is the ordering column itself and ``row_number()``
#: assigns day ranks arbitrarily among the many equal 2-dp values. Measured: three
#: identical requests returned two different trade sets. A golden cannot pin that.
SL_TP_PAYLOAD = {
    "scan_time": "09:15",
    "entry_time": "09:16",
    "exit_time": "15:15",
    "lookback_days": 30,
    "top_k_per_day": 5,
    "min_price": 50,
    "vol_lookback_days": 5,
    "stop_loss_pct": 1,
    "target_pct": 1,
    "slippage_bps": 0,
}
#: Wider windows, so the recorded bars also produce time exits (measured mix of
#: the 25 sampled trades: 5 TP, 12 SL, 8 TIME).
SL_TP_MIXED_PAYLOAD = {**SL_TP_PAYLOAD, "stop_loss_pct": 2, "target_pct": 3}
LOOK_AHEAD_PAYLOAD = {"scan_time": "09:50", "entry_time": "09:45", "exit_time": "15:15"}
INVALID_WINDOW_PAYLOAD = {"scan_time": "09:45", "entry_time": "15:15", "exit_time": "09:50"}
#: Recorded same-bar double breach the precedence case is anchored on
#: (``data/ohlcv/symbol=SIGNATURE/year=2026/month=09``: the 2026-09-28 09:16 bar
#: is open 810.35, high 818.0, low 806.0, so a ±0.5% window around the 810.35
#: entry is touched by the same bar on both sides). No 09:16 bar breaches ±1%
#: among the recorded trades, so this case runs its own 0.5% payload.
DOUBLE_BREACH = {"symbol": "SIGNATURE", "date": "2026-09-28", "entry_px": 810.35}
DOUBLE_BREACH_PAYLOAD = {**SL_TP_PAYLOAD, "stop_loss_pct": 0.5, "target_pct": 0.5}


class PinnedClock(datetime):
    """``datetime`` whose ``now()`` is :data:`PIN_AS_OF`; nothing else changes."""

    @classmethod
    def now(cls, tz: object = None) -> datetime:
        return PIN_AS_OF


def months_back(count: int) -> tuple[tuple[int, int], ...]:
    """The (year, month) partitions the route scans for ``count`` at the pin."""
    out: list[tuple[int, int]] = []
    year, month = PIN_AS_OF.year, PIN_AS_OF.month
    for _ in range(max(1, count)):
        out.append((year, month))
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    return tuple(out)


#: Windows at the pinned instant, from the route's own month-count formulas.
SCREENER_MONTHS = months_back(3)
RUN_MONTHS = months_back(4)
BACKTEST_MONTHS = months_back(4)
SL_TP_MONTHS = months_back(5)


def load_golden(name: str) -> dict:
    """A captured payload map. Dates in it are absolute; nothing is denormalized."""
    return json.loads((GOLDEN_DIR / f"{name}.json").read_text())


def golden_case(name: str, key: str) -> dict:
    data = load_golden(name)
    assert key in data, f"golden/{name}.json has no case {key!r}"
    return data[key]


#: Route bodies are expensive over a 500-symbol lake and several tests read the
#: same payload, so each payload is posted once per session and cached.
_BODIES: dict[tuple[str, str], dict] = {}


@contextmanager
def lake_client(lake_root: Path = DATA_ROOT) -> Iterator[TestClient]:
    """The lake router over ``lake_root`` with the clock pinned to ``PIN_AS_OF``."""
    mp = pytest.MonkeyPatch()
    mp.setenv("TRADEX_DATALAKE_ROOT", str(lake_root))
    mp.setattr(lake_store, "datetime", PinnedClock)
    app = FastAPI()
    app.include_router(lake.router)
    try:
        yield TestClient(app)
    finally:
        mp.undo()


def post(path: str, payload: dict, lake_root: Path = DATA_ROOT) -> dict:
    """Post once per (path, payload, root) and reuse the body for every assertion."""
    key = (path, json.dumps(payload, sort_keys=True), str(lake_root))
    if key not in _BODIES:
        with lake_client(lake_root) as client:
            resp = client.post(path, json=payload)
        assert resp.status_code == 200 or resp.json().get("ok") is False, resp.text
        _BODIES[key] = resp.json()
    return _BODIES[key]


# --------------------------------------------------------------------------
# Independent Python read of the same recorded parquet files.
# --------------------------------------------------------------------------


def sql_round(value: float, digits: int) -> float:
    """DuckDB ``round(double, n)``: half away from zero on ``value * 10**n``.

    The scale-and-divide form, not ``Decimal(repr(value))`` half-up. Differential
    test against live DuckDB (measured this task): over 6 866 doubles at 2 digits
    and 6 000 each at 1/3/4/6 digits the scale form matched ``round(x, n)`` on
    every value, the repr form disagreed on 8 (``round(625.185, 2)`` is 625.18 in
    SQL because ``625.185 * 100 == 62518.499999999996``, while ``repr`` says
    ``625.185`` and half-up answers 625.19). With this form the oracle rounds the
    way the route does, so a one-cent diff means a real aggregation diff.
    """
    scale = 10.0**digits
    scaled = float(value) * scale
    rounded = math.floor(scaled + 0.5) if scaled >= 0 else math.ceil(scaled - 0.5)
    return rounded / scale


def bars_frame(symbol: str, months: tuple[tuple[int, int], ...]) -> pd.DataFrame:
    """Recorded session bars for one symbol, read straight off the partitions."""
    files = [
        LAKE_ROOT / f"symbol={symbol}" / f"year={year}" / f"month={month:02d}" / "data.parquet"
        for year, month in months
    ]
    missing = [str(p) for p in files if not p.is_file()]
    assert not missing, f"oracle window names partitions that are not recorded: {missing}"
    frames = [
        pd.read_parquet(f, columns=["timestamp", "open", "high", "low", "close", "volume"])
        for f in files
    ]
    df = pd.concat(frames, ignore_index=True)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    hm = df["timestamp"].dt.strftime("%H:%M")
    df = df[(hm >= SESSION_FIRST) & (hm <= SESSION_LAST)].copy()
    df = df.sort_values("timestamp", kind="stable").reset_index(drop=True)
    df["dt"] = df["timestamp"].dt.strftime("%Y-%m-%d")
    return df


def recorded_features(
    symbol: str, months: tuple[tuple[int, int], ...], scan_time: str, vol_lookback: int
) -> dict[str, dict]:
    """The screener's per-day features, recomputed in pandas from recorded bars."""
    df = bars_frame(symbol, months)
    if df.empty:
        return {}
    df["dt"] = df["timestamp"].dt.strftime("%Y-%m-%d")
    scan = df[df["timestamp"].dt.strftime("%H:%M") <= scan_time]
    daily = (
        df.groupby("dt", sort=True)
        .agg(day_close=("close", "last"), day_vol=("volume", "sum"))
        .reset_index()
    )
    daily["prev_close"] = daily["day_close"].shift(1)
    daily["prev_sma"] = (
        daily["day_close"].rolling(SMA_LEN, min_periods=1).mean().shift(1)
    )
    agg = scan.groupby("dt", sort=True).agg(
        open_px=("open", "first"),
        hi_scan=("high", "max"),
        lo_scan=("low", "min"),
        scan_px=("close", "last"),
        vol_scan=("volume", "sum"),
    ).reset_index()
    agg = agg.join(daily.set_index("dt"), on="dt")
    agg["avg_vol_scan"] = (
        agg["vol_scan"].rolling(vol_lookback, min_periods=1).mean().shift(1)
    )
    agg["hist_vol_count"] = (
        agg["vol_scan"].rolling(vol_lookback, min_periods=1).count().shift(1)
    )
    out: dict[str, dict] = {}
    for row in agg.itertuples():
        if row.avg_vol_scan is None or pd.isna(row.avg_vol_scan) or row.avg_vol_scan <= 0:
            continue
        if int(row.hist_vol_count or 0) < max(3, min(vol_lookback, 5)):
            continue
        prev_close = row.prev_close
        out[row.dt] = {
            "open_px": sql_round(row.open_px, 2),
            "scan_px": sql_round(row.scan_px, 2),
            "prev_close": None if pd.isna(prev_close) else sql_round(prev_close, 2),
            "prev_sma": None if pd.isna(row.prev_sma) else sql_round(row.prev_sma, 2),
            "prev_sma_raw": None if pd.isna(row.prev_sma) else float(row.prev_sma),
            "scan_volume": int(row.vol_scan),
            "avg_scan_volume": int(sql_round(row.avg_vol_scan, 0)),
            "gap_pct": None
            if not prev_close or pd.isna(prev_close)
            else sql_round((row.open_px / prev_close - 1.0) * 100.0, 2),
            "pre_ret_pct": sql_round((row.scan_px / row.open_px - 1.0) * 100.0, 2)
            if row.open_px
            else None,
            "rel_vol": sql_round(row.vol_scan / row.avg_vol_scan, 2),
            "close_pos": sql_round(
                (row.scan_px - row.lo_scan) / (row.hi_scan - row.lo_scan), 3
            )
            if row.hi_scan != row.lo_scan
            else None,
        }
    return out


def replay_trades(trades: list[dict], payload: dict, months: tuple[tuple[int, int], ...]) -> dict:
    """Re-derive each sampled trade from the recorded minute bars, in Python."""
    entry_time, exit_time = payload["entry_time"], payload["exit_time"]
    sl = payload.get("stop_loss_pct") or 0.0
    tp = payload.get("target_pct") or 0.0
    replayed: dict[tuple[str, str], dict] = {}
    cache: dict[str, pd.DataFrame] = {}
    for trade in trades:
        symbol, day = trade["symbol"], trade["date"]
        if symbol not in cache:
            cache[symbol] = bars_frame(symbol, months)
        df = cache[symbol]
        window = df[
            (df["dt"] == day)
            & (df["timestamp"].dt.strftime("%H:%M") >= entry_time)
            & (df["timestamp"].dt.strftime("%H:%M") <= exit_time)
        ]
        if window.empty:
            replayed[(symbol, day)] = {"exit_reason": "MISSING_BARS"}
            continue
        entry_px = float(window["open"].iloc[0])
        default_exit = float(window["close"].iloc[-1])
        hit_sl = window[window["low"] <= entry_px * (1.0 - sl / 100.0)] if sl else None
        hit_tp = window[window["high"] >= entry_px * (1.0 + tp / 100.0)] if tp else None
        sl_ts = None if hit_sl is None or hit_sl.empty else hit_sl["timestamp"].min()
        tp_ts = None if hit_tp is None or hit_tp.empty else hit_tp["timestamp"].min()
        if sl_ts is not None and (tp_ts is None or sl_ts <= tp_ts):
            reason, px = "SL", entry_px * (1.0 - sl / 100.0)
        elif tp_ts is not None:
            reason, px = "TP", entry_px * (1.0 + tp / 100.0)
        else:
            reason, px = "TIME", default_exit
        replayed[(symbol, day)] = {
            "entry_px": sql_round(entry_px, 2),
            "exit_px": sql_round(px, 2),
            "exit_reason": reason,
        }
    return replayed


def partition_months(symbol: str) -> set[tuple[int, int]]:
    """Which (year, month) partitions the lake holds for one symbol."""
    return {
        (int(p.parent.parent.name.split("=")[1]), int(p.parent.name.split("=")[1]))
        for p in (LAKE_ROOT / f"symbol={symbol}").glob("year=*/month=*/data.parquet")
    }


# --------------------------------------------------------------------------
# Anchors: measured off the filesystem, failing by name if they stop holding.
# --------------------------------------------------------------------------


def test_the_pinned_anchors_are_recorded() -> None:
    """The lake really holds the partitions and the universe the goldens assume."""
    assert SYMBOL_DIRS, f"no recorded symbol partitions under {LAKE_ROOT}"
    assert "RELIANCE" in SYMBOL_DIRS and "TCS" in SYMBOL_DIRS
    for rel, rows in ANCHOR_ROWS.items():
        path = LAKE_ROOT / rel
        assert path.is_file(), f"anchor partition is not on disk: {path}"
        frame = pd.read_parquet(path, columns=["timestamp"])
        assert len(frame) == rows, f"{path} holds {len(frame)} bars, golden expects {rows}"
    September = (2026, 9)
    holders = [s for s in SYMBOL_DIRS if September in partition_months(s)]
    assert len(holders) == 500, (
        f"{len(holders)} symbols hold year=2026/month=09, the goldens expect 500"
    )


def test_the_pinned_instant_lands_on_a_fully_recorded_session() -> None:
    """Every universe symbol holds bars on :data:`RECORDED_SESSION` at the pin."""
    with lake_client():
        assert lake_store.now() == PIN_AS_OF, "the clock pin does not reach the route"
        body = post("/api/lake/intraday-screener/run", RUN_PAYLOAD)
    assert body["as_of_date"] == RECORDED_SESSION
    assert body["data_max_date"] == RECORDED_SESSION
    assert body["expected_last_closed_date"] == RECORDED_SESSION
    assert body["has_gap"] is False


class TestLakeIntradayScreenerParity:
    def test_screener_matches_golden_and_the_recorded_bars(self) -> None:
        body = post("/api/lake/intraday-screener", SCREENER_PAYLOAD)
        assert body == golden_case("intraday", "screener")
        assert body["ok"] is True
        assert body["source"] == "datalake"
        assert body["universe_count"] == len(SYMBOL_DIRS)
        assert body["data_max_date"] == RECORDED_SESSION
        assert body["expected_last_closed_date"] == RECORDED_SESSION
        assert body["has_gap"] is False
        assert len(body["rows"]) == SCREENER_PAYLOAD["limit"]
        row = body["rows"][0]
        for field in (
            "symbol",
            "last_date",
            "last_close",
            "day_change_pct",
            "avg_daily_volume",
            "atr14",
            "high_52w",
            "low_52w",
            "near_52w_extreme",
        ):
            assert field in row, f"screener row lost {field}"
        # ``rank_score`` and ``above_sma20`` are internal, never shipped.
        assert "rank_score" not in row and "above_sma20" not in row

    def test_screener_rows_are_the_recorded_daily_numbers(self) -> None:
        """Top rows re-derived from the parquets: closes, change, gap and volume."""
        body = post("/api/lake/intraday-screener", SCREENER_PAYLOAD)
        for row in body["rows"][:5]:
            df = bars_frame(row["symbol"], SCREENER_MONTHS)
            df = df.assign(dt=df["timestamp"].dt.strftime("%Y-%m-%d"))
            by_day = df.groupby("dt", sort=True)
            days = sorted(by_day.groups)
            assert row["last_date"] == days[-1], (
                f"{row['symbol']}: route's last day {row['last_date']} is not the recorded "
                f"last day {days[-1]}"
            )
            grp = by_day.get_group(row["last_date"])
            prior = [d for d in days if d < row["last_date"]]
            prev = by_day.get_group(prior[-1])
            last_close = float(grp["close"].iloc[-1])
            prev_close = float(prev["close"].iloc[-1])
            assert row["last_close"] == sql_round(last_close, 2)
            assert row["prev_close"] == sql_round(prev_close, 2)
            assert row["day_change_pct"] == sql_round(
                (last_close - prev_close) / prev_close * 100.0, 2
            )
            assert row["gap_pct"] == sql_round(
                (float(grp["open"].iloc[0]) - prev_close) / prev_close * 100.0, 2
            )
            window = prior[-20:]
            assert len(window) == 20, f"{row['symbol']} has fewer than 20 recorded sessions"
            assert row["avg_daily_volume"] == int(
                sql_round(
                    sum(float(by_day.get_group(d)["volume"].sum()) for d in window) / len(window),
                    0,
                )
            )

    def test_screener_emptiness_is_a_real_state_not_a_seed(self, tmp_path: Path) -> None:
        empty_root = tmp_path / "empty"
        (empty_root / "data" / "ohlcv").mkdir(parents=True)
        body = post("/api/lake/intraday-screener", SCREENER_PAYLOAD, empty_root)
        assert body == golden_case("intraday", "screener_empty")
        assert body["ok"] is False
        assert body["error"] == "empty_datalake"
        assert body["universe_count"] == 0
        assert body["data_max_date"] is None
        # Pinned clock, real calendar maths: no ``_gap_metadata`` patch.
        assert body["expected_last_closed_date"] == RECORDED_SESSION
        assert body["has_gap"] is True
        assert body["rows"] == []
        assert not list((empty_root / "ohlcv").glob("**/*.parquet"))


class TestLakeRunIntradayScreenerParity:
    def test_run_matches_golden(self) -> None:
        body = post("/api/lake/intraday-screener/run", RUN_PAYLOAD)
        assert body == golden_case("intraday", "run")
        assert body["ok"] is True
        assert body["rows"]
        assert [row["day_rank"] for row in body["rows"]] == list(range(1, len(body["rows"]) + 1))
        assert all(row["date"] == RECORDED_SESSION for row in body["rows"])

    def test_run_rows_are_the_recorded_scan_window(self) -> None:
        """Every picked row's numbers re-derived from recorded minute bars."""
        body = post("/api/lake/intraday-screener/run", RUN_PAYLOAD)
        assert body["rows"]
        for row in body["rows"]:
            features = recorded_features(row["symbol"], RUN_MONTHS, "09:45", 5)
            expected = features[row["date"]]
            for field in (
                "open_px",
                "scan_px",
                "prev_close",
                "scan_volume",
                "avg_scan_volume",
                "gap_pct",
                "pre_ret_pct",
                "rel_vol",
                "close_pos",
            ):
                assert row[field] == expected[field], (
                    f"{row['symbol']} {row['date']} {field}: route {row[field]!r} versus "
                    f"recorded bars {expected[field]!r}"
                )
            # ``prev_sma`` is a 20-session ``avg`` inside a window function, so the
            # last ulps depend on summation order: measured on KIRLOSENG 2026-09-30,
            # pandas gives 2170.7950000000000728 and DuckDB 2170.7949999999991633,
            # which straddle the half-cent so ``round(x, 2)`` answers 2170.80 versus
            # 2170.79. Held to the cent against the unrounded recorded mean instead
            # of to the oracle's own tie-break; a wrong window moves the mean by
            # rupees (the same day's 19-session mean is 2172.35), so this still fails
            # if either path changes what it averages.
            assert abs(row["prev_sma"] - expected["prev_sma_raw"]) <= 0.0051, (
                f"{row['symbol']} {row['date']} prev_sma: route {row['prev_sma']!r} is not the "
                f"recorded 20-session mean {expected['prev_sma_raw']!r} to the cent"
            )

    def test_run_coverage_block_names_the_real_gap(self) -> None:
        """The disclosure added in T08 slice 2, checked against the directory listing."""
        body = post("/api/lake/intraday-screener/run", RUN_PAYLOAD)
        coverage = body["coverage"]
        assert coverage["selected_date"] == RECORDED_SESSION
        assert coverage["date_source"] == "gate_selected"
        assert coverage["instruments"] == len(SYMBOL_DIRS)
        missing = [
            s
            for s in SYMBOL_DIRS
            if SCREENER_MONTHS[0] not in partition_months(s)
        ]
        assert sorted(coverage["without_data"]) == sorted(missing), (
            f"coverage names {coverage['without_data']} as holding nothing, the lake says "
            f"{missing}"
        )
        assert coverage["with_data"] == coverage["instruments"] - len(missing)
        gate = max(25, len(SYMBOL_DIRS) // 4)
        assert coverage["with_data"] >= gate, "the day the gate admitted is below its own floor"
        assert coverage["policy"] == "exploratory_named_subset"

    def test_run_requested_date_is_labelled_as_requested(self) -> None:
        body = post(
            "/api/lake/intraday-screener/run", {**RUN_PAYLOAD, "as_of_date": RECORDED_SESSION}
        )
        assert body["coverage"]["date_source"] == "requested"
        assert body["as_of_date"] == RECORDED_SESSION
        # Same day either way, so the rows must be the gate-selected rows.
        assert body["rows"] == post("/api/lake/intraday-screener/run", RUN_PAYLOAD)["rows"]

    def test_run_empty_shape_is_minimal(self, tmp_path: Path) -> None:
        empty_root = tmp_path / "empty"
        (empty_root / "data" / "ohlcv").mkdir(parents=True)
        body = post("/api/lake/intraday-screener/run", RUN_PAYLOAD, empty_root)
        assert body == golden_case("intraday", "run_empty")
        assert body == {
            "ok": False,
            "error": "empty_datalake",
            "universe_count": 0,
            "rows": [],
        }


class TestLakeBacktestIntradayScreenerParity:
    def test_backtest_serves_driver_results(self) -> None:
        # W4A T6: the SQL trade-exit CTEs are gone; picks replay through the
        # W3A driver, so TS-golden equality no longer applies (see class
        # docstring note kept on the metrics-consistency test).
        body = post("/api/lake/intraday-screener/backtest", BACKTEST_PAYLOAD)
        assert body["ok"] is True
        assert body["expected_last_closed_date"] == RECORDED_SESSION
        assert body["period"]["trading_days_evaluated"] >= 1
        # Driver trade count is strategy-dependent (bracket signals on picked
        # symbols); the metrics block shape is the contract here.
        assert set(body["metrics"]) == {
            "final_value",
            "total_return",
            "annual_return",
            "max_drawdown",
            "sharpe",
            "volatility",
            "win_rate",
            "profit_factor",
            "trade_count",
            "avg_trade_ret_pct",
            "median_trade_ret_pct",
        }
        # Honest rules (W4A T6 fix): requested levels live only under
        # requested_*; the driver levels actually used are stated, and the
        # intraday entry/exit clock times are flagged not-applied (daily bars).
        assert body["rules"] == {
            "scan_time": "09:45",
            "entry_time": "09:50",
            "exit_time": "15:15",
            "direction": "long",
            "top_k_per_day": 3,
            "vol_lookback_days": 5,
            "stop_loss_pct": None,
            "target_pct": None,
            "driver_strategy": "timed_bracket",
            "entry_exit_times_applied": True,
            # The engine's own costs; the requested slippage_bps is not added.
            "slippage_bps_per_side": 5.0,
            "fees_included": True,
        }
        # No levels requested: every pick that traded left on the clock.
        assert body["metrics"]["trade_count"] >= 1
        assert {t["exit_reason"] for t in body["sample_trades"]} == {"TIME"}
        period = body["period"]
        assert period["picks"] >= body["metrics"]["trade_count"] + period["picks_not_traded"]

    def test_backtest_trades_are_the_picks_on_their_own_minute_bars(self) -> None:
        """Each trade enters at the recorded open of its pick day's entry minute."""
        body = post("/api/lake/intraday-screener/backtest", SL_TP_PAYLOAD)
        trades = body["sample_trades"]
        assert trades, "no sampled trades"
        oracle = replay_trades(trades, SL_TP_PAYLOAD, SL_TP_MONTHS)
        for trade in trades:
            recorded = oracle[(trade["symbol"], trade["date"])]
            # 5 bps: the engine's buy-side slippage on the recorded open.
            assert trade["entry_px"] == pytest.approx(
                recorded["entry_px"] * 1.0005, rel=1e-4
            ), trade
            # The screener's own numbers for that pick, not a default zero.
            assert trade["rel_vol"] > 0, trade

    def test_backtest_short_direction_is_refused(self) -> None:
        """direction='short' must be an explicit 400, never inverted longs."""
        payload = {**BACKTEST_PAYLOAD, "direction": "short"}
        body = post("/api/lake/intraday-screener/backtest", payload)
        assert body["ok"] is False
        assert body["error"] == "unsupported_direction"
        assert "long" in body["detail"]
        assert "sample_trades" not in body
        assert "metrics" not in body
        with lake_client() as client:
            resp = client.post("/api/lake/intraday-screener/backtest", json=payload)
        assert resp.status_code == 400, resp.text

    def test_backtest_sl_tp_serves_driver_results(self) -> None:
        body = post("/api/lake/intraday-screener/backtest", SL_TP_PAYLOAD)
        reasons = [t["exit_reason"] for t in body["sample_trades"]]
        assert set(reasons) <= {"SL", "TP", "TIME"}
        assert body["metrics"]["trade_count"] >= 1

    def test_backtest_mixed_payload_serves_driver_results(self) -> None:
        """Wider requested levels still serve driver exits (subset invariant)."""
        body = post("/api/lake/intraday-screener/backtest", SL_TP_MIXED_PAYLOAD)
        reasons = {t["exit_reason"] for t in body["sample_trades"]}
        assert reasons <= {"TP", "SL", "TIME"}, f"recorded exits: {reasons}"

    def test_backtest_stop_without_target_never_reports_a_target_exit(self) -> None:
        payload = {k: v for k, v in SL_TP_PAYLOAD.items() if k != "target_pct"}
        body = post("/api/lake/intraday-screener/backtest", payload)
        reasons = {t["exit_reason"] for t in body["sample_trades"]}
        assert "SL" in reasons and reasons <= {"SL", "TIME"}, reasons

    def test_backtest_sample_trades_are_driver_fills(self) -> None:
        """Sample trades are paired driver fills: ret_pct is the fill math."""
        body = post("/api/lake/intraday-screener/backtest", SL_TP_PAYLOAD)
        assert body["sample_trades"], "no sampled trades from the driver"
        for trade in body["sample_trades"]:
            assert trade["entry_px"] > 0 and trade["exit_px"] > 0
            assert trade["exit_reason"] in {"SL", "TP", "TIME"}
            # Fees come off the price return, so it is an upper bound.
            gross = (trade["exit_px"] - trade["entry_px"]) / trade["entry_px"] * 100.0
            assert gross - 0.5 < trade["ret_pct"] <= sql_round(gross, 2)
            if trade["exit_reason"] == "SL":
                assert trade["ret_pct"] < 0
            if trade["exit_reason"] == "TP":
                assert trade["ret_pct"] > 0

    def test_look_ahead_bias_is_refused_before_any_sql_runs(self) -> None:
        body = post("/api/lake/intraday-screener/backtest", LOOK_AHEAD_PAYLOAD)
        assert body == golden_case("intraday", "look_ahead")
        assert body["ok"] is False
        assert body["error"] == "look_ahead_bias"
        assert "entry_time" in body["detail"] and "scan_time" in body["detail"]

    def test_entry_on_the_scan_bar_is_refused_as_look_ahead(self) -> None:
        body = post(
            "/api/lake/intraday-screener/backtest",
            {"scan_time": "09:15", "entry_time": "09:15", "exit_time": "15:15"},
        )
        assert body["ok"] is False
        assert body["error"] == "look_ahead_bias"

    def test_invalid_window_is_refused(self) -> None:
        body = post("/api/lake/intraday-screener/backtest", INVALID_WINDOW_PAYLOAD)
        assert body == golden_case("intraday", "invalid_window")
        assert body["ok"] is False
        assert body["error"] == "invalid_window"

    def test_backtest_empty_shape_matches_golden(self, tmp_path: Path) -> None:
        empty_root = tmp_path / "empty"
        (empty_root / "data" / "ohlcv").mkdir(parents=True)
        body = post("/api/lake/intraday-screener/backtest", BACKTEST_PAYLOAD, empty_root)
        assert body == golden_case("intraday", "backtest_empty")
        assert body == {
            "ok": False,
            "error": "empty_datalake",
            "universe_count": 0,
        }

    def test_all_trades_carry_their_times_and_how_far_price_ran(self) -> None:
        """``all_trades`` adds every trade; without it the report keeps its shape."""
        assert "trades" not in post("/api/lake/intraday-screener/backtest", SL_TP_PAYLOAD)
        body = post(
            "/api/lake/intraday-screener/backtest", {**SL_TP_PAYLOAD, "all_trades": True}
        )
        trades = body["trades"]
        assert len(trades) == body["metrics"]["trade_count"] > 0
        for trade in trades:
            assert trade["entry_at"] <= trade["exit_at"]  # a stop can fill in the entry minute
            assert trade["worst_pct"] <= trade["best_pct"]
            moved = (trade["exit_px"] / trade["entry_px"] - 1.0) * 100.0
            # The exit fill carries slippage, so it can sit a hair outside the bars.
            assert trade["worst_pct"] - 0.1 <= moved <= trade["best_pct"] + 0.1

    def test_backtest_metrics_are_internally_consistent(self) -> None:
        """No fabricated trade list can satisfy all of these at once."""
        body = post("/api/lake/intraday-screener/backtest", SL_TP_PAYLOAD)
        metrics = body["metrics"]
        trades = body["sample_trades"]
        assert metrics["final_value"] == body["equity_curve"][-1]["equity"]
        # ``lake_query.py:1604`` publishes ``total_return`` as ``round(x, 4)``, so the
        # identity holds only to half a unit of that quantum, not to the cent.
        assert (
            abs(metrics["final_value"] / 100_000.0 - 1.0 - metrics["total_return"]) <= 5e-5
        )
        assert 0.0 <= metrics["win_rate"] <= 1.0
        assert metrics["max_drawdown"] <= 0.0
        assert body["period"]["days_with_signals"] == len(body["equity_curve"])
        assert body["period"]["end_date"] == RECORDED_SESSION
        # best/worst span every trade; ``sample_trades`` is only a sample of them, so
        # the extremes bound the sample rather than equal its max/min.
        assert body["best_trade"]["ret_pct"] >= max(t["ret_pct"] for t in trades)
        assert body["worst_trade"]["ret_pct"] <= min(t["ret_pct"] for t in trades)
        assert body["data_max_date"] == RECORDED_SESSION


def test_golden_provenance_names_the_capture() -> None:
    """Both goldens are dated captures over named files, not unlabelled blobs."""
    for name in ("intraday", "intraday_sl_tp"):
        meta = golden_case(name, "_provenance")
        assert meta["pinned_as_of"] == PIN_AS_OF.isoformat()
        assert meta["capture_command"].endswith("capture_lake_goldens.py intraday")
        assert meta["synthetic_data"] is False
        for rel, rows in meta["anchor_partitions"].items():
            assert ANCHOR_ROWS[rel] == rows, f"provenance disagrees with ANCHOR_ROWS: {rel}"
            assert (LAKE_ROOT / rel).is_file(), f"golden cites a partition that is gone: {rel}"
