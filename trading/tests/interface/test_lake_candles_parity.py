"""Recorded-lake parity for the candle route: DuckDB SQL versus a Python read.

T41 re-anchor. This suite used to fabricate its own market data: ``_seed_symbol``
wrote four invented stamps a day (``close = base + d * drift``), Saturdays and
Sundays included, into a temporary hive anchored on ``date.today()``, and the
test compared that fabrication to ``golden/candles.json`` — a capture of the same
fabrication taken on one particular Tuesday. It was red by clock, not by
behaviour, and it carried the vacuous ``assert len(fingerprint) == 64`` (every
sha256 hexdigest is 64 characters, so it cannot fail). All of that is gone.

What the file asserts now, with nothing invented:

* Every bar the route returns is read from
  ``data/ohlcv/symbol=X/year=Y/month=M/data.parquet``. The dates are literals
  verified against those partitions (:data:`ANCHOR_ROWS` is re-counted on every
  run, so a lake that ages out of the anchor fails by naming the file instead of
  showing a diff of shifted days).
* The wall clock is pinned to :data:`PIN_AS_OF`. ``_recent_parquet_files``
  (``lake_query.py:422``) and ``_gap_metadata`` (``:446``) call
  ``datetime.now()``, so without a pin the scanned month window moves with the
  calendar and the goldens expire overnight. The pin replaces the *clock* only:
  the route still computes its own window, clamps and buckets.
* Parity is two-sided. ``golden/candles.json`` pins the exact payload the route
  returned at the pin, and separately the SQL output is compared bar for bar
  against an independent Python read of the same parquet files with plain
  aggregation. Re-capturing the golden cannot hide a SQL change, because the
  Python side would then disagree.

Nothing here calls ``create_app``: it builds a ``WorkspaceStore`` against the
live ``runtime/`` directory (ledger §23, held as T42) and none of that is under
test. The lake router is mounted on a bare app instead, so request models and
route-level clamps are still exercised.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

pytest.importorskip("pandas")
fastapi = pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.auth.deps import require_auth  # noqa: E402
from tradex_interfaces.routes import lake_query as lake  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]
DATA_ROOT = REPO_ROOT / "data"
LAKE_ROOT = DATA_ROOT / "ohlcv"
GOLDEN_NAME = "candles"

#: Observation instant the goldens were captured at (see module docstring).
PIN_AS_OF = datetime(2026, 9, 30, 20, 0)
#: Last recorded session inside the months the pinned instant scans.
RECORDED_SESSION = "2026-09-30"
#: The candle cases are anchored on TCS, whose recorded months back the window.
SYMBOL = "TCS"
#: Bar counts of the anchor partitions, measured off the lake on 2026-12-10.
ANCHOR_ROWS: dict[str, int] = {
    "symbol=TCS/year=2026/month=07/data.parquet": 8648,
    "symbol=TCS/year=2026/month=08/data.parquet": 7876,
    "symbol=TCS/year=2026/month=09/data.parquet": 7785,
}
#: The route's bucket origin and session window, restated here independently.
ORIGIN = pd.Timestamp("1970-01-01 09:15:00")
SESSION_FIRST = "09:15"
SESSION_LAST = "15:30"
BUCKET_MINUTES = {"1m": 1, "5m": 5, "15m": 15}
#: Absent or rejected names: no ``symbol=*`` directory backs any of these.
UNAVAILABLE_PAYLOADS: list[dict] = [
    {"symbol": "bad symbol!", "days": 5, "interval": "5m"},
    {"symbol": "", "days": 5, "interval": "1d"},
    {"symbol": "NSE:NOPE", "days": 5, "interval": "15m"},
    {"symbol": "IDX:ZZZZ", "days": 5, "interval": "1d"},
]


class PinnedClock(datetime):
    """``datetime`` whose ``now()`` is :data:`PIN_AS_OF`.

    Subclassing leaves every other use of the name intact (``fromisoformat``,
    arithmetic, comparisons); only the wall clock is pinned.
    """

    @classmethod
    def now(cls, tz: object = None) -> datetime:
        return PIN_AS_OF


def partition(symbol: str, year: int, month: int) -> Path:
    """The recorded hive partition for one symbol-month."""
    return LAKE_ROOT / f"symbol={symbol}" / f"year={year}" / f"month={month:02d}" / "data.parquet"


def months_back(count: int) -> tuple[tuple[int, int], ...]:
    """The (year, month) partitions the route scans for ``count``, walking back from
    the *pinned* instant — the same walk ``_recent_parquet_files`` does from the clock.
    """
    out: list[tuple[int, int]] = []
    year, month = PIN_AS_OF.year, PIN_AS_OF.month
    for _ in range(max(1, count)):
        out.append((year, month))
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    return tuple(out)


def golden() -> dict:
    return json.loads(
        (Path(__file__).resolve().parent / "golden" / f"{GOLDEN_NAME}.json").read_text()
    )


def golden_case(key: str) -> dict:
    body = golden()
    assert key in body, f"golden/{GOLDEN_NAME}.json has no case {key!r}"
    return body[key]


@contextmanager
def lake_client(lake_root: Path = DATA_ROOT) -> Iterator[TestClient]:
    """The lake router over ``lake_root`` with the clock pinned to ``PIN_AS_OF``."""
    mp = pytest.MonkeyPatch()
    mp.setenv("TRADEX_DATALAKE_ROOT", str(lake_root))
    mp.setattr(lake, "datetime", PinnedClock)
    app = FastAPI()
    app.dependency_overrides[require_auth] = lambda: None
    app.include_router(lake.router)
    try:
        yield TestClient(app)
    finally:
        mp.undo()


def post_candles(client: TestClient, payload: dict) -> dict:
    resp = client.post("/api/lake/candles", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()


# --------------------------------------------------------------------------
# Independent Python oracle over the same recorded files.
# --------------------------------------------------------------------------


def recorded_bars(symbol: str, months: tuple[tuple[int, int], ...]) -> pd.DataFrame:
    """Bars straight out of the named recorded partitions; the file list is explicit."""
    files = [partition(symbol, year, month) for year, month in months]
    missing = [str(p) for p in files if not p.is_file()]
    assert not missing, f"oracle window names partitions that are not recorded: {missing}"
    frames = [
        pd.read_parquet(f, columns=["timestamp", "open", "high", "low", "close", "volume"])
        for f in files
    ]
    df = pd.concat(frames, ignore_index=True)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    return df.sort_values("timestamp", kind="stable").reset_index(drop=True)


def session_bars(df: pd.DataFrame) -> pd.DataFrame:
    """The 09:15..15:30 filter, spelled the way the route spells it."""
    hm = df["timestamp"].dt.strftime("%H:%M")
    return df[(hm >= SESSION_FIRST) & (hm <= SESSION_LAST)]


def _bar(bucket: pd.Timestamp, grp: pd.DataFrame, time_fmt: str) -> dict:
    return {
        "time": bucket.strftime(time_fmt),
        "open": round(float(grp["open"].iloc[0]), 4),
        "high": round(float(grp["high"].max()), 4),
        "low": round(float(grp["low"].min()), 4),
        "close": round(float(grp["close"].iloc[-1]), 4),
        "volume": round(float(grp["volume"].sum()), 2),
    }


def python_buckets(df: pd.DataFrame, minutes: int, max_bars: int) -> list[dict]:
    """``time_bucket`` from the session-open origin, in pandas."""
    d = session_bars(df)
    if d.empty:
        return []
    step = pd.Timedelta(minutes=minutes)
    d = d.copy()
    d["bucket"] = ORIGIN + ((d["timestamp"] - ORIGIN) // step) * step
    bars = [
        _bar(bucket, grp, "%Y-%m-%d %H:%M")
        for bucket, grp in d.sort_values("timestamp", kind="stable").groupby("bucket", sort=True)
    ]
    return bars[-max_bars:]


def python_daily(df: pd.DataFrame, days: int) -> list[dict]:
    """Per-calendar-date aggregation; the daily route path applies no session filter."""
    if df.empty:
        return []
    d = df.copy()
    d["dt"] = d["timestamp"].dt.normalize()
    bars = [
        _bar(dt, grp, "%Y-%m-%d")
        for dt, grp in d.sort_values("timestamp", kind="stable").groupby("dt", sort=True)
    ]
    return bars[-days:]


# --------------------------------------------------------------------------
# Anchors: the suite is only as honest as the files it names.
# --------------------------------------------------------------------------


def test_the_pinned_anchor_partitions_are_recorded() -> None:
    """``ANCHOR_ROWS`` is a measurement, not a hope.

    Fails naming the partition if the lake stops holding what the goldens were
    captured from — the alternative is a diff of identical OHLC values shifted by
    days, which is exactly how the old suite read.
    """
    for rel, rows in ANCHOR_ROWS.items():
        path = LAKE_ROOT / rel
        assert path.is_file(), f"anchor partition is not on disk: {path}"
        frame = pd.read_parquet(path, columns=["timestamp"])
        assert len(frame) == rows, f"{path} holds {len(frame)} bars, golden expects {rows}"
        assert frame["timestamp"].nunique() == rows, f"{path} has duplicate timestamps"


def test_the_pinned_session_is_recorded_and_the_clock_is_pinned() -> None:
    """``RECORDED_SESSION`` is a real trading day and the pin reaches the route."""
    df = recorded_bars(SYMBOL, ((2026, 9),))
    days = sorted({d.isoformat() for d in df["timestamp"].dt.date})
    assert RECORDED_SESSION == days[-1], f"last recorded September session is {days[-1]}"
    assert len(days) == 21, f"September 2026 holds {len(days)} recorded sessions: {days}"
    with lake_client() as client:
        assert lake.datetime.now() == PIN_AS_OF, "the clock pin does not reach the route"
        body = post_candles(client, {"symbol": SYMBOL, "days": 10, "interval": "1d"})
    assert body["bars"][-1]["time"] == RECORDED_SESSION


class TestLakeCandlesRecordedParity:
    @pytest.mark.parametrize("interval", ["1m", "5m", "15m"])
    def test_intraday_intervals_match_golden_and_the_python_read(self, interval: str) -> None:
        """days=2 over the recorded Aug+Sep partitions: SQL == golden == pandas."""
        minutes = BUCKET_MINUTES[interval]
        # The route's own window for days=2 is months_back=2 → September, August.
        df = recorded_bars(SYMBOL, months_back(2))
        max_bars = min(1500, 2 * (375 // minutes))

        with lake_client() as client:
            body = post_candles(client, {"symbol": "NSE:TCS.NS", "days": 2, "interval": interval})

        assert body == golden_case(f"intraday_{interval}")
        assert body["ok"] is True
        assert body["source"] == "datalake"
        assert body["symbol"] == SYMBOL
        assert body["interval"] == interval
        expected = python_buckets(df, minutes, max_bars)
        assert expected, "the recorded window produced no buckets"
        assert body["bars"] == expected
        assert len(body["bars"]) == max_bars
        # Bucket labels floor from the 09:15 origin, so minutes land on the grid.
        for bar in body["bars"]:
            assert (int(bar["time"][-2:]) - 15) % minutes == 0
        assert body["bars"][-1]["time"].startswith(RECORDED_SESSION)

    def test_one_minute_bars_are_the_recorded_minutes_themselves(self) -> None:
        """A 1-minute bucket is one recorded row: no aggregation can hide behind it."""
        df = recorded_bars(SYMBOL, months_back(2))
        with lake_client() as client:
            body = post_candles(client, {"symbol": SYMBOL, "days": 2, "interval": "1m"})

        rows = session_bars(df).tail(750)
        assert len(body["bars"]) == len(rows) == 750
        for bar, (_, row) in zip(body["bars"], rows.iterrows(), strict=True):
            assert bar["time"] == row["timestamp"].strftime("%Y-%m-%d %H:%M")
            for field in ("open", "high", "low", "close"):
                assert bar[field] == round(float(row[field]), 4)
            assert bar["volume"] == round(float(row["volume"]), 2)

    def test_daily_matches_golden_and_the_python_read(self) -> None:
        df = recorded_bars(SYMBOL, months_back(2))
        with lake_client() as client:
            body = post_candles(client, {"symbol": SYMBOL, "days": 10, "interval": "1d"})

        assert body == golden_case("daily")
        assert body["ok"] is True
        assert body["source"] == "datalake"
        assert body["interval"] == "1d"
        assert body["bars"] == python_daily(df, 10)
        assert len(body["bars"]) == 10
        assert body["bars"][-1]["time"] == RECORDED_SESSION
        assert all(len(bar["time"]) == 10 for bar in body["bars"])

    def test_unknown_interval_is_forced_to_recorded_daily(self) -> None:
        """``1h`` has no bucket entry, so the route answers with recorded daily bars."""
        df = recorded_bars(SYMBOL, months_back(2))
        with lake_client() as client:
            body = post_candles(client, {"symbol": "BSE:TCS.BO", "days": 5, "interval": "1h"})

        assert body == golden_case("forced_daily")
        assert body["symbol"] == SYMBOL
        assert body["interval"] == "1d"
        assert body["source"] == "datalake"
        assert body["bars"] == python_daily(df, 5)

    @pytest.mark.parametrize(
        "payload", UNAVAILABLE_PAYLOADS, ids=["malformed", "blank", "absent_symbol", "absent_index"]
    )
    def test_unreadable_symbols_answer_unavailable(self, payload: dict) -> None:
        """Rejected or absent names against the real lake, nothing seeded."""
        with lake_client() as client:
            body = post_candles(client, payload)

        index = UNAVAILABLE_PAYLOADS.index(payload)
        assert body == golden_case(f"unavailable_{index}")
        assert body["ok"] is True
        assert body["source"] == "unavailable"
        assert body["bars"] == []

    def test_intraday_window_clamp_matches_golden(self) -> None:
        """days=9999 → 30 sessions, capped at the recorded tail of 1500 five-minute bars."""
        df = recorded_bars(SYMBOL, months_back(3))
        uncapped = python_buckets(df, 5, 10**9)
        with lake_client() as client:
            body = post_candles(client, {"symbol": SYMBOL, "days": 9999, "interval": "5m"})

        assert body == golden_case("intraday_clamp")
        assert body["ok"] is True
        assert len(uncapped) >= 1500, (
            "the recorded window holds fewer than 1500 five-minute bars, so this case "
            "no longer exercises the cap"
        )
        assert body["bars"] == uncapped[-1500:]
        assert len(body["bars"]) == 1500

    def test_daily_window_clamp_matches_golden(self) -> None:
        """days=99999 → 500 daily bars over the 30 months the route scans."""
        # days=99999 → days=500 → months_back = min(36, int(500*1.6/28)+2) = 30.
        df = recorded_bars(SYMBOL, months_back(30))
        all_days = python_daily(df, 10**9)
        with lake_client() as client:
            body = post_candles(client, {"symbol": SYMBOL, "days": 99999, "interval": "1d"})

        assert body == golden_case("daily_clamp")
        assert body["ok"] is True
        assert len(all_days) >= 500, "the recorded lake no longer backs the 500-bar clamp"
        assert body["bars"] == all_days[-500:]
        assert len(body["bars"]) == 500

    def test_second_symbol_reads_its_own_recorded_partitions(self) -> None:
        """The same window over a different recorded symbol, not a seeded fixture."""
        df = recorded_bars("RELIANCE", months_back(3))
        with lake_client() as client:
            body = post_candles(client, {"symbol": "RELIANCE", "days": 30, "interval": "15m"})

        assert body["ok"] is True
        assert body["source"] == "datalake"
        expected = python_buckets(df, 15, min(1500, 30 * 25))
        assert body["bars"] == expected
        last_recorded = session_bars(df)["timestamp"].max()
        assert body["bars"][-1]["time"].startswith(last_recorded.strftime("%Y-%m-%d"))

    def test_empty_lake_answers_unavailable(self, tmp_path: Path) -> None:
        """A lake directory with zero partitions — nothing written into it."""
        empty_root = tmp_path / "data"
        (empty_root / "ohlcv").mkdir(parents=True)
        with lake_client(empty_root) as client:
            body = post_candles(client, {"symbol": SYMBOL, "days": 5, "interval": "1m"})

        assert body == golden_case("empty")
        assert body["ok"] is True
        assert body["source"] == "unavailable"
        assert body["bars"] == []
        assert not list((empty_root / "ohlcv").glob("**/*.parquet"))

    def test_golden_provenance_names_the_capture(self) -> None:
        """The golden is a dated capture over named files, not an unlabelled blob."""
        meta = golden_case("_provenance")
        assert meta["pinned_as_of"] == PIN_AS_OF.isoformat()
        assert meta["capture_command"].endswith("capture_lake_goldens.py candles")
        assert meta["synthetic_data"] is False
        for rel, rows in meta["anchor_partitions"].items():
            assert ANCHOR_ROWS[rel] == rows, f"golden provenance disagrees with ANCHOR_ROWS: {rel}"
            assert (LAKE_ROOT / rel).is_file(), f"golden cites a partition that is gone: {rel}"


def test_no_wall_clock_leak_in_the_candle_window() -> None:
    """The pin is load-bearing: at a different instant the window really does move.

    Guards the guard. Without it a future edit that re-reads ``datetime.now()``
    from somewhere else, or a golden that accidentally stops depending on the
    window, would leave the suite quietly clock-dependent again.
    """
    with lake_client() as client:
        pinned = post_candles(client, {"symbol": SYMBOL, "days": 10, "interval": "1d"})
    late = PIN_AS_OF + timedelta(days=120)

    class LateClock(PinnedClock):
        @classmethod
        def now(cls, tz: object = None) -> datetime:
            return late

    mp = pytest.MonkeyPatch()
    mp.setenv("TRADEX_DATALAKE_ROOT", str(DATA_ROOT))
    mp.setattr(lake, "datetime", LateClock)
    try:
        app = FastAPI()
        app.dependency_overrides[require_auth] = lambda: None
        app.include_router(lake.router)
        moved = post_candles(TestClient(app), {"symbol": SYMBOL, "days": 10, "interval": "1d"})
    finally:
        mp.undo()

    assert pinned["bars"][-1]["time"] == RECORDED_SESSION
    assert moved["bars"] != pinned["bars"], "the recorded window no longer moves with the clock"
