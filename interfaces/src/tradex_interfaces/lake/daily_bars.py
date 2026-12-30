"""Partition-pruned daily bars from the lake for simulations and overview."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from tradex_interfaces.lake import store


def load_daily_bars_batch(
    symbols_raw: list[str], limit_days: int, end_date: str | None
) -> dict[str, list[dict[str, Any]]]:
    """Fast partition-pruned daily bar load for multiple symbols in one DuckDB scan."""
    raw_to_lake: dict[str, str] = {}
    valid_lake_syms: list[str] = []
    seen_lake: set[str] = set()
    ohlcv_base = store.ohlcv_base_path()
    for raw in symbols_raw:
        lake = store.normalize_lake_symbol(raw)
        if not lake or not re.fullmatch(r"[A-Z0-9.\-&]+", lake):
            continue
        if not (ohlcv_base / f"symbol={lake}").is_dir():
            continue
        raw_to_lake[raw] = lake
        if lake not in seen_lake:
            seen_lake.add(lake)
            valid_lake_syms.append(lake)

    if not valid_lake_syms:
        return {raw: [] for raw in symbols_raw}

    from duck_analytics.config import months_between

    months_back = max(3, min(48, int((int(limit_days) * 1.6) / 28) + 2))
    today = date.today()
    first = today.year * 12 + today.month - months_back  # 0-based month index
    months = months_between(date(first // 12, first % 12 + 1, 1), today)
    try:
        cat, svc = store.make_query_service(symbols=tuple(valid_lake_syms), months=months)
    except FileNotFoundError:
        return {raw: [] for raw in symbols_raw}
    try:
        where_end = f"AND timestamp::DATE <= DATE '{end_date}'" if end_date else ""
        sql = f"""
        WITH daily AS (
            SELECT
                symbol,
                timestamp::DATE AS dt,
                round(first(open ORDER BY timestamp), 4) AS open,
                round(max(high), 4) AS high,
                round(min(low), 4) AS low,
                round(last(close ORDER BY timestamp), 4) AS close,
                round(sum(volume), 2) AS volume,
                row_number() OVER (PARTITION BY symbol ORDER BY timestamp::DATE DESC) AS rn_desc
            FROM ohlcv_raw
            WHERE 1=1 {where_end}
            GROUP BY symbol, dt
        )
        SELECT symbol, dt::VARCHAR AS time, open, high, low, close, volume
        FROM daily
        WHERE rn_desc <= {int(limit_days)}
        ORDER BY symbol ASC, dt ASC
        """
        # The service's hard cap, and an error past it: a silently truncated
        # series would shorten some symbol's history.
        res = svc.execute(sql, limit=50_000, require_complete=True)
        by_lake: dict[str, list[dict[str, Any]]] = {s: [] for s in valid_lake_syms}
        for sym, time_str, o, h, low, c, v in res.rows:
            if o is None or c is None:
                continue
            by_lake.setdefault(str(sym), []).append(
                {
                    "time": str(time_str),
                    "open": float(o),
                    "high": float(h),
                    "low": float(low),
                    "close": float(c),
                    "volume": float(v or 0),
                }
            )
        return {raw: by_lake.get(raw_to_lake.get(raw, ""), []) for raw in symbols_raw}
    finally:
        cat.close()


def load_daily_bars(
    symbol_raw: str, limit_days: int, end_date: str | None
) -> list[dict[str, Any]]:
    """Daily bars through partition-pruned DuckDB read, falling back to full catalog if older."""
    if not end_date and int(limit_days) <= 900:
        fast = load_daily_bars_batch([symbol_raw], limit_days, None).get(symbol_raw, [])
        if fast:
            return fast
    sym = store.normalize_lake_symbol(symbol_raw)
    if not sym or not re.fullmatch(r"[A-Z0-9.\-&]+", sym):
        return []
    sym_dir = store.ohlcv_base_path() / f"symbol={sym}"
    if not sym_dir.is_dir():
        return []
    start_year = max(2020, store.now().year - max(1, (limit_days // 220) + 2))
    cat, svc = store.make_query_service(symbols=(sym,))
    try:
        where_end = f"AND timestamp::DATE <= DATE '{end_date}'" if end_date else ""
        sql = f"""
        SELECT time, open, high, low, close, volume
        FROM (
            SELECT
                timestamp::DATE::VARCHAR AS time,
                round(first(open ORDER BY timestamp), 4) AS open,
                round(max(high), 4) AS high,
                round(min(low), 4) AS low,
                round(last(close ORDER BY timestamp), 4) AS close,
                round(sum(volume), 2) AS volume,
                timestamp::DATE AS dt
            FROM ohlcv
            WHERE symbol = '{sym}' AND year >= {start_year} {where_end}
            GROUP BY dt
            ORDER BY dt DESC
            LIMIT {int(limit_days)}
        )
        ORDER BY dt ASC
        """
        res = svc.execute(sql, limit=int(limit_days))
        return [
            {
                "time": str(row[0]),
                "open": float(row[1]),
                "high": float(row[2]),
                "low": float(row[3]),
                "close": float(row[4]),
                "volume": float(row[5] or 0),
            }
            for row in res.rows
            if row[1] is not None and row[4] is not None
        ]
    finally:
        cat.close()


def daily_candles(bars: list[dict[str, Any]], instrument: Any) -> list[Any]:
    """Lake daily bar dicts -> domain D1 candles for the backtest driver."""
    from tradex_domain.enums import Timeframe
    from tradex_domain.market import OHLC, Candle
    from tradex_domain.value_objects import Price, Quantity

    candles: list[Any] = []
    for bar in bars:
        day = date.fromisoformat(str(bar["time"])[:10])

        def _price(value: Any) -> Price:
            return Price(Decimal(str(value)))

        candles.append(
            Candle(
                instrument=instrument,
                timeframe=Timeframe.D1,
                ohlc=OHLC(
                    open=_price(bar["open"]),
                    high=_price(bar["high"]),
                    low=_price(bar["low"]),
                    close=_price(bar["close"]),
                ),
                volume=Quantity(Decimal(str(bar.get("volume") or 0))),
                timestamp=datetime(day.year, day.month, day.day),
            )
        )
    return candles
