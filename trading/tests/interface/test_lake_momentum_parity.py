"""Recorded-lake parity for universe momentum (T41 re-anchor of slice 3).

The fixture this replaced invented the universe. ``_seed_symbol`` wrote one
fabricated bar per session date (``close = base + i * drift``, ``volume = 1000 +
i``) for 60 named symbols plus ``SHORT``/``STALE``/``CHEAP``/``FALL``, 360
calendar-day sessions ending ``date.today()``, and a monkeypatched
``_gap_metadata`` supplied the freshness claim the route is supposed to derive.
The assertions were then about that fixture: ``SHORT not in symbols`` proved a
rule the fixture was built to satisfy, and the golden was a capture of the same
fixture, so the suite went red on 2026-12-10 purely because the calendar moved
the seeded dates out of the route's window.

Now the universe is the lake's stocks: 500 of its 511 ``symbol=*`` partitions of recorded ``1m``
bars. The clock is pinned to :data:`PIN_AS_OF` (2026-09-30 20:00) so
``_gap_metadata`` (``lake_query.py:446``, via ``datetime.now()``) reports a
``expected_last_closed_date`` that does not drift with the run date; the pin
touches the clock and nothing else — the route still scans the lake, still
computes ``data_max_date`` from the recorded ceiling, still derives
``stale_symbols_count`` itself.

Two layers of assertion, so a re-capture cannot paper over a change:

* ``golden/momentum.json`` holds the exact payloads the route returned, compared
  by dict equality.
* :func:`recorded_momentum` re-derives the per-row numbers (SMA20/SMA50, the 21
  day and window returns, ``dist_sma50_pct``, ``momentum_score``, ``ma_regime``)
  from the same parquet files in pandas. The SQL and the Python read have to
  agree, and only one of them is pinned by the golden.

Deleted, with the reason, rather than left silently passing:

* ``test_empty_lake_matches_golden``. Its payload existed only because
  ``_latest_lake_date`` reads the DuckDB ``ohlcv`` view, which raises
  ``IOException: No files found`` on a directory with zero parquet files. The old
  case got past that by *writing* a fabricated ``symbol=OLD`` partition. An
  empty-lake momentum answer cannot be anchored on recorded data without
  inventing a bar, so the case is gone; the underlying unguarded path is
  reported as a finding instead.
* ``assert len(fingerprint) == 64`` and ``_lake_fingerprint`` with it: a sha256
  hexdigest is always 64 characters, so the assertion could not fail.

``create_app`` is not called — it builds a ``WorkspaceStore`` against the live
``runtime/`` directory (ledger §23, held as T42).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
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

#: Observation instant: pins ``_gap_metadata``'s ``datetime.now()`` call.
PIN_AS_OF = datetime(2026, 9, 30, 20, 0)
#: What that pinned instant makes the calendar report as the last closed session.
RECORDED_SESSION = "2026-09-30"
#: Newest recorded bar in the lake, measured 2026-12-13 after the sync that
#: brought all 500 symbols to 2026-12-11. ``_latest_lake_date`` reads it from the
#: data, not from the clock, so it is part of the anchor set — and so every sync
#: that adds a session moves it: re-measure both values here, then re-capture.
RECORDED_CEILING = "2026-12-14"
#: Anchor partitions re-counted on every run (measured off the lake 2026-12-16).
ANCHOR_ROWS: dict[str, int] = {
    "symbol=RELIANCE/year=2026/month=09/data.parquet": 7875,
    "symbol=IGIL/year=2026/month=12/data.parquet": 3750,
}
#: Universe size counted by directory listing, as ``_latest_lake_date`` counts it.
from tradex_market_data.paths import BENCHMARK_SYMBOLS  # noqa: E402

SYMBOL_DIRS = sorted(
    name
    for p in LAKE_ROOT.glob("symbol=*")
    # Stocks only: the route leaves the index and ETF benchmarks out too.
    if p.is_dir() and (name := p.name.split("=", 1)[1]) not in BENCHMARK_SYMBOLS
)

#: The four recorded cases. ``momentum`` is slow (a whole-lake scan per payload),
#: so the bodies are posted once and cached for every assertion that reads them.
STRONG_PAYLOAD = {
    "lookback_days": 63,
    "direction": "strong",
    "limit": 15,
    "min_price": 20,
    "only_above_sma50": False,
}
WEAK_PAYLOAD = {**STRONG_PAYLOAD, "direction": "weak", "limit": 5}
SMA50_PAYLOAD = {**STRONG_PAYLOAD, "only_above_sma50": True}
CLAMP_PAYLOAD = {
    "lookback_days": 9999,
    "direction": "sideways",
    "limit": 9999,
    "min_price": 20,
    "only_above_sma50": False,
}


class PinnedClock(datetime):
    """``datetime`` whose ``now()`` is :data:`PIN_AS_OF`; nothing else changes."""

    @classmethod
    def now(cls, tz: object = None) -> datetime:
        return PIN_AS_OF


def load_golden(name: str = "momentum") -> dict:
    return json.loads((GOLDEN_DIR / f"{name}.json").read_text())


def golden_case(key: str, name: str = "momentum") -> dict:
    data = load_golden(name)
    assert key in data, f"golden/{name}.json has no case {key!r}"
    return data[key]


_BODIES: dict[str, dict] = {}


@contextmanager
def lake_client() -> Iterator[TestClient]:
    """The lake router over the recorded lake with the clock pinned to the anchor."""
    mp = pytest.MonkeyPatch()
    mp.setenv("TRADEX_DATALAKE_ROOT", str(DATA_ROOT))
    mp.setattr(lake_store, "datetime", PinnedClock)
    assert lake_store.now() == PIN_AS_OF
    app = FastAPI()
    app.include_router(lake.router)
    try:
        yield TestClient(app)
    finally:
        mp.undo()


def momentum(payload: dict, cache_key: str) -> dict:
    """POST /api/lake/momentum once per case; a whole-lake scan is not cheap."""
    if cache_key not in _BODIES:
        with lake_client() as client:
            resp = client.post("/api/lake/momentum", json=payload)
        assert resp.status_code == 200, resp.text
        _BODIES[cache_key] = resp.json()
    return _BODIES[cache_key]


def sql_round(value: float, digits: int) -> float:
    """DuckDB ``round(double, n)``: half away from zero on the decimal expansion."""
    quantum = Decimal(1).scaleb(-digits)
    sign = -1 if value < 0 else 1
    magnitude = Decimal(repr(abs(float(value)))).quantize(quantum, rounding=ROUND_HALF_UP)
    return float(sign * magnitude)


def recorded_momentum(symbol: str, lookback: int, max_date: str) -> dict:
    """Re-derive one symbol's momentum row from the recorded parquet files.

    Mirrors the route's window arithmetic: history starts ``max_date`` minus
    ``max(int(lookback * 1.65) + 120, 220)`` calendar days, daily bars are the
    session's first open / last close / summed volume, and the indicator
    windows are ``ROWS BETWEEN n PRECEDING AND CURRENT ROW``.
    """
    cal_days = max(int(lookback * 1.65) + 120, 220)
    end_dt = datetime.fromisoformat(max_date)
    start_dt = end_dt - pd.Timedelta(days=cal_days)
    months = []
    cursor = (start_dt.year, start_dt.month)
    while cursor <= (end_dt.year, end_dt.month):
        months.append(cursor)
        year, month = cursor
        cursor = (year + 1, 1) if month == 12 else (year, month + 1)
    files = [
        LAKE_ROOT / f"symbol={symbol}" / f"year={year}" / f"month={month:02d}" / "data.parquet"
        for year, month in months
    ]
    present = [f for f in files if f.is_file()]
    assert present, f"no recorded partitions for {symbol} in {months}"
    frames = [
        pd.read_parquet(f, columns=["timestamp", "open", "high", "low", "close", "volume"])
        for f in present
    ]
    df = pd.concat(frames, ignore_index=True)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df[(df["timestamp"] >= start_dt) & (df["timestamp"] <= end_dt + pd.Timedelta(days=1))]
    df = df.sort_values("timestamp", kind="stable")
    daily = df.groupby(df["timestamp"].dt.strftime("%Y-%m-%d"), sort=True).agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    )
    sma20 = daily["close"].rolling(20, min_periods=1).mean()
    sma50 = daily["close"].rolling(50, min_periods=1).mean()
    vol5 = daily["volume"].rolling(5, min_periods=1).mean()
    vol20 = daily["volume"].rolling(20, min_periods=1).mean()
    close = float(daily["close"].iloc[-1])
    close_21 = float(daily["close"].iloc[-22]) if len(daily) >= 22 else float("nan")
    close_win = float(daily["close"].iloc[-(lookback + 1)]) if len(daily) >= lookback + 1 else None
    sma50_last = float(sma50.iloc[-1])
    ret_window = (close / close_win - 1.0) * 100.0 if close_win else 0.0
    ret_1m = (close / close_21 - 1.0) * 100.0 if pd.notna(close_21) and close_21 else 0.0
    dist_sma50 = (close / sma50_last - 1.0) * 100.0 if sma50_last else 0.0
    score = 0.50 * ret_window + 0.30 * ret_1m + 0.20 * dist_sma50
    if close > float(sma20.iloc[-1]) > sma50_last:
        regime = "Bullish"
    elif close < float(sma20.iloc[-1]) < sma50_last:
        regime = "Bearish"
    else:
        regime = "Neutral"
    return {
        "last_date": str(daily.index[-1]),
        "last_close": sql_round(close, 2),
        "bar_count": int(len(daily)),
        "sma20": sql_round(float(sma20.iloc[-1]), 2),
        "sma50": sql_round(sma50_last, 2),
        "vol_ratio": sql_round(float(vol5.iloc[-1]) / float(vol20.iloc[-1]), 2)
        if float(vol20.iloc[-1])
        else None,
        "ret_1m_pct": sql_round(ret_1m, 2),
        "ret_window_pct": sql_round(ret_window, 2),
        "dist_sma50_pct": sql_round(dist_sma50, 2),
        "momentum_score": sql_round(score, 2),
        "ma_regime": regime,
        # Unrounded, for the tie rule in the row test: a value sitting on a
        # half-cent (SAILIFE sma20 = 1718.385 exactly, 2026-12-11) rounds either
        # way depending on float summation order, which SQL and pandas do not share.
        "_raw": {
            "last_close": close,
            "sma20": float(sma20.iloc[-1]),
            "sma50": sma50_last,
            "ret_1m_pct": ret_1m,
            "ret_window_pct": ret_window,
            "dist_sma50_pct": dist_sma50,
            "momentum_score": score,
        },
    }


# --------------------------------------------------------------------------
# Anchors.
# --------------------------------------------------------------------------


def test_the_pinned_anchors_are_recorded() -> None:
    """The universe and the ceiling the goldens depend on are real files."""
    assert len(SYMBOL_DIRS) == 500, f"the lake holds {len(SYMBOL_DIRS)} stock directories"
    for rel, rows in ANCHOR_ROWS.items():
        path = LAKE_ROOT / rel
        assert path.is_file(), f"anchor partition is not on disk: {path}"
        frame = pd.read_parquet(path, columns=["timestamp"])
        assert len(frame) == rows, f"{path} holds {len(frame)} bars, golden expects {rows}"
    ceiling = LAKE_ROOT / "symbol=IGIL/year=2026/month=12/data.parquet"
    frame = pd.read_parquet(ceiling, columns=["timestamp"])
    assert frame["timestamp"].max().strftime("%Y-%m-%d") == RECORDED_CEILING, (
        f"the recorded ceiling moved off {RECORDED_CEILING}; data_max_date in the golden "
        "tracks the newest bar in the lake, not the pinned clock"
    )


def test_the_pinned_instant_fixes_the_freshness_claim() -> None:
    """Without the pin ``expected_last_closed_date`` would be the run date."""
    body = momentum(STRONG_PAYLOAD, "strong")
    assert body["expected_last_closed_date"] == RECORDED_SESSION
    assert body["data_max_date"] == RECORDED_CEILING
    # Nothing in the lake is older than the pinned session, so no symbol is stale.
    assert body["stale_symbols_count"] == 0
    assert body["has_gap"] is False


class TestLakeMomentumParity:
    def test_default_strong_matches_golden_exactly(self) -> None:
        body = momentum(STRONG_PAYLOAD, "strong")
        assert body == golden_case("strong")
        assert body["ok"] is True
        assert body["source"] == "datalake"
        assert body["direction"] == "strong"
        assert body["lookback_days"] == 63
        assert body["universe_count"] == len(SYMBOL_DIRS)
        assert body["evaluated_symbols"] >= 400
        assert body["rows"]
        assert [row["momentum_score"] for row in body["rows"]] == sorted(
            (row["momentum_score"] for row in body["rows"]), reverse=True
        )

    def test_strong_rows_are_the_recorded_daily_numbers(self) -> None:
        """Every field of the top rows re-derived from the parquets in pandas."""
        body = momentum(STRONG_PAYLOAD, "strong")
        for row in body["rows"][:5]:
            expected = recorded_momentum(
                row["symbol"], body["lookback_days"], body["data_max_date"]
            )
            assert expected["bar_count"] >= 64, (
                f"{row['symbol']}: the recorded window holds {expected['bar_count']} sessions, "
                "below the route's bar_count floor"
            )
            for field in (
                "last_date",
                "last_close",
                "sma20",
                "sma50",
                "vol_ratio",
                "ret_1m_pct",
                "ret_window_pct",
                "dist_sma50_pct",
                "momentum_score",
                "ma_regime",
            ):
                raw = expected["_raw"].get(field)
                # Equal, or a valid rounding of the same unrounded number: within
                # half a unit plus float noise. A real disagreement still fails.
                assert row[field] == expected[field] or (
                    raw is not None and abs(row[field] - raw) <= 0.005 + 1e-6
                ), (
                    f"{row['symbol']} {field}: route {row[field]!r} versus recorded bars "
                    f"{expected[field]!r}"
                )

    def test_weak_direction_matches_golden(self) -> None:
        body = momentum(WEAK_PAYLOAD, "weak")
        assert body == golden_case("weak")
        assert body["direction"] == "weak"
        assert body["rows"]
        assert [row["momentum_score"] for row in body["rows"]] == sorted(
            row["momentum_score"] for row in body["rows"]
        )
        assert body["rows"][0]["momentum_score"] < 0

    def test_only_above_sma50_matches_golden_and_is_not_vacuous(self) -> None:
        """The filter is proven to exclude someone the unfiltered list kept."""
        strong = momentum(STRONG_PAYLOAD, "strong")
        sma50 = momentum(SMA50_PAYLOAD, "sma50")
        weak = momentum(WEAK_PAYLOAD, "weak")
        assert sma50 == golden_case("sma50")
        assert sma50["rows"]
        assert all(row["dist_sma50_pct"] > 0 for row in sma50["rows"])
        below_sma50 = [row["symbol"] for row in weak["rows"] if row["dist_sma50_pct"] < 0]
        assert below_sma50, "no recorded name is below its SMA50, so the filter proves nothing"
        sma50_symbols = {row["symbol"] for row in sma50["rows"]}
        assert not set(below_sma50) & sma50_symbols, (
            f"only_above_sma50 kept names below their SMA50: {sorted(below_sma50)}"
        )
        dropped = [row["symbol"] for row in strong["rows"] if row["dist_sma50_pct"] <= 0]
        assert not set(dropped) & sma50_symbols

    def test_identical_calls_return_identical_bodies(self) -> None:
        """D-E: a ``LIMIT`` landing on a tie must not pick by physical row order.

        ``momentum_score`` is rounded to 2 decimals, so two names can tie at the
        last kept position. Before the tie-break, two identical calls over
        byte-identical parquets returned different 5th rows (``RRKABEL`` and
        ``KIRLOSENG``, both at ``-28.36``) — the reference scenario asks for a
        **stable** top list, so a coin flip is not acceptable.
        """
        with lake_client() as client:
            first = client.post("/api/lake/momentum", json=WEAK_PAYLOAD).json()
            second = client.post("/api/lake/momentum", json=WEAK_PAYLOAD).json()
        assert first == second
        assert [row["symbol"] for row in first["rows"]] == [
            row["symbol"] for row in golden_case("weak")["rows"]
        ]

    def test_tied_scores_are_ordered_by_symbol(self) -> None:
        """Inside a tie group the order is the sort key, not the engine's."""
        body = momentum(CLAMP_PAYLOAD, "clamps")
        groups: dict[float, list[str]] = {}
        for row in body["rows"]:
            groups.setdefault(row["momentum_score"], []).append(row["symbol"])
        tied = {score: names for score, names in groups.items() if len(names) > 1}
        if not tied:
            # Real data: the 2026-12-16 capture has no two equal scores in the
            # clamped top 50. Skipped, not passed, so the gap stays visible.
            pytest.skip("no tie group in the clamped list, so this would prove nothing")
        for score, names in tied.items():
            assert names == sorted(names), f"tie at {score} is not in symbol order: {names}"

    def test_route_clamps_match_golden(self) -> None:
        body = momentum(CLAMP_PAYLOAD, "clamps")
        assert body == golden_case("clamps")
        assert body["lookback_days"] == 252  # route clamp: max(10, min(252, 9999))
        assert body["direction"] == "strong"  # unknown direction falls back to strong
        assert len(body["rows"]) == 50  # route clamp: max(1, min(50, 9999))
        assert body["rows"]

    def test_golden_provenance_names_the_capture(self) -> None:
        """The golden is a dated capture over named files, not an unlabelled blob."""
        meta = golden_case("_provenance")
        assert meta["pinned_as_of"] == PIN_AS_OF.isoformat()
        assert meta["capture_command"].endswith("capture_lake_goldens.py momentum")
        assert meta["synthetic_data"] is False
        assert meta["recorded_ceiling"] == RECORDED_CEILING
        for rel, rows in meta["anchor_partitions"].items():
            assert ANCHOR_ROWS[rel] == rows, f"provenance disagrees with ANCHOR_ROWS: {rel}"
            assert (LAKE_ROOT / rel).is_file(), f"golden cites a partition that is gone: {rel}"
