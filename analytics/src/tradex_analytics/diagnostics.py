"""Slice diagnostics: where a backtest slice made and lost money, by market context.

Each round trip is labelled with the context of its **signal bar** (the last
bar of that instrument strictly before the entry fill, so a label never holds
information the entry could not have had) on five dimensions, and the net P&L
is tabulated per bucket. Every dimension partitions the same round trips, so
each dimension's rows sum to the scorecard.

``BacktestResult`` lives in ``tradex_replay``, which analytics may not import;
the result is read structurally (``fills``, ``fill_records``, ``max_drawdown``
and, duck-typed, ``skipped``).
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import date, time
from decimal import Decimal
from typing import Any

from tradex_domain.market import Candle
from tradex_domain.market_calendar import to_ist_naive

from tradex_analytics._round_trips import round_trips_from_fills

#: Closes averaged for the trend label; fewer available closes means ``chop``.
TREND_WINDOW = 20
#: Last close must be this far (percent) from that mean to count as ``up``/``down``.
TREND_BAND_PCT = Decimal("0.1")
#: Bars before this IST time of day are ``open``.
OPEN_END = time(10, 15)
#: Bars at or after this IST time of day are ``close``.
CLOSE_START = time(14, 0)
#: Overnight gap (percent) below this is ``none``.
GAP_SMALL_PCT = Decimal("0.25")
#: Overnight gap (percent) below this is ``small``, otherwise ``large``.
GAP_LARGE_PCT = Decimal("1.0")
#: Bar volume over the session's prior mean below this is ``low``.
VOL_LOW = Decimal("0.75")
#: Bar volume over the session's prior mean above this is ``high``.
VOL_HIGH = Decimal("1.5")

DIMENSIONS = ("trend", "time", "gap", "vwap", "vol")

_Figures = tuple[Decimal, Decimal, Decimal]  # (net P&L, fees, MAE in rupees) of one round trip


def _day(bar: Candle) -> date:
    return to_ist_naive(bar.timestamp).date()


def label_context(bars: Sequence[Candle], index: int) -> Mapping[str, str]:
    """Context of ``bars[index]`` from ``bars[: index + 1]`` only (one instrument's bars)."""
    bar = bars[index]
    close = bar.ohlc.close.value
    start = index
    while start > 0 and _day(bars[start - 1]) == _day(bar):
        start -= 1
    session = bars[start : index + 1]

    window = [b.ohlc.close.value for b in bars[max(0, index - TREND_WINDOW + 1) : index + 1]]
    trend = "chop"
    if len(window) == TREND_WINDOW:
        move = (close / (sum(window) / TREND_WINDOW) - 1) * 100
        trend = "up" if move > TREND_BAND_PCT else "down" if move < -TREND_BAND_PCT else "chop"

    clock = to_ist_naive(bar.timestamp).time()
    when = "open" if clock < OPEN_END else "close" if clock >= CLOSE_START else "mid"

    gap = "none"
    if start > 0:
        prev_close = bars[start - 1].ohlc.close.value
        pct = abs(bars[start].ohlc.open.value / prev_close - 1) * 100 if prev_close else Decimal(0)
        gap = "none" if pct < GAP_SMALL_PCT else "small" if pct < GAP_LARGE_PCT else "large"

    volume = sum(b.volume.value for b in session)
    traded = sum(
        (b.ohlc.high.value + b.ohlc.low.value + b.ohlc.close.value) / 3 * b.volume.value
        for b in session
    )
    vwap = "above" if volume and close > traded / volume else "below"

    prior = session[:-1]
    prior_mean = sum(b.volume.value for b in prior) / len(prior) if prior else Decimal(0)
    ratio = bar.volume.value / prior_mean if prior_mean else Decimal(1)
    vol = "low" if ratio < VOL_LOW else "high" if ratio > VOL_HIGH else "normal"

    return {"trend": trend, "time": when, "gap": gap, "vwap": vwap, "vol": vol}


def _plain(value: Any) -> Any:
    """JSON form: Decimal as float, the convention of ``Statistics.to_dict``."""
    return float(value) if isinstance(value, Decimal) else value


@dataclass(frozen=True, slots=True)
class DiagnosticRow:
    """Net result of the round trips in one bucket of one dimension."""

    dimension: str
    bucket: str
    n: int
    wins: int
    net_pnl: Decimal
    avg_win: Decimal | None
    avg_loss: Decimal | None  # mean net P&L of the non-wins, so wins + losses == n
    fees: Decimal
    worst_mae: Decimal | None  # rupees: worst adverse move x quantity

    def to_dict(self) -> dict[str, Any]:
        return {f.name: _plain(getattr(self, f.name)) for f in fields(self)}


@dataclass(frozen=True, slots=True)
class Diagnostics:
    rows: tuple[DiagnosticRow, ...]
    scorecard: Mapping[str, Any]
    skipped_by_reason: Mapping[str, int]

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready: money as floats, ratios ``None`` when undefined."""
        return {
            "rows": [r.to_dict() for r in self.rows],
            "scorecard": {k: _plain(v) for k, v in self.scorecard.items()},
            "skipped_by_reason": dict(self.skipped_by_reason),
        }


def _mean(values: list[Decimal]) -> Decimal | None:
    return sum(values) / len(values) if values else None


def _row(dimension: str, bucket: str, trips: list[_Figures]) -> DiagnosticRow:
    nets = [net for net, _, _ in trips]
    return DiagnosticRow(
        dimension=dimension,
        bucket=bucket,
        n=len(trips),
        wins=sum(1 for net in nets if net > 0),
        net_pnl=sum(nets, Decimal(0)),
        avg_win=_mean([net for net in nets if net > 0]),
        avg_loss=_mean([net for net in nets if net <= 0]),
        fees=sum((fee for _, fee, _ in trips), Decimal(0)),
        worst_mae=max(mae for _, _, mae in trips),
    )


def build_diagnostics(result: Any, bars: Sequence[Candle]) -> Diagnostics:
    """Tabulate *result*'s round trips by context, using *bars* (any instruments) for labels."""
    by_instrument: dict[str, list[Candle]] = {}
    for bar in bars:
        by_instrument.setdefault(str(bar.instrument.instrument_id), []).append(bar)
    stamps = {k: [to_ist_naive(b.timestamp) for b in v] for k, v in by_instrument.items()}

    # shortcut: fees are matched to a trip by scanning that instrument's fills, O(trips x fills);
    # upgrade to bisect if a slice ever holds tens of thousands of fills per instrument.
    fills_of: dict[str, list[tuple[Any, Decimal]]] = {}
    for fill in getattr(result, "fill_records", ()):
        fee = fill.fees.amount if fill.fees is not None else Decimal(0)
        fills_of.setdefault(str(fill.instrument.instrument_id), []).append(
            (to_ist_naive(fill.timestamp), fee)
        )
    claimed: set[tuple[str, int]] = set()  # a reversing fill's fee belongs to the trip it closes

    labelled: list[tuple[Mapping[str, str], _Figures]] = []
    trips = sorted(round_trips_from_fills(result.fills), key=lambda t: to_ist_naive(t.exit_time))
    for trip in trips:
        name = trip.symbol
        series, times = by_instrument.get(name), stamps.get(name)
        if not series:
            raise ValueError(f"round trip in {name} has no bars to label it with")
        entry, exit_ = to_ist_naive(trip.entry_time), to_ist_naive(trip.exit_time)

        fees = Decimal(0)
        for i, (when, fee) in enumerate(fills_of.get(name, ())):
            if entry <= when <= exit_ and (name, i) not in claimed:
                claimed.add((name, i))
                fees += fee

        first = bisect_left(times, entry)
        span = series[first : bisect_right(times, exit_)]
        if trip.side == "LONG":
            adverse = trip.entry_price - min(b.ohlc.low.value for b in span)
        else:
            adverse = max(b.ohlc.high.value for b in span) - trip.entry_price
        mae = max(adverse, Decimal(0)) * trip.quantity

        label = label_context(series, max(first - 1, 0))
        labelled.append((label, (trip.gross_pnl - fees, fees, mae)))

    rows: list[DiagnosticRow] = []
    for dimension in DIMENSIONS:
        buckets: dict[str, list[_Figures]] = {}
        for label, figures in labelled:
            buckets.setdefault(label[dimension], []).append(figures)
        rows.extend(sorted(
            (_row(dimension, bucket, held) for bucket, held in buckets.items()),
            key=lambda r: r.net_pnl,
        ))

    nets = [figures[0] for _, figures in labelled]
    net_pnl = sum(nets, Decimal(0))
    gains = sum((n for n in nets if n > 0), Decimal(0))
    losses = sum((n for n in nets if n < 0), Decimal(0))
    scorecard = {
        "net_pnl": net_pnl,
        "max_drawdown_pct": float(result.max_drawdown) * 100,  # negative, as Statistics reports it
        "win_rate": sum(1 for n in nets if n > 0) / len(nets) if nets else None,
        "expectancy": net_pnl / len(nets) if nets else None,
        "profit_factor": float(gains / abs(losses)) if losses else None,
        "round_trips": len(nets),
        "fees": sum((figures[1] for _, figures in labelled), Decimal(0)),
    }
    skipped = Counter(s.reason for s in getattr(result, "skipped", ()))
    return Diagnostics(tuple(rows), scorecard, dict(skipped))
