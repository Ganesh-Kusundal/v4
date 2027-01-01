"""Run one stored day of tick lab: pick stocks at the scan time, trade them, report.

Every pick gets its own strategy instance; all of them share one pipeline and
one cash account, the same pipeline backtest, replay, paper and live use.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from tradex_application.backtest_runs import BacktestTape
from tradex_application.pipeline import (
    ExecutionKnobs,
    Guards,
    ListEventSource,
    Pipeline,
    build_pipeline,
)
from tradex_domain import OrderSide, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.plan import PlanSpec
from tradex_domain.risk_budget import UNBOUNDED, RiskLimits
from tradex_domain.selector import IntradayCandidate, SelectorSpec, rank_intraday_candidates
from tradex_domain.strategy import StrategySpec
from tradex_domain.value_objects import Money, Price, Quantity
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.recovery import InMemoryEventStore
from tradex_execution.slippage import PercentageSlippageModel
from tradex_market_data.fundamentals.store import FundamentalsStore
from tradex_market_data.intraday_selector import load_intraday_candidates, stored_trading_days
from tradex_market_data.paths import datalake_root
from tradex_market_data.window_loader import MarketWindowLoader
from tradex_strategy.core.sizing import PositionSizer
from tradex_strategy.extensions.strategies.halftrend_momentum import HalfTrendMomentumStrategy
from tradex_strategy.extensions.strategies.momentum_flag import MomentumFlagStrategy
from tradex_strategy.extensions.strategies.mtf_zone import MtfZoneStrategy
from tradex_strategy.extensions.strategies.sweep_poc import SweepPocStrategy

from tradex_runtime.clocks import SimClock

#: Earlier sessions fed to the indicators; the strategy needs at least two.
WARMUP_DAYS = 9
_DEFAULT_ENTRY_START = "09:50"
_LAST_MINUTE = time(15, 29)
#: The strategy's end-of-day exit is decided here; a day whose bars stop sooner is unfinished.
_DAY_DONE = time(15, 14)


#: What the picks can be traded with; the key is the ``strategy`` parameter.
STRATEGIES: dict[str, tuple[str, type[HalfTrendMomentumStrategy]]] = {
    "halftrend": ("halftrend_momentum", HalfTrendMomentumStrategy),
    "sweep_poc": ("sweep_poc", SweepPocStrategy),
    "momentum_flag": ("momentum_flag", MomentumFlagStrategy),
    "mtf_zone": ("mtf_zone", MtfZoneStrategy),
}
#: The strategies of the Momentum page: they share its pick rule and may scan
#: again through the morning.
MOMENTUM = ("momentum_flag", "mtf_zone")

#: Which stocks a strategy trades: the biggest morning moves, either way.
_PICKS: dict[str, Any] = {
    "rank_by": "abs_morn_x_or", "direction": "both", "min_price": Decimal(0),
    "above_sma_days": None, "rel_vol_min": None,
}
#: The :data:`MOMENTUM` strategies instead take stocks that are up since the open on at least
#: twice their usual volume and above their 20-day average, the biggest rise on
#: the most volume first.
_MOMENTUM_PICKS: dict[str, Any] = {
    "rank_by": "orb_strength", "direction": "long", "min_price": Decimal(50),
    "above_sma_days": 20, "rel_vol_min": Decimal(2), "pre_ret_min_pct": Decimal(0),
}
#: Of that many strongest (the selector's longest list), they put
#: first the stocks with a news story since the last close, then those that have
#: traded the largest share of their free float; a stock whose float is not
#: stored comes after those whose is.
_STRONGEST = 15
#: A rolling scan looks again every five minutes of the morning, up to the
#: strategy's last entry at 11:15.
ROLLING_SCANS = tuple(f"{m // 60:02d}:{m % 60:02d}" for m in range(9 * 60 + 20, 11 * 60 + 15, 5))

#: Asked for some symbols, answers ``{symbol: headline}`` for those with fresh news.
News = Callable[[tuple[str, ...]], dict[str, str]]


class DayRunRefusedError(ValueError):
    """The day or the settings cannot run; the message says why."""


def list_days() -> list[date]:
    """Stored days with a full warm-up before them, oldest first."""
    return stored_trading_days(datalake_root())[WARMUP_DAYS:]


def run_day(
    day: date,
    *,
    top_k: int = 3,
    scan_time: str = "09:45",
    capital: int = 1_000_000,
    entry_start: str | None = None,
    max_trades: int | None = None,
    flip: bool = False,
    slippage_bps: float = 5.0,
    stop_pct: float | None = None,
    target_pct: float | None = None,
    tick_exits: bool = False,
    until: str | None = None,
    strategy: str = "halftrend",
    rolling: bool = False,
) -> dict[str, Any]:
    """Pick and trade one stored day.

    ``rolling`` (the :data:`MOMENTUM` strategies only) picks at every one of :data:`ROLLING_SCANS`
    and not once at ``scan_time``; see :func:`rolling_picks`. ``scan_time`` and
    ``entry_start`` are then ignored.

    ``strategy`` is a key of :data:`STRATEGIES`. ``sweep_poc`` sets its own stop and
    target, so it ignores ``stop_pct``, ``target_pct`` and ``flip``.

    ``stop_pct`` and ``target_pct`` (percent, both or neither) protect every
    entry. ``tick_exits`` checks them on each bar's modelled ticks, not once a bar.
    ``until`` (``HH:MM``) hides the day's bars from that minute on, as if it were now.

    Returns the picks with their features, fills, P&L and P&L per minute, and the
    day total. A position still open at the last bar is marked there with a closing
    fill, ``open`` before 15:14 and ``eod_exit`` after.
    Times are naive IST, as stored.
    """
    if rolling and strategy not in MOMENTUM:
        raise DayRunRefusedError("only momentum_flag and mtf_zone scan again through the morning")
    if rolling:
        scan_time, entry_start = ROLLING_SCANS[0], None
    first_entry = scan_time if rolling else first_entry_time(entry_start, scan_time)
    if until is not None and until < first_entry:
        raise DayRunRefusedError(f"until must not be before the first entry at {first_entry}")
    root = datalake_root()
    days = stored_trading_days(root)
    if day not in days:
        raise DayRunRefusedError(f"the lake has no bars for {day}")

    if rolling:
        by_symbol, symbols, notes = rolling_picks(root, day, top_k, until)
    else:
        by_symbol, symbols, notes = select_picks(root, day, scan_time, top_k, strategy)
    bars = load_bars(symbols, warmup_start(days, day), day, until)
    records = (
        _run(
            bars,
            day,
            capital,
            slippage_bps,
            tick_exits,
            capital_per_stock=Decimal(capital) / top_k,
            entry_start=first_entry,
            max_trades=max_trades,
            flip=flip,
            stop_pct=stop_pct,
            target_pct=target_pct,
            strategy=strategy,
            entry_starts={s: notes[s]["picked_at"] for s in symbols} if rolling else None,
        )
        if symbols
        else []
    )
    return summarise(
        day, by_symbol, symbols, bars, records, top_k=top_k, scan_time=scan_time,
        entry_start=first_entry, capital=capital, slippage_bps=slippage_bps, notes=notes,
    )


def first_entry_time(entry_start: str | None, scan_time: str) -> str:
    """The first entry minute; a scan later than the usual one moves it along."""
    if entry_start is not None and entry_start < scan_time:
        raise DayRunRefusedError(
            "entry_start must not be before scan_time: the picks are not known yet"
        )
    return entry_start or max(_DEFAULT_ENTRY_START, scan_time)


def warmup_start(days: list[date], day: date) -> date:
    """The first of the ``WARMUP_DAYS`` stored sessions before *day*."""
    return ([d for d in days if d < day][-WARMUP_DAYS:] or [day])[0]


def select_picks(
    root: Path,
    day: date,
    scan_time: str,
    top_k: int,
    strategy: str = "halftrend",
    news: News | None = None,
) -> tuple[dict[str, IntradayCandidate], tuple[str, ...], dict[str, dict[str, Any]]]:
    """Every candidate of *day* by symbol, the picked symbols in rank order, and
    per pick what a :data:`MOMENTUM` strategy ranked it on (see :data:`_STRONGEST`).

    The float is the latest one stored, also for a past *day*. *news* is only
    known for today, so a stored day is ranked without it.
    """
    momentum = strategy in MOMENTUM
    rule = _MOMENTUM_PICKS if momentum else _PICKS
    spec = SelectorSpec(scan_time=scan_time, top_k=_STRONGEST if momentum else top_k, **rule)
    candidates = load_intraday_candidates(root, spec, day, day).get(day, [])
    by_symbol = {c.symbol: c for c in candidates}
    picks = rank_intraday_candidates(candidates, spec, day=day).picks
    if not momentum or not picks:
        return by_symbol, picks, {}
    floats = FundamentalsStore(root / "fundamentals").read_many([f"NSE:{s}" for s in picks])
    traded = {
        s: float(by_symbol[s].scan_volume) / known.float_shares * 100
        for s in picks
        if (known := floats.get(f"NSE:{s}")) is not None and known.float_shares
    }
    fresh = news(picks) if news is not None else {}
    # The sort is stable: stocks that tie keep the selector's order.
    order = sorted(picks, key=lambda s: (s not in fresh, -traded.get(s, -1.0)))[:top_k]
    notes = {s: {"float_traded_pct": traded.get(s), "news": fresh.get(s)} for s in order}
    return by_symbol, tuple(order), notes


def rolling_picks(
    root: Path, day: date, top_k: int, until: str | None = None, news: News | None = None
) -> tuple[dict[str, IntradayCandidate], tuple[str, ...], dict[str, dict[str, Any]]]:
    """The momentum picks of every scan of *day* up to *until*, first picked first.

    A stock joins at the first scan that picks it, as it measured then, and stays
    for the day; its note says when under ``picked_at``. Returns
    :func:`select_picks`' shape, with only the picked stocks as candidates.
    """
    by_symbol: dict[str, IntradayCandidate] = {}
    notes: dict[str, dict[str, Any]] = {}
    for scan in ROLLING_SCANS:
        if until is not None and scan > until:
            break
        candidates, symbols, found = select_picks(root, day, scan, top_k, "momentum_flag", news)
        for symbol in symbols:
            if symbol not in by_symbol:
                by_symbol[symbol] = candidates[symbol]
                notes[symbol] = found[symbol] | {"picked_at": scan}
    return by_symbol, tuple(by_symbol), notes


def fresh_headlines(items: list[dict[str, Any]], since: datetime) -> dict[str, str]:
    """The newest headline published after *since* for each symbol the news service tags.

    *items* are ``NewsService.news`` items; their time is epoch seconds or milliseconds.
    """
    fresh: dict[str, tuple[float, str]] = {}
    for item in items:
        stamp = item.get("published_time")
        if not isinstance(stamp, (int, float)) or not item.get("heading"):
            continue
        seconds = stamp / 1000 if stamp > 1e11 else stamp
        if seconds <= since.timestamp():
            continue
        for instrument in item.get("instruments", ()):
            symbol = str(instrument).rpartition(":")[2]
            if seconds > fresh.get(symbol, (0.0, ""))[0]:
                fresh[symbol] = (seconds, str(item["heading"]))
    return {symbol: heading for symbol, (_, heading) in fresh.items()}


def summarise(
    day: date,
    by_symbol: dict[str, IntradayCandidate],
    symbols: tuple[str, ...],
    bars: dict[str, list[Any]],
    records: list[dict[str, Any]],
    *,
    top_k: int,
    scan_time: str,
    entry_start: str,
    capital: int,
    slippage_bps: float,
    day_over: bool = True,
    notes: dict[str, dict[str, Any]] | None = None,
    precomputed_timelines: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """The result of a day from the *records* a pipeline kept and the *bars* it saw.

    ``day_over=False`` marks every position still held ``open``, whatever the time.
    """
    slippage = _slippage(slippage_bps)
    picks = []
    for rank, symbol in enumerate(symbols, start=1):
        c = by_symbol[symbol]
        instrument = Equity.of("NSE", symbol)
        mine = [r for r in records if r["instrument"] == str(instrument.instrument_id)]
        fills = [
            {k: r[k] for k in ("time", "side", "price", "qty", "fee")}
            | {"reason": r.get("exit_kind") or r["reason"]}
            for r in mine
            if not r["rejected"]
        ]
        fills += _close_at_last_bar(fills, bars[symbol][-1], slippage, day_over=day_over)
        picks.append({
            "rank": rank,
            "symbol": symbol,
            "instrument": str(instrument.instrument_id),
            "score": float(abs(c.pre_ret_pct) * c.or_width_pct),
            "pre_ret_pct": float(c.pre_ret_pct),
            "or_width_pct": float(c.or_width_pct),
            "gap_pct": float(c.gap_pct),
            "scan_price": float(c.scan_px),
            "float_traded_pct": (notes or {}).get(symbol, {}).get("float_traded_pct"),
            "news": (notes or {}).get(symbol, {}).get("news"),
            "picked_at": (notes or {}).get(symbol, {}).get("picked_at"),
            "fills": fills,
            "rejected": [
                {k: r[k] for k in ("time", "side", "qty", "reason")} for r in mine if r["rejected"]
            ],
            "trades": sum(f["reason"] in ("entry", "reverse") for f in fills),
            "fees": round(sum(f["fee"] for f in fills), 2),
            "pnl": round(sum(_cash_flow(f) for f in fills), 2),
            "timeline": (
                precomputed_timelines[symbol]
                if precomputed_timelines is not None and symbol in precomputed_timelines
                else _timeline(
                    fills,
                    [
                        b for b in bars[symbol]
                        if b.timestamp >= datetime.combine(day, time.fromisoformat(scan_time))
                    ],
                    slippage,
                )
            ),
        })
    pnl = round(sum(p["pnl"] for p in picks), 2)
    return {
        "day": day,
        "scan_time": scan_time,
        "entry_start": entry_start,
        "capital": capital,
        "capital_per_stock": round(float(Decimal(capital) / top_k), 2),
        "slippage_bps": slippage_bps,
        "candidates": len(by_symbol),
        "picks": picks,
        "trades": sum(p["trades"] for p in picks),
        "fees": round(sum(p["fees"] for p in picks), 2),
        "pnl": pnl,
        "pnl_pct": round(pnl / capital * 100, 3),
        "timeline": _total_timeline([p["timeline"] for p in picks]),
    }


def load_bars(
    symbols: tuple[str, ...], first: date, day: date, until: str | None
) -> dict[str, list[Any]]:
    """Stored session minutes per symbol, from *first* up to *until* on *day*."""
    loader = MarketWindowLoader()
    start = datetime.combine(first, time.min)
    end = (
        datetime.combine(day, time.fromisoformat(until))
        if until
        else datetime.combine(day + timedelta(days=1), time.min)
    )
    return {
        symbol: [
            c
            for c in loader.load(Equity.of("NSE", symbol), Timeframe.M1, start, end).candles
            if c.timestamp < end and c.timestamp.time() <= _LAST_MINUTE
        ]
        for symbol in symbols
    }


def _run(
    bars: dict[str, list[Any]],
    day: date,
    capital: int,
    slippage_bps: float,
    tick_exits: bool,
    **params: Any,
) -> list[dict[str, Any]]:
    from tradex_replay.drivers import run_backtest

    window_start = datetime.combine(day, time.min)
    events = in_order(bars)
    tape = BacktestTape(
        events,
        warmup_count=sum(c.timestamp < window_start for c in events),
        window_start=window_start,
    )
    pipeline = build_day_pipeline(tuple(bars), capital, slippage_bps, tick_exits, **params)
    return run_backtest(pipeline, pipeline.strategy_instances[0], tape).fills


def in_order(bars: dict[str, list[Any]]) -> list[Any]:
    """All *bars* as one tape."""
    return sorted(
        (c for candles in bars.values() for c in candles),
        key=lambda c: (c.timestamp, c.instrument.symbol),
    )


def build_day_pipeline(
    symbols: tuple[str, ...],
    capital: int,
    slippage_bps: float,
    tick_exits: bool,
    *,
    strategy: str = "halftrend",
    entry_starts: dict[str, str] | None = None,
    **params: Any,
) -> Pipeline:
    """One pipeline with its own bus, cash and simulated fills, and a strategy per symbol.

    ``entry_starts`` gives each symbol its own first entry minute, in place of
    the shared ``entry_start``.
    """
    if strategy not in STRATEGIES:
        raise DayRunRefusedError(f"unknown strategy {strategy!r}; choose from {sorted(STRATEGIES)}")
    strategy_id, build = STRATEGIES[strategy]
    strategies = [
        build(
            f"{strategy_id}:{symbol}",
            Equity.of("NSE", symbol),
            **params | ({"entry_start": entry_starts[symbol]} if entry_starts else {}),
        )
        for symbol in symbols
    ]
    limits = RiskLimits(
        max_order_value=UNBOUNDED,
        max_position_value=UNBOUNDED,
        max_orders_per_minute=-1,
        max_daily_loss_amt=UNBOUNDED,
        max_drawdown_pct=UNBOUNDED,
    )
    cash = Decimal(capital)
    return build_pipeline(
        plan=PlanSpec(
            universe=tuple(sorted(str(s.instrument.instrument_id) for s in strategies)),
            screen=None,
            scan=None,
            strategy=StrategySpec(id=strategy_id),
            risk=limits,
            sizing={},
            fill_model="simulated",
        ),
        source=ListEventSource([]),
        order_events=ListEventSource([]),
        clock=SimClock(),
        fill_source=SimulatedFillSource(slippage_model=_slippage(slippage_bps)),
        journal=InMemoryEventStore(),
        limits=limits,
        guards=Guards.memory(),
        on_handler_error="abort",
        opening_cash=Money(amount=cash),
        cash_source=None,
        fees=FeeCalculator(),
        metrics=None,
        bus_threading="plain",
        corporate_actions=None,
        execution=ExecutionKnobs.backtest(tick_exits=tick_exits),
        strategies=strategies,
        # The strategy states its own quantity. The cap sits far above it, or it
        # would cut the exit of a winning trade, worth more than its entry.
        sizer=PositionSizer(
            max_order_value=cash * 10,
            risk_fraction=Decimal(1),
            equity=cash,
            fallback_notional=params["capital_per_stock"],
            label="ticklab",
        ),
        allow_short=True,
    )


def _slippage(bps: float) -> PercentageSlippageModel:
    return PercentageSlippageModel(Decimal(str(bps)) / 10_000)


def _cash_flow(fill: dict[str, Any]) -> float:
    value = fill["price"] * fill["qty"]
    return (value if fill["side"] == "SELL" else -value) - fill["fee"]


def _close_at_last_bar(
    fills: list[dict[str, Any]],
    last: Any,
    slippage: PercentageSlippageModel,
    *,
    day_over: bool = True,
) -> list[dict[str, Any]]:
    """Close or mark, at *last*'s close, the position *fills* leave open."""
    held = sum(f["qty"] if f["side"] == "BUY" else -f["qty"] for f in fills)
    if not held:
        return []
    side = OrderSide.SELL if held > 0 else OrderSide.BUY
    qty = Decimal(str(abs(held)))
    price = slippage.apply(Price(value=last.ohlc.close.value), side, Quantity(value=qty)).value
    fee = FeeCalculator.equity_intraday(side=side, price=price, quantity=qty).total
    return [{
        "time": last.timestamp, "side": side.value.upper(), "price": float(price),
        "qty": float(qty), "fee": float(fee),
        "reason": "eod_exit" if day_over and last.timestamp.time() >= _DAY_DONE else "open",
    }]


def _timeline_point(
    own: list[dict[str, Any]], bar: Any, slippage: PercentageSlippageModel
) -> dict[str, Any]:
    """Net P&L and position at one minute's close from non-``open`` fills *own*."""
    done = [f for f in own if f["time"] < bar.timestamp + timedelta(minutes=1)]
    return {
        "time": bar.timestamp,
        "pnl": round(
            sum(_cash_flow(f) for f in done + _close_at_last_bar(done, bar, slippage)), 2
        ),
        "position": sum(f["qty"] if f["side"] == "BUY" else -f["qty"] for f in done),
    }


def _timeline(
    fills: list[dict[str, Any]], minutes: list[Any], slippage: PercentageSlippageModel
) -> list[dict[str, Any]]:
    """Net P&L and position at each minute's close, an open position priced as closed there."""
    own = [f for f in fills if f["reason"] != "open"]
    return [_timeline_point(own, bar, slippage) for bar in minutes]


def _total_timeline(timelines: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Sum of the picks; one with no bar in a minute keeps its last value."""
    by_time = [{row["time"]: row["pnl"] for row in rows} for rows in timelines]
    latest = [0.0] * len(by_time)
    total = []
    for stamp in sorted(set().union(*by_time)):
        latest = [pnls.get(stamp, last) for pnls, last in zip(by_time, latest, strict=True)]
        total.append({"time": stamp, "pnl": round(sum(latest), 2)})
    return total
