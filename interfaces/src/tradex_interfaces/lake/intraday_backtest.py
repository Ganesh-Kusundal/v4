"""Intraday screener pick replay through the shared backtest driver."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from tradex_interfaces.lake import intraday, store


def run_intraday_screener_backtest(args: dict[str, Any]) -> dict[str, Any]:
    scan_time = intraday.parse_hhmm(args.get("scan_time"), "09:45")
    entry_time = intraday.parse_hhmm(args.get("entry_time"), "09:50")
    exit_time = intraday.parse_hhmm(args.get("exit_time"), "15:15")

    # Strict: the scan reads bars through scan_time inclusive, so an entry on that
    # bar would trade a price the scan had already seen.
    if entry_time <= scan_time:
        return {
            "ok": False,
            "error": "look_ahead_bias",
            "detail": (
                f"entry_time ({entry_time}) must be > scan_time ({scan_time}): the scan "
                "reads bars through scan_time, so entry on that bar is look-ahead."
            ),
        }
    if exit_time <= entry_time:
        return {
            "ok": False,
            "error": "invalid_window",
            "detail": (
                f"exit_time ({exit_time}) must be > entry_time ({entry_time})."
            ),
        }

    lookback_days = max(5, min(180, int(args.get("lookback_days", 30) or 30)))
    vol_lookback = max(3, min(60, int(args.get("vol_lookback_days", 14) or 14)))
    above_sma_days = (
        int(args["above_sma_days"])
        if args.get("above_sma_days") is not None
        else None
    )
    direction = (
        "short" if str(args.get("direction", "long")).lower() == "short" else "long"
    )
    if direction == "short":
        # The driver strategies behind this route are long-only; a short
        # backtest must be refused explicitly, never silently inverted into
        # long trades under a "short" label (W4A T6 fix round).
        return {
            "ok": False,
            "error": "unsupported_direction",
            "detail": (
                "direction='short' is not supported by the driver-backed "
                "backtest (driver strategies are long-only); "
                "use direction='long'"
            ),
        }
    rank_by = str(args.get("rank_by", "rel_vol")).lower()
    if (bad := intraday.invalid_rank_by(rank_by)) is not None:
        return bad
    top_k = max(1, min(20, int(args.get("top_k_per_day", 5) or 5)))
    min_price = max(1.0, float(args.get("min_price", 50) or 50))
    max_price = (
        float(args["max_price"]) if args.get("max_price") is not None else None
    )
    stop_loss_pct = (
        float(args["stop_loss_pct"])
        if args.get("stop_loss_pct") is not None
        else None
    )
    target_pct = (
        float(args["target_pct"]) if args.get("target_pct") is not None else None
    )

    total_hist_days = (
        int(lookback_days * 1.65)
        + max(vol_lookback, above_sma_days or 20) * 2
        + 20
    )
    months_needed = max(2, min(12, int(total_hist_days / 28) + 2))
    recent_files, universe_count = store.recent_parquet_files(
        months_back=months_needed
    )
    expected_date_str, _ = store.gap_metadata(None)
    if not recent_files:
        return {"ok": False, "error": "empty_datalake", "universe_count": universe_count}

    # --- Driver path (W4A T6): candidate picks still come from the shared
    # screener CTEs (same builder the run-screener route uses), but the old
    # backtest CTEs (trade_window/trade_entry/trade_triggers with inline
    # stop/target CASE expressions) are gone. Each picked symbol is replayed
    # through the W3A BacktestEngine (bracket_breakout via the chart
    # factories); fills become the sample trades the metrics block below
    # aggregates. ``direction="short"`` was refused above: the driver
    # strategies are long-only and must not invert silently.
    ctes = intraday.build_intraday_screener_ctes(
        scan_time=scan_time,
        vol_lookback_days=vol_lookback,
        above_sma_days=above_sma_days,
        gap_min_pct=(
            float(args["gap_min_pct"])
            if args.get("gap_min_pct") is not None
            else None
        ),
        gap_max_pct=(
            float(args["gap_max_pct"])
            if args.get("gap_max_pct") is not None
            else None
        ),
        pre_ret_min_pct=(
            float(args["pre_ret_min_pct"])
            if args.get("pre_ret_min_pct") is not None
            else None
        ),
        pre_ret_max_pct=(
            float(args["pre_ret_max_pct"])
            if args.get("pre_ret_max_pct") is not None
            else None
        ),
        rel_vol_min=(
            float(args["rel_vol_min"])
            if args.get("rel_vol_min") is not None
            else None
        ),
        rel_vol_max=(
            float(args["rel_vol_max"])
            if args.get("rel_vol_max") is not None
            else None
        ),
        close_pos_min=(
            float(args["close_pos_min"])
            if args.get("close_pos_min") is not None
            else None
        ),
        min_price=min_price,
        max_price=max_price,
        direction=direction,
        rank_by=rank_by,
    )


    cat, svc = store.service_for_files(recent_files)
    try:
        sql = f"""
        {ctes},
        eval_days AS (
            SELECT dt
            FROM scan_agg
            GROUP BY dt
            HAVING count(*) >= {max(25, universe_count // 4)}
            ORDER BY dt DESC
            LIMIT {lookback_days}
        ),
        picks AS (
            SELECT f.*
            FROM filtered f
            JOIN eval_days ed ON f.dt = ed.dt
            WHERE f.day_rank <= {top_k}
        )
        SELECT
            symbol,
            dt::VARCHAR AS date,
            day_rank,
            gap_pct,
            pre_ret_pct,
            rel_vol
        FROM picks
        ORDER BY dt ASC, day_rank ASC
        """
        cur = svc.execute(sql, limit=store.LAKE_ROW_CAP, require_complete=True)
        cols = cur.columns
        pick_rows = [dict(zip(cols, r)) for r in cur.rows]

        meta = svc.execute(
            """
            SELECT
                max(timestamp)::DATE::VARCHAR AS data_max_date,
                min(dt)::VARCHAR AS start_date,
                max(dt)::VARCHAR AS end_date,
                count(*)::INTEGER AS eval_day_count
            FROM (
                SELECT timestamp::DATE AS dt, max(timestamp) AS timestamp
                FROM ohlcv_raw
                GROUP BY dt
                HAVING count(DISTINCT symbol) >= ?
                ORDER BY dt DESC
                LIMIT ?
            )
            """,
            [max(25, universe_count // 4), lookback_days],
        ).rows
        meta_row = meta[0] if meta else None
        data_max_date = str(meta_row[0]) if meta_row and meta_row[0] else None
        period_start = str(meta_row[1]) if meta_row and meta_row[1] else None
        period_end = str(meta_row[2]) if meta_row and meta_row[2] else None
        eval_day_count = (
            int(meta_row[3]) if meta_row and meta_row[3] else lookback_days
        )
        _, has_gap = store.gap_metadata(period_end or data_max_date)

        # Replay each pick on its own day's minute bars: buy at entry_time,
        # leave at the stop, the target or exit_time. One engine run per pick,
        # so every pick is sized against the same capital.
        from datetime import datetime as _dt
        from datetime import time as _time

        from tradex_domain.enums import Timeframe as _Timeframe
        from tradex_domain.instruments import Equity as _Equity
        from tradex_strategy.extensions.strategies.timed_bracket import (
            TimedBracketStrategy,
        )

        from tradex_interfaces import backtest_support

        enriched_trades: list[dict[str, Any]] = []
        # Every trade with its clock times and how far price ran while it was held;
        # returned only when the caller asks (``all_trades``), so the sampled
        # report keeps its shape.
        full_trades: list[dict[str, Any]] = []
        all_rets: list[float] = []
        by_day: dict[str, list[float]] = {}
        unprotected = 0
        for pick in pick_rows:
            symbol, day = str(pick["symbol"]), str(pick["date"])
            instrument = _Equity.of("NSE", symbol)
            day_start = _dt.fromisoformat(day)
            strategy = TimedBracketStrategy(
                "intraday_screener",
                instrument,
                _time.fromisoformat(entry_time),
                _time.fromisoformat(exit_time),
                stop_loss_pct=stop_loss_pct,
                target_pct=target_pct,
            )
            try:
                candles = backtest_support.backtest_candles(
                    instrument, _Timeframe.M1, day_start, day_start + timedelta(days=1)
                )
                if not candles:
                    continue
                # Twice the engine's 100,000 order cap: an order sized at the
                # cap must not fail the cash check on its fee. Returns are per
                # trade, so the spare cash changes no number.
                result = backtest_support.backtest_engine(200_000).run(strategy, candles)
            except Exception:
                # One pick the driver cannot price fails its own leg, not the
                # whole backtest; it is counted under picks_not_traded.
                continue
            fills = [f for f in result.fills if not f.get("rejected")]
            if not fills:
                continue  # e.g. one share costs more than the order cap
            entry_px, qty = float(fills[0]["price"]), float(fills[0]["qty"])
            if entry_px <= 0 or qty <= 0:
                continue
            timed_out = any(s.reason == "time_exit" for s in strategy.signals)
            # The engine drops levels the fill price already sits outside of
            # (an open that jumped past the target); such a trade ran bare.
            if (stop_loss_pct or target_pct) and fills[0].get("stop") is None:
                unprotected += 1
            if len(fills) > 1:
                exit_px = float(fills[1]["price"])
                exit_at = fills[1]["time"]
                stop = fills[1].get("stop")
                exit_reason = (
                    "TIME"
                    if timed_out
                    # The engine flattens every position at its square-off time;
                    # an exit_time after that is never reached.
                    else "SQUARE_OFF"
                    if fills[1].get("reason") == "square_off"
                    else "SL"
                    if stop is not None and exit_px <= float(stop)
                    else "TP"
                )
            else:
                # The session's bars ended before the exit could fill (a day
                # recorded only to 15:14): mark out at the last recorded close.
                exit_px = float(candles[-1].ohlc.close.value)
                exit_at = candles[-1].timestamp
                exit_reason = "TIME"
            net_ret = (
                (exit_px - entry_px) * qty - float(result.total_fees)
            ) / (entry_px * qty)
            all_rets.append(net_ret)
            by_day.setdefault(day, []).append(net_ret)
            held = [
                c for c in candles if fills[0]["time"] <= c.timestamp <= exit_at
            ] or candles[-1:]
            best = max(float(c.ohlc.high.value) for c in held)
            worst = min(float(c.ohlc.low.value) for c in held)
            enriched_trades.append(
                {
                    "date": day,
                    "symbol": symbol,
                    "side": "BUY",
                    "entry_px": round(entry_px, 2),
                    "exit_px": round(exit_px, 2),
                    "exit_reason": exit_reason,
                    "ret_pct": round(net_ret * 100.0, 2),
                    "gap_pct": float(pick.get("gap_pct") or 0.0),
                    "pre_ret_pct": float(pick.get("pre_ret_pct") or 0.0),
                    "rel_vol": float(pick.get("rel_vol") or 0.0),
                }
            )
            full_trades.append(
                {
                    **enriched_trades[-1],
                    "entry_at": fills[0]["time"].strftime("%H:%M"),
                    "exit_at": exit_at.strftime("%H:%M"),
                    # Gross, against the entry fill: the furthest price ran for
                    # and against the trade while it was open.
                    "best_pct": round((best / entry_px - 1.0) * 100.0, 2),
                    "worst_pct": round((worst / entry_px - 1.0) * 100.0, 2),
                }
            )
        enriched_trades.sort(key=lambda t: (t["date"], t["symbol"]))
        full_trades.sort(key=lambda t: (t["date"], t["symbol"]))

        initial_capital = 100_000.0
        equity = initial_capital
        peak = initial_capital
        max_dd = 0.0
        equity_curve: list[dict[str, Any]] = []
        daily_rets: list[float] = []

        for d_str in sorted(by_day.keys()):
            rets = by_day[d_str]
            day_ret = sum(rets) / len(rets)
            equity *= 1.0 + day_ret
            if equity > peak:
                peak = equity
            dd = (equity - peak) / peak
            if dd < max_dd:
                max_dd = dd
            daily_rets.append(day_ret)
            equity_curve.append(
                {
                    "time": d_str,
                    "equity": round(equity, 2),
                    "drawdown": round(dd, 5),
                }
            )

        total_trades = len(all_rets)
        wins = sum(1 for r in all_rets if r > 0)
        gross_win = sum(r for r in all_rets if r > 0)
        gross_loss = abs(sum(r for r in all_rets if r < 0))
        profit_factor = (
            round(gross_win / gross_loss, 2)
            if gross_loss > 1e-9
            else (99.0 if gross_win > 0 else 0.0)
        )
        total_return = (equity - initial_capital) / initial_capital
        n_days = max(1, len(daily_rets))
        years = max(1 / 252, eval_day_count / 252.0)
        ann_ret = (
            (1.0 + total_return) ** (1.0 / years) - 1.0
            if total_return > -0.99
            else -0.99
        )
        mean_d = sum(daily_rets) / n_days if daily_rets else 0.0
        var_d = (
            sum((r - mean_d) ** 2 for r in daily_rets) / max(1, n_days - 1)
            if len(daily_rets) > 1
            else 0.0
        )
        ann_vol = (var_d * 252.0) ** 0.5
        sharpe = (ann_ret - 0.04) / ann_vol if ann_vol > 1e-6 else 0.0
        sorted_rets = sorted(all_rets)
        median_ret = sorted_rets[total_trades // 2] if total_trades else 0.0
        best_trade = max(
            enriched_trades, key=lambda x: x["ret_pct"], default=None
        )
        worst_trade = min(
            enriched_trades, key=lambda x: x["ret_pct"], default=None
        )

        return {
            **({"trades": full_trades} if args.get("all_trades") else {}),
            "ok": True,
            "source": "datalake",
            "universe_count": universe_count,
            "period": {
                "start_date": period_start,
                "end_date": period_end,
                "trading_days_evaluated": eval_day_count,
                "days_with_signals": len(by_day),
                "picks": len(pick_rows),
                "picks_not_traded": len(pick_rows) - len(all_rets),
                "trades_without_levels": unprotected,
            },
            "rules": {
                "scan_time": scan_time,
                "entry_time": entry_time,
                "exit_time": exit_time,
                "direction": direction,
                "top_k_per_day": top_k,
                "vol_lookback_days": vol_lookback,
                "stop_loss_pct": stop_loss_pct,
                "target_pct": target_pct,
                "driver_strategy": "timed_bracket",
                "entry_exit_times_applied": True,
                # Fills carry the engine's slippage and returns are net of its
                # fees; the requested slippage_bps is not added on top.
                "slippage_bps_per_side": float(backtest_support.BACKTEST_SLIPPAGE_BPS),
                "fees_included": True,
            },
            "metrics": {
                "final_value": round(equity, 2),
                "total_return": round(total_return, 4),
                "annual_return": round(ann_ret, 4),
                "max_drawdown": round(max_dd, 4),
                "sharpe": round(sharpe, 3),
                "volatility": round(ann_vol, 4),
                "win_rate": round(wins / total_trades, 4) if total_trades else 0.0,
                "profit_factor": profit_factor,
                "trade_count": total_trades,
                "avg_trade_ret_pct": round(
                    (sum(all_rets) / total_trades) * 100.0, 2
                )
                if total_trades
                else 0.0,
                "median_trade_ret_pct": round(median_ret * 100.0, 2),
            },
            "best_trade": best_trade,
            "worst_trade": worst_trade,
            "equity_curve": equity_curve,
            "sample_trades": enriched_trades[-25:],
            "data_max_date": data_max_date,
            "expected_last_closed_date": expected_date_str,
            "has_gap": has_gap,
        }
    finally:
        cat.close()


_INTRADAY_BUCKET_MINUTES: dict[str, int] = {"1m": 1, "5m": 5, "15m": 15}
