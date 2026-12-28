"""Run one stored day of tick lab: pick stocks at the scan time, trade them, report.

Every pick gets its own strategy instance; all of them share one pipeline and
one cash account, the same pipeline backtest, replay, paper and live use.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from tradex_application.backtest_runs import BacktestTape
from tradex_application.pipeline import ExecutionKnobs, Guards, ListEventSource, build_pipeline
from tradex_domain import OrderSide, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.plan import PlanSpec
from tradex_domain.risk_budget import UNBOUNDED, RiskLimits
from tradex_domain.selector import SelectorSpec, rank_intraday_candidates
from tradex_domain.strategy import StrategySpec
from tradex_domain.value_objects import Money, Price, Quantity
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.recovery import InMemoryEventStore
from tradex_execution.slippage import PercentageSlippageModel
from tradex_market_data.intraday_selector import load_intraday_candidates, stored_trading_days
from tradex_market_data.paths import datalake_root
from tradex_market_data.window_loader import MarketWindowLoader
from tradex_strategy.core.sizing import PositionSizer
from tradex_strategy.extensions.strategies.halftrend_momentum import HalfTrendMomentumStrategy

from tradex_runtime.clocks import SimClock

#: Earlier sessions fed to the indicators; the strategy needs at least two.
WARMUP_DAYS = 9
_DEFAULT_ENTRY_START = "09:50"
_LAST_MINUTE = time(15, 29)
#: The strategy's end-of-day exit is decided here; a day whose bars stop sooner is unfinished.
_DAY_DONE = time(15, 14)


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
) -> dict[str, Any]:
    """Pick and trade one stored day.

    ``stop_pct`` and ``target_pct`` (percent, both or neither) protect every
    entry. ``tick_exits`` checks them on each bar's modelled ticks, not once a bar.
    ``until`` (``HH:MM``) hides the day's bars from that minute on, as if it were now.

    Returns the picks with their features, fills, P&L and P&L per minute, and the
    day total. A position still open at the last bar is marked there with a closing
    fill, ``open`` before 15:14 and ``eod_exit`` after.
    Times are naive IST, as stored.
    """
    if entry_start is not None and entry_start < scan_time:
        raise DayRunRefusedError(
            "entry_start must not be before scan_time: the picks are not known yet"
        )
    # A scan later than the usual first entry moves the first entry with it.
    first_entry = entry_start or max(_DEFAULT_ENTRY_START, scan_time)
    if until is not None and until < first_entry:
        raise DayRunRefusedError(f"until must not be before the first entry at {first_entry}")
    root = datalake_root()
    days = stored_trading_days(root)
    if day not in days:
        raise DayRunRefusedError(f"the lake has no bars for {day}")

    spec = SelectorSpec(
        scan_time=scan_time, rank_by="abs_morn_x_or", top_k=top_k, direction="both",
        min_price=Decimal(0), above_sma_days=None, rel_vol_min=None,
    )
    candidates = load_intraday_candidates(root, spec, day, day).get(day, [])
    by_symbol = {c.symbol: c for c in candidates}
    symbols = rank_intraday_candidates(candidates, spec, day=day).picks

    per_stock = Decimal(capital) / top_k
    slippage = PercentageSlippageModel(Decimal(str(slippage_bps)) / 10_000)
    at = days.index(day)
    bars = _load_bars(symbols, days[max(0, at - WARMUP_DAYS)], day, until)
    records = (
        _run(
            bars,
            day,
            capital,
            slippage,
            tick_exits,
            capital_per_stock=per_stock,
            entry_start=first_entry,
            max_trades=max_trades,
            flip=flip,
            stop_pct=stop_pct,
            target_pct=target_pct,
        )
        if symbols
        else []
    )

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
        fills += _close_at_last_bar(fills, bars[symbol][-1], slippage)
        picks.append({
            "rank": rank,
            "symbol": symbol,
            "instrument": str(instrument.instrument_id),
            "score": float(abs(c.pre_ret_pct) * c.or_width_pct),
            "pre_ret_pct": float(c.pre_ret_pct),
            "or_width_pct": float(c.or_width_pct),
            "gap_pct": float(c.gap_pct),
            "scan_price": float(c.scan_px),
            "fills": fills,
            "rejected": [
                {k: r[k] for k in ("time", "side", "qty", "reason")} for r in mine if r["rejected"]
            ],
            "trades": sum(f["reason"] in ("entry", "reverse") for f in fills),
            "fees": round(sum(f["fee"] for f in fills), 2),
            "pnl": round(sum(_cash_flow(f) for f in fills), 2),
            "timeline": _timeline(
                fills,
                [
                    b for b in bars[symbol]
                    if b.timestamp >= datetime.combine(day, time.fromisoformat(scan_time))
                ],
                slippage,
            ),
        })
    pnl = round(sum(p["pnl"] for p in picks), 2)
    return {
        "day": day,
        "scan_time": scan_time,
        "entry_start": first_entry,
        "capital": capital,
        "capital_per_stock": round(float(per_stock), 2),
        "slippage_bps": slippage_bps,
        "candidates": len(candidates),
        "picks": picks,
        "trades": sum(p["trades"] for p in picks),
        "fees": round(sum(p["fees"] for p in picks), 2),
        "pnl": pnl,
        "pnl_pct": round(pnl / capital * 100, 3),
        "timeline": _total_timeline([p["timeline"] for p in picks]),
    }


def _load_bars(
    symbols: tuple[str, ...], first: date, day: date, until: str | None
) -> dict[str, list[Any]]:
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
    slippage: PercentageSlippageModel,
    tick_exits: bool,
    **params: Any,
) -> list[dict[str, Any]]:
    from tradex_replay.drivers import run_backtest

    window_start = datetime.combine(day, time.min)
    events = sorted(
        (c for candles in bars.values() for c in candles),
        key=lambda c: (c.timestamp, c.instrument.symbol),
    )
    tape = BacktestTape(
        events,
        warmup_count=sum(c.timestamp < window_start for c in events),
        window_start=window_start,
    )
    strategies = [
        HalfTrendMomentumStrategy(
            f"halftrend_momentum:{symbol}",
            Equity.of("NSE", symbol),
            **params,
        )
        for symbol in bars
    ]
    limits = RiskLimits(
        max_order_value=UNBOUNDED,
        max_position_value=UNBOUNDED,
        max_orders_per_minute=-1,
        max_daily_loss_amt=UNBOUNDED,
        max_drawdown_pct=UNBOUNDED,
    )
    cash = Decimal(capital)
    pipeline = build_pipeline(
        plan=PlanSpec(
            universe=tuple(sorted(str(s.instrument.instrument_id) for s in strategies)),
            screen=None,
            scan=None,
            strategy=StrategySpec(id="halftrend_momentum"),
            risk=limits,
            sizing={},
            fill_model="simulated",
        ),
        source=ListEventSource([]),
        order_events=ListEventSource([]),
        clock=SimClock(),
        fill_source=SimulatedFillSource(slippage_model=slippage),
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
    return run_backtest(pipeline, strategies[0], tape).fills


def _cash_flow(fill: dict[str, Any]) -> float:
    value = fill["price"] * fill["qty"]
    return (value if fill["side"] == "SELL" else -value) - fill["fee"]


def _close_at_last_bar(
    fills: list[dict[str, Any]], last: Any, slippage: PercentageSlippageModel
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
        "reason": "eod_exit" if last.timestamp.time() >= _DAY_DONE else "open",
    }]


def _timeline(
    fills: list[dict[str, Any]], minutes: list[Any], slippage: PercentageSlippageModel
) -> list[dict[str, Any]]:
    """Net P&L and position at each minute's close, an open position priced as closed there."""
    own = [f for f in fills if f["reason"] != "open"]
    rows = []
    for bar in minutes:
        done = [f for f in own if f["time"] < bar.timestamp + timedelta(minutes=1)]
        rows.append({
            "time": bar.timestamp,
            "pnl": round(
                sum(_cash_flow(f) for f in done + _close_at_last_bar(done, bar, slippage)), 2
            ),
            "position": sum(f["qty"] if f["side"] == "BUY" else -f["qty"] for f in done),
        })
    return rows


def _total_timeline(timelines: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Sum of the picks; one with no bar in a minute keeps its last value."""
    by_time = [{row["time"]: row["pnl"] for row in rows} for rows in timelines]
    latest = [0.0] * len(by_time)
    total = []
    for stamp in sorted(set().union(*by_time)):
        latest = [pnls.get(stamp, last) for pnls, last in zip(by_time, latest, strict=True)]
        total.append({"time": stamp, "pnl": round(sum(latest), 2)})
    return total
