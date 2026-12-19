"""Tests for ``reconcile_bars.py`` — the repair must refuse to make things worse.

Reconciliation writes over stored history, so the interesting behaviour is not
that it fixes a wrong day; it is what it declines to touch:

* a broker response too thin to cover the day it would replace (the rewrite
  would leave half a session at the old level — worse than the original);
* a day only one side has at all, which the storage guard already drops as a
  phantom session.

Both are asserted here, plus the end-to-end path against a synthetic lake, since
the real lake is gitignored and absent in CI.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest
from tradex_domain import HistoricalSeries, Timeframe
from tradex_domain.market import OHLC, Candle
from tradex_domain.market_calendar import IST
from tradex_domain.value_objects import Price, Quantity
from tradex_interfaces import cli_lake
from tradex_market_data import reconcile
from tradex_market_data.parquet_storage import ParquetStorage

compare_days = reconcile.compare_days
daily_aggregate = reconcile.daily_aggregate
reconcile_symbol = reconcile.reconcile_symbol

#: Wed/Thu/Fri — ``_prepare_frame`` drops weekend bars, so synthetic days must
#: be real weekdays inside the session.
_WED, _THU, _FRI = "2026-02-04", "2026-02-05", "2026-02-06"


def _frame(symbol: str, day: str, close: float, *, bars: int = 375,
           volume: float = 1000.0) -> pd.DataFrame:
    """``bars`` valid 1m bars for one weekday session, all closing at *close*."""
    start = datetime.fromisoformat(f"{day} 09:15")
    rows = []
    for i in range(bars):
        stamp = start + timedelta(minutes=i)
        rows.append({
            "symbol": symbol, "exchange": "NSE", "kind": "equity",
            "timeframe": "1m", "timestamp": stamp,
            "open": close, "high": close, "low": close, "close": close,
            "volume": volume,
        })
    return pd.DataFrame(rows)


def _lake(tmp_path: Path, symbol: str, *days: tuple[str, float]) -> ParquetStorage:
    store = ParquetStorage(tmp_path)
    store.upsert(pd.concat([_frame(symbol, d, c) for d, c in days],
                           ignore_index=True))
    return store


class _HistoryBroker:
    def __init__(self, frame: pd.DataFrame) -> None:
        self.frame = frame

    def history(self, instrument, timeframe, start, end) -> HistoricalSeries:
        selected = self.frame[
            self.frame.timestamp.dt.date.between(start.date(), end.date())
        ]
        candles = [
            Candle(
                instrument=instrument,
                timeframe=Timeframe.M1,
                timestamp=row.timestamp.to_pydatetime().replace(tzinfo=IST),
                ohlc=OHLC(**{
                    field: Price(Decimal(str(getattr(row, field))))
                    for field in ("open", "high", "low", "close")
                }),
                volume=Quantity(Decimal(str(row.volume))),
            )
            for row in selected.itertuples()
        ]
        return HistoricalSeries(
            instrument=instrument, timeframe=Timeframe.M1,
            start=start, end=end, candles=candles,
        )


class TestDailyAggregate:
    def test_takes_the_high_close_and_sums_volume(self) -> None:
        frame = pd.concat([
            _frame("X", _WED, 10.0, bars=3, volume=100.0),
            _frame("X", _WED, 12.0, bars=2, volume=50.0),
        ], ignore_index=True)
        out = daily_aggregate(frame)
        assert list(out.columns) == ["symbol", "day", "bars", "close", "volume"]
        row = out.iloc[0]
        assert (row.bars, row.close, row.volume) == (5, 12.0, 400.0)

    def test_empty_frame_keeps_the_shape(self) -> None:
        assert daily_aggregate(pd.DataFrame()).empty


class TestCompareDays:
    def _agg(self, symbol: str, *days: tuple[str, float], bars: int = 375):
        return daily_aggregate(pd.concat(
            [_frame(symbol, d, c, bars=bars) for d, c in days], ignore_index=True))

    def test_agreement_is_not_a_disagreement(self) -> None:
        lake = self._agg("X", (_WED, 100.0))
        source = self._agg("X", (_WED, 100.0))
        days = compare_days(lake, source, tol=0.005, min_coverage=0.95, min_bars=300)
        assert [d.status for d in days] == ["agree"]
        assert days[0].rewrite is False

    def test_a_rebased_day_is_flagged_and_rewritable(self) -> None:
        """The ANANDRATHI shape: every stored day at 2x the broker's."""
        lake = self._agg("X", (_WED, 200.0))
        source = self._agg("X", (_WED, 100.0))
        days = compare_days(lake, source, tol=0.005, min_coverage=0.95, min_bars=300)
        assert days[0].status == "disagree"
        assert days[0].ratio == pytest.approx(2.0)
        assert days[0].rewrite is True
        assert days[0].reason == ""

    def test_a_thin_response_is_refused(self) -> None:
        """200 bars cannot replace a full day: it would leave a stale remainder."""
        lake = self._agg("X", (_WED, 200.0))
        source = self._agg("X", (_WED, 100.0), bars=200)
        days = compare_days(lake, source, tol=0.005, min_coverage=0.95, min_bars=300)
        assert days[0].status == "disagree"
        assert days[0].rewrite is False
        assert "need 356" in days[0].reason

    def test_the_absolute_floor_also_refuses(self) -> None:
        """A 95% response of a 50-bar day is still not enough to overwrite."""
        lake = self._agg("X", (_WED, 200.0), bars=50)
        source = self._agg("X", (_WED, 100.0), bars=48)
        days = compare_days(lake, source, tol=0.005, min_coverage=0.95, min_bars=300)
        assert days[0].rewrite is False

    def test_one_sided_days_are_named_not_rewritten(self) -> None:
        """A day only the broker has is a phantom session (2026-02-01, a Sunday)
        or a gap — never a rewrite, and never silently merged into 'agree'."""
        lake = self._agg("X", (_WED, 100.0))
        source = self._agg("X", (_WED, 100.0), (_THU, 101.0))
        days = {d.day: d for d in compare_days(
            lake, source, tol=0.005, min_coverage=0.95, min_bars=300)}
        assert days[_THU].status == "source_only"
        assert days[_THU].rewrite is False

    def test_volume_ratio_is_reported(self) -> None:
        lake = daily_aggregate(_frame("X", _WED, 200.0, volume=2000.0))
        source = daily_aggregate(_frame("X", _WED, 100.0, volume=1000.0))
        days = compare_days(lake, source, tol=0.005, min_coverage=0.95, min_bars=300)
        assert days[0].volume_ratio == pytest.approx(2.0)


class TestReconcileSymbol:
    """End-to-end against a synthetic lake, with the fetch stubbed out."""

    def _run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *,
             apply: bool) -> reconcile.SymbolReport:
        store = _lake(tmp_path, "X", (_WED, 100.0), (_THU, 200.0), (_FRI, 101.0))
        source = pd.concat([_frame("X", _WED, 100.0), _frame("X", _THU, 100.0),
                            _frame("X", _FRI, 101.0)], ignore_index=True)
        monkeypatch.setattr(reconcile, "fetch_source",
                            lambda *a, **kw: source)
        return reconcile_symbol(
            store, object(), "X",
            start=datetime.fromisoformat(f"{_WED} 09:15"),
            end=datetime.fromisoformat(f"{_FRI} 15:30"),
            tol=0.005, min_coverage=0.95, min_bars=300, window_days=20,
            apply=apply, repair_authority=apply,
        )

    def test_dry_run_reports_without_writing(self, tmp_path, monkeypatch) -> None:
        report = self._run(tmp_path, monkeypatch, apply=False)
        assert len(report.disagreed) == 1
        assert report.days_rewritten == 0
        stored = ParquetStorage(tmp_path).read(symbols=["X"])
        kept = stored[stored.timestamp.dt.date.astype(str) == _THU].close.max()
        assert kept == 200.0, "dry run must not touch the lake"

    def test_apply_without_repair_authority_is_refused(self, tmp_path, monkeypatch) -> None:
        """I3: apply must carry explicit repair authority, not ride the
        bare upsert default."""
        store = _lake(tmp_path, "X", (_WED, 100.0), (_THU, 200.0))
        source = pd.concat([_frame("X", _WED, 100.0), _frame("X", _THU, 100.0)],
                           ignore_index=True)
        monkeypatch.setattr(reconcile, "fetch_source", lambda *a, **kw: source)
        with pytest.raises(PermissionError, match="repair_authority"):
            reconcile_symbol(
                store, object(), "X",
                start=datetime.fromisoformat(f"{_WED} 09:15"),
                end=datetime.fromisoformat(f"{_THU} 15:30"),
                tol=0.005, min_coverage=0.95, min_bars=300, window_days=20,
                apply=True,
            )
        stored = ParquetStorage(tmp_path).read(symbols=["X"])
        assert stored[stored.timestamp.dt.date.astype(str) == _THU].close.max() == 200.0

    def test_apply_corrects_the_day_and_confirms_it(self, tmp_path, monkeypatch) -> None:
        report = self._run(tmp_path, monkeypatch, apply=True)
        assert report.days_rewritten == 1
        assert report.residual == 0, "the repair must be confirmed by re-reading"
        stored = ParquetStorage(tmp_path).read(symbols=["X"])
        fixed = stored[stored.timestamp.dt.date.astype(str) == _THU]
        assert fixed.close.max() == 100.0
        # Neighbouring days are untouched.
        assert stored[stored.timestamp.dt.date.astype(str) == _WED].close.max() == 100.0

    def test_an_empty_broker_response_is_reported_not_applied(
        self, tmp_path, monkeypatch
    ) -> None:
        store = _lake(tmp_path, "X", (_WED, 100.0))
        monkeypatch.setattr(reconcile, "fetch_source",
                            lambda *a, **kw: pd.DataFrame())
        report = reconcile_symbol(
            store, object(), "X",
            start=datetime.fromisoformat(f"{_WED} 09:15"),
            end=datetime.fromisoformat(f"{_WED} 15:30"),
            tol=0.005, min_coverage=0.95, min_bars=300, window_days=20, apply=True,
            repair_authority=True,
        )
        assert report.rows_written == 0
        assert report.skipped and "no bars" in report.skipped[0]


class TestReconcileWindows:
    @pytest.mark.parametrize(
        ("start", "end", "agree"),
        [
            (_WED, _WED, 1),
            (_WED, _FRI, 3),
            (f"{_WED}T00:00:00", f"{_WED}T00:00:00", 0),
        ],
        ids=["same-day-dates", "multi-day-dates", "explicit-midnight"],
    )
    def test_cli_resolves_dates_without_expanding_explicit_timestamps(
        self, tmp_path, monkeypatch, capsys, start, end, agree
    ):
        source = pd.concat([
            _frame("X", day, 100.0, bars=376) for day in (_WED, _THU, _FRI)
        ], ignore_index=True)
        store = ParquetStorage(tmp_path)
        store.upsert(source)
        before = store.read(symbols=["X"])
        monkeypatch.setattr(cli_lake, "_build_broker", lambda _: _HistoryBroker(source))

        assert cli_lake.main([
            "reconcile", "--data-root", str(tmp_path), "--symbols", "X",
            "--from", start, "--to", end,
        ]) == 0

        output = capsys.readouterr().out
        assert f"{agree} days compared, 0 disagree" in output
        assert f"agree={agree}  disagree=0  lake_only=0  source_only=0" in output
        pd.testing.assert_frame_equal(store.read(symbols=["X"]), before)

    @pytest.mark.parametrize(
        ("start", "end"),
        [
            (f"{_WED}T10:00:00", f"{_WED}T12:00:00"),
            (f"{_WED}T10:00:00+05:30", f"{_WED}T12:00:00+05:30"),
            (f"{_WED}T04:30:00+00:00", f"{_WED}T06:30:00+00:00"),
        ],
        ids=["naive-ist", "aware-ist", "utc"],
    )
    def test_intraday_identical_data_is_not_rewritable(
        self, tmp_path, monkeypatch, start, end
    ):
        source = _frame("X", _WED, 100.0, bars=376)
        source.loc[source.timestamp > pd.Timestamp(f"{_WED} 12:00"),
                   ["open", "high", "low", "close"]] = 200.0
        store = ParquetStorage(tmp_path)
        store.upsert(source)
        before = store.read(symbols=["X"])
        monkeypatch.setattr(store, "upsert", lambda *a, **kw: pytest.fail("dry-run wrote"))

        report = reconcile_symbol(
            store, _HistoryBroker(source), "X",
            start=datetime.fromisoformat(start), end=datetime.fromisoformat(end),
            tol=0.005, min_coverage=0.95, min_bars=300, window_days=20, apply=False,
        )

        assert len(report.days) == 1
        day = report.days[0]
        assert day.status == "agree"
        assert day.lake_bars == day.source_bars == 121
        assert day.lake_close == day.source_close == 100.0
        assert day.rewrite is False
        pd.testing.assert_frame_equal(store.read(symbols=["X"]), before)

    @pytest.mark.parametrize(("last_minute", "rows"), [(0, 1), (2, 3)])
    def test_source_window_includes_both_endpoints(self, last_minute, rows):
        source = _frame("X", _WED, 100.0, bars=5)
        source["timestamp"] = pd.date_range(f"{_WED} 09:59", periods=5, freq="1min")
        start = datetime.fromisoformat(f"{_WED} 10:00")
        end = start + timedelta(minutes=last_minute)

        result = reconcile.fetch_source(
            _HistoryBroker(source), "X", start, end, window_days=20,
        )

        assert len(result) == rows
        assert result.timestamp.min() == start
        assert result.timestamp.max() == end

    def test_one_day_chunks_keep_the_last_intraday_date(self, tmp_path):
        source = pd.concat([
            _frame("X", _WED, 100.0, bars=376),
            _frame("X", _THU, 100.0, bars=376),
        ], ignore_index=True)
        store = ParquetStorage(tmp_path)
        store.upsert(source)

        report = reconcile_symbol(
            store, _HistoryBroker(source), "X",
            start=datetime.fromisoformat(f"{_WED} 12:00"),
            end=datetime.fromisoformat(f"{_THU} 10:00"),
            tol=0.005, min_coverage=0.95, min_bars=300, window_days=1, apply=False,
        )

        assert [(d.day, d.status, d.lake_bars, d.source_bars) for d in report.days] == [
            (_WED, "agree", 211, 211), (_THU, "agree", 46, 46),
        ]

    def test_source_uses_the_lake_session_filter(self, tmp_path):
        source = pd.concat([
            _frame("X", _WED, 100.0, bars=376),
            _frame("X", _WED, 200.0, bars=1).assign(
                timestamp=pd.Timestamp(f"{_WED} 15:31")),
            _frame("X", "2026-02-07", 200.0, bars=1),
        ], ignore_index=True)
        store = ParquetStorage(tmp_path)
        store.upsert(source)

        report = reconcile_symbol(
            store, _HistoryBroker(source), "X",
            start=datetime.fromisoformat(f"{_WED} 09:00"),
            end=datetime.fromisoformat("2026-02-07 23:59"),
            tol=0.005, min_coverage=0.95, min_bars=300, window_days=20, apply=False,
        )

        assert [(d.day, d.status, d.lake_bars, d.source_bars) for d in report.days] == [
            (_WED, "agree", 376, 376),
        ]

    def test_intraday_repair_only_changes_requested_bars(self, tmp_path):
        store = _lake(tmp_path, "X", (_WED, 100.0))
        source = _frame("X", _WED, 200.0)
        start = datetime.fromisoformat(f"{_WED} 10:00")
        end = datetime.fromisoformat(f"{_WED} 12:00")

        report = reconcile_symbol(
            store, _HistoryBroker(source), "X", start=start, end=end,
            tol=0.005, min_coverage=0.95, min_bars=1, window_days=20,
            apply=True, repair_authority=True,
        )

        assert report.rows_written == 121
        assert report.days_rewritten == 1
        assert report.residual == 0
        assert report.partial == []
        after = store.read(symbols=["X"])
        inside = after.timestamp.between(start, end)
        assert after.loc[inside, "close"].eq(200.0).all()
        assert after.loc[~inside, "close"].eq(100.0).all()
