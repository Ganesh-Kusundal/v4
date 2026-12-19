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
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from tradex_domain.enums import PositionSide
from tradex_domain.market import Candle
from tradex_domain.market_calendar import to_ist_naive
from tradex_domain.regime import MarketRegimePoint, classify_vix
from tradex_domain.utils import q2

from tradex_analytics._round_trips import exit_reasons, round_trips_from_fills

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


def _fees_by_trip(result: Any, trips: Sequence[Any]) -> list[Decimal]:
    """Each trip's fees, replaying ``fill_records`` through ``round_trips_from_fills``' pairing.

    ``fill_records`` holds accepted fills only (rejections exist only as ``fills`` dicts), in the
    same order as the ``fills`` dicts, so a fill's fee lands on the trip that fill belongs to:
    scale-ins and closing fills on the open trip, a re-entry on the next one, and a reversing
    fill's fee split by the quantity it gives each side. Fees of a position still open at the end
    belong to no trip.
    """
    out = [Decimal(0)] * len(trips)
    slots: dict[str, list[int]] = {}  # instrument -> its trips' indices, in completion order
    for i, trip in enumerate(trips):
        slots.setdefault(trip.symbol, []).append(i)
    position: dict[str, Decimal] = {}
    done: dict[str, int] = {}  # trips of the instrument completed so far

    def charge(name: str, offset: int, amount: Decimal) -> None:
        ours = slots.get(name, ())
        if done.get(name, 0) + offset < len(ours):
            out[ours[done.get(name, 0) + offset]] += amount

    fills = sorted(getattr(result, "fill_records", ()), key=lambda f: f.timestamp)
    for fill in fills:
        name = str(fill.instrument.instrument_id)
        qty = q2(Decimal(str(float(fill.quantity.value))))  # same quantisation as the pairing
        if qty == 0 or q2(Decimal(str(float(fill.price.value)))) <= 0:
            continue
        fee = fill.fees.amount if fill.fees is not None else Decimal(0)
        signed = qty if str(getattr(fill.side, "value", fill.side)).upper() == "BUY" else -qty
        held = position.get(name, Decimal(0))
        if held == 0 or (held > 0) == (signed > 0):
            charge(name, 0, fee)
            position[name] = held + signed
            continue
        matched = min(abs(held), qty)
        closing = fee * matched / qty
        charge(name, 0, closing)
        position[name] = held + signed
        if position[name] == 0 or (position[name] > 0) != (held > 0):
            done[name] = done.get(name, 0) + 1
            charge(name, 0, fee - closing)  # a reversal's remainder opens the next trip
    return out


def _normalize_exit_reason(raw: str | None) -> str:
    if not raw:
        return "signal"
    text = raw.strip().lower()
    if "stop" in text or text == "sl":
        return "stop_loss"
    if "target" in text or text in {"tp", "take_profit"}:
        return "target"
    if "square_off" in text or "squareoff" in text or "eod" in text:
        return "square_off"
    if "time_exit" in text:
        return "time_exit"
    return "signal"


def _selector_rank_bucket(symbol: str, day: date, watchlists: Mapping[date, Any]) -> str:
    wl = watchlists.get(day)
    if wl is None:
        return "unranked"
    picks = getattr(wl, "picks", wl)
    try:
        idx = list(picks).index(symbol) + 1
    except ValueError:
        return "unranked"
    if idx <= 3:
        return f"rank_{idx}"
    if idx <= 5:
        return "rank_4_5"
    return "rank_6_plus"


def build_diagnostics(
    result: Any,
    bars: Sequence[Candle],
    *,
    regime_at: Callable[[datetime], MarketRegimePoint | None] | None = None,
    watchlists: Mapping[date, Any] | None = None,
) -> Diagnostics:
    """Tabulate *result*'s round trips by context, using *bars* (any instruments) for labels."""
    by_instrument: dict[str, list[Candle]] = {}
    for bar in bars:
        by_instrument.setdefault(str(bar.instrument.instrument_id), []).append(bar)
    stamps = {k: [to_ist_naive(b.timestamp) for b in v] for k, v in by_instrument.items()}

    trips = round_trips_from_fills(result.fills)
    fees = _fees_by_trip(result, trips)
    reasons_by_exit = exit_reasons(result.fills)

    labelled: list[tuple[Mapping[str, str], _Figures]] = []
    for trip, trip_fees in zip(trips, fees, strict=True):
        name = trip.symbol
        series, times = by_instrument.get(name), stamps.get(name)
        if not series:
            raise ValueError(f"round trip in {name} has no bars to label it with")
        entry, exit_ = to_ist_naive(trip.entry_time), to_ist_naive(trip.exit_time)

        first = bisect_left(times, entry)
        span = series[first : bisect_right(times, exit_)]
        if not span:
            raise ValueError(f"round trip in {name} ({entry} to {exit_}) has no bars in the window")
        if trip.side == PositionSide.LONG:
            adverse = trip.entry_price - min(b.ohlc.low.value for b in span)
        else:
            adverse = max(b.ohlc.high.value for b in span) - trip.entry_price
        mae = max(adverse, Decimal(0)) * trip.quantity

        signal_bar = series[max(first - 1, 0)]
        label = dict(label_context(series, max(first - 1, 0)))
        raw_reason = reasons_by_exit.get((name, trip.exit_time))
        if raw_reason is None:
            raw_reason = reasons_by_exit.get((None, trip.exit_time))
        label["exit_reason"] = _normalize_exit_reason(raw_reason)
        label["symbol"] = name
        if regime_at is not None:
            regime = regime_at(signal_bar.timestamp)
            vix_bucket = (
                (regime.vix_bucket or classify_vix(regime.vix_level)) if regime is not None else None
            )
            label["vix_regime"] = vix_bucket or "unavailable"
            label["index_trend"] = (
                regime.index_trend if regime is not None and regime.index_trend else "unavailable"
            )
        if watchlists is not None:
            label["selector_rank"] = _selector_rank_bucket(
                name, to_ist_naive(signal_bar.timestamp).date(), watchlists
            )
        labelled.append((label, (trip.gross_pnl - trip_fees, trip_fees, mae)))

    extra_dims: list[str] = []
    if labelled:
        extra_dims.extend(("exit_reason", "symbol"))
        if regime_at is not None:
            extra_dims.extend(("vix_regime", "index_trend"))
        if watchlists is not None:
            extra_dims.append("selector_rank")

    rows: list[DiagnosticRow] = []
    for dimension in (*DIMENSIONS, *extra_dims):
        buckets: dict[str, list[_Figures]] = {}
        for label, figures in labelled:
            buckets.setdefault(label[dimension], []).append(figures)
        dim_rows = sorted(
            (_row(dimension, bucket, held) for bucket, held in buckets.items()),
            key=lambda r: r.net_pnl,
        )
        if dimension == "symbol" and len(dim_rows) > 10:
            dim_rows = dim_rows[:5] + dim_rows[-5:]
        rows.extend(dim_rows)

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
