"""ParityEngine — causal port of v2 IntradaySession's decision loop.

Same primitives (IndicatorSession, profile conditions, ledger, fill
helpers), same ordering, same quirks — but fed one closed 5m bar at a
time by any driver, with the 1m tape supplied per call. The driver owns
causality: it only feeds a bar once the T+6 reference data exists.

Differences vs IntradaySession (all deliberate):
  - trade_day is explicit (live can't infer it from a fixed frame)
  - fallback next-open resolved from the 1m tape / caller, not iloc[i+1]
  - _eod_exit is a separate driver-called step, never implicit
  - indicator session runs strict (precompute=False) for live parity;
    replay may pass precompute=True + full template for exact v2 parity
"""
from __future__ import annotations

from dataclasses import replace

import pandas as pd

from core.clock import SESSION_MINUTES, in_entry_window
from broker.ledger import close_long, close_short, open_long, open_short
from broker.money import round_money, round_to_tick
from execution.engine_contracts import (
    _flip_reverse_ok,
    _in_entry_window,
    _profile_should_buy,
    _profile_should_short,
    _update_trailing_v1,
)
from execution.fills import (
    fill_at_signal,
    get_next_minute_price_after_candle_close,
    last_traded_price,
)
from indicators.session import IndicatorSession
from strategy.profile import get_profile
from strategy.risk import Side


def _norm_txns(txns):
    return [{k: v for k, v in t.items() if k != "SysTime"} for t in txns]


from core.clock import ENTRY_START as _DEFAULT_ENTRY_START  # captured before any patch


class ParityEngine:
    def __init__(self, *, investment: float, candles: int = 30,
                 profile_name: str = "halftrend", use_tsl: bool = True,
                 entry_start: str | None = None,
                 max_trades_per_day: int = 4,
                 max_trades_on_loss_day: int = 3,
                 position_size_pct: float = 0.95,
                 trailing_stop_atr_mult: float = 2.0,
                 disable_reverse_after_loss: bool = True,
                 max_daily_loss_pct: float = 0.05,
                 trade_day, indicator_template: pd.DataFrame | None = None,
                 precompute_indicators: bool = False):
        prof = get_profile(profile_name)
        if not use_tsl:
            prof = replace(prof, use_tsl=False)
        self.prof = prof
        # identical module patch the v2sim worker applies; always applied (default
        # restored when entry_start is None) so one replay cannot leak its start
        # time into the next one in a long-lived process.
        # shortcut: module globals, so engines with different entry_start must not
        # run concurrently in one process (serve_ui serialises them); pass the
        # start time through the profile if that is ever needed.
        import core.clock as _cc
        import execution.engine_contracts as _ec
        import strategy.halftrend_conditions as _hc
        import strategy.enhanced_conditions as _en
        _es = str(entry_start) if entry_start else _DEFAULT_ENTRY_START
        for _m in (_cc, _ec, _en):
            _m.ENTRY_START = _es
        _hc.PULLBACK_ENTRY_AFTER = _es
        self.candles = candles
        self.warmup = int((SESSION_MINUTES + candles) / 5)
        self.trade_day = pd.Timestamp(trade_day).date() \
            if not isinstance(trade_day, type(pd.Timestamp.now().date())) else trade_day
        self.max_trades_per_day = max_trades_per_day
        self.max_trades_on_loss_day = max_trades_on_loss_day
        self.position_size_pct = position_size_pct
        self.trailing_stop_atr_mult = trailing_stop_atr_mult
        self.disable_reverse_after_loss = disable_reverse_after_loss
        self.max_daily_loss_pct = max_daily_loss_pct
        self._m1 = None
        if indicator_template is None:
            indicator_template = pd.DataFrame(
                {c: pd.Series(dtype="float64")
                 for c in ("Open", "High", "Low", "Close", "Volume")})
        self._ind = IndicatorSession(
            indicator_template, precompute=precompute_indicators)
        self._reset_state(investment)

    # ---- state (mirrors IntradaySession._reset_state) ----
    def _reset_state(self, investment: float) -> None:
        self.in_trade = False
        self.in_short = False
        self.buy_price = 0.0
        self.short_price = 0.0
        self.total_profit = 0.0
        self.cumulative_profit = 0.0
        self.max_drawdown = investment * 0.1
        self.transactions: list[dict] = []
        self.highest_price = 0.0
        self.lowest_price = float("inf")
        self.final_investment = round_money(investment)
        self.stop_loss_multiplier = 1
        self.take_profit_multiplier = 4
        self.quantity = 0
        self.buy_brokerage = 0.0
        self.short_brokerage = 0.0
        self.trailing_stop_loss = 0.0
        self.had_entry_today = False
        self.pending_first_entry: Side | None = None
        self._halted = False
        self.trade_count = 0
        self._has_loss_today = False
        self._last_bar5 = None
        self._fed = 0

    # ---- risk gates (verbatim ports) ----
    def _can_take_trade(self) -> bool:
        if self._halted:
            return False
        if self.cumulative_profit <= -self.max_daily_loss_pct * self.final_investment:
            self._halted = True
            return False
        effective_max = (self.max_trades_on_loss_day if self._has_loss_today
                         else self.max_trades_per_day)
        if self.trade_count >= effective_max:
            return False
        return True

    def _record_trade_result(self, profit: float) -> None:
        self.trade_count += 1
        if profit < 0:
            self._has_loss_today = True

    def _apply_close(self, result, signal: str) -> None:
        self.transactions.append(result.transaction)
        self.final_investment = result.final_investment
        self.cumulative_profit = result.cumulative_profit
        self.total_profit = result.total_profit
        profit = float(result.transaction.get("Profit", 0.0))
        self._record_trade_result(profit)
        if signal == "Sell":
            self.in_trade = result.in_position
        elif signal == "Cover":
            self.in_short = result.in_position
        if self.cumulative_profit <= -self.max_drawdown:
            self._halted = True

    # ---- feed ----
    def set_m1(self, m1: pd.DataFrame) -> None:
        """Current 1m tape view (replay: full df; live: bars seen so far)."""
        self._m1 = m1

    def _fallback_open(self, current_time, signal_close: float) -> float:
        """v2 uses next 5m bar's Open; equivalent = 1m open at label+1min."""
        if self._m1 is not None:
            ts = current_time + pd.Timedelta(minutes=1)
            try:
                row = self._m1.loc[ts]
                if isinstance(row, pd.DataFrame):
                    row = row.iloc[0]
                v = float(row["Open"])
                if v == v:
                    return v
            except (KeyError, TypeError, ValueError):
                pass
        return float(signal_close)

    def on_bar5(self, bar: pd.Series, next_open: float | None = None) -> None:
        """Process one closed 5m bar. bar.name = bucket label Timestamp."""
        self._last_bar5 = bar
        self._fed += 1
        try:
            temp_rows = self._ind.append(bar)
        except Exception:
            return
        if self._ind.length < self.warmup:
            return
        causal = temp_rows
        rows = temp_rows[temp_rows.index.date == self.trade_day]
        if rows.empty:
            return
        current_time = temp_rows.index[-1]
        signal_close = float(rows["Close"].iloc[-1])
        fallback = (float(next_open) if next_open is not None
                    else self._fallback_open(current_time, signal_close))
        ltp = fill_at_signal(
            self._m1, current_time, signal_close, fallback,
            max_slippage_pct=self.prof.max_slippage_pct,
            use_slippage_guard=False,
        )
        if ltp is None:
            ltp = last_traded_price(
                get_next_minute_price_after_candle_close(self._m1, current_time),
                fallback,
            )
        atr = float(rows["ATR"].iloc[-1])
        if self.in_trade:
            if self._handle_long_bar(temp_rows, rows, causal, current_time,
                                     signal_close, fallback, ltp, atr):
                return
        if self.in_short:
            if self._handle_short_bar(temp_rows, rows, causal, current_time,
                                      signal_close, fallback, ltp, atr):
                return
        self._try_entry(temp_rows, rows, causal, current_time,
                        signal_close, fallback, atr)

    # ---- position handlers (verbatim ports of _handle_*_bar) ----
    def _handle_long_bar(self, temp_rows, rows, causal, current_time,
                         signal_close, fallback, ltp, atr) -> bool:
        prof = self.prof
        if prof.use_tsl and prof.tsl_guarded_exit_long(rows, self.trailing_stop_loss):
            result = close_long(
                # exit is decided at bar close, so fill at the T+6 open like entries, not at the stop level
                current_time, ltp, self.buy_price,
                self.quantity, self.buy_brokerage, self.final_investment,
                self.cumulative_profit, self.total_profit, action="TSL Sell")
            self._apply_close(result, "Sell")
            return True
        if prof.use_tsl:
            self.highest_price, self.trailing_stop_loss, _ = _update_trailing_v1(
                Side.LONG, rows["High"].iloc[-1], rows["Low"].iloc[-1],
                signal_close, atr, self.highest_price, self.trailing_stop_loss,
                self.trailing_stop_atr_mult, self.take_profit_multiplier)
        exit_long = prof.should_sell(rows) or prof.time_exit_long(rows)
        signal_exit_long = prof.should_sell(rows)
        if exit_long:
            result = close_long(
                current_time, ltp, self.buy_price, self.quantity,
                self.buy_brokerage, self.final_investment,
                self.cumulative_profit, self.total_profit, action="Sell")
            self._apply_close(result, "Sell")
            if signal_exit_long and _flip_reverse_ok(
                    prof, float(result.transaction.get("Profit", 0.0)),
                    disable_after_loss=self.disable_reverse_after_loss):
                rev = self._flip_reverse_short(
                    prof, rows, causal, current_time, signal_close,
                    fallback, atr)
                if rev:
                    self.in_short = True
                    self.lowest_price = self.short_price
                    self.had_entry_today = True
            return True
        return True

    def _handle_short_bar(self, temp_rows, rows, causal, current_time,
                          signal_close, fallback, ltp, atr) -> bool:
        prof = self.prof
        if prof.use_tsl and prof.tsl_guarded_exit_short(rows, self.trailing_stop_loss):
            result = close_short(
                current_time, ltp, self.short_price,
                self.quantity, self.short_brokerage, self.final_investment,
                self.cumulative_profit, self.total_profit, action="TSL Cover")
            self._apply_close(result, "Cover")
            return True
        if prof.use_tsl:
            self.lowest_price, self.trailing_stop_loss, _ = _update_trailing_v1(
                Side.SHORT, rows["High"].iloc[-1], rows["Low"].iloc[-1],
                signal_close, atr, self.lowest_price, self.trailing_stop_loss,
                self.trailing_stop_atr_mult, self.take_profit_multiplier)
        exit_short = prof.should_cover(rows) or prof.time_exit_short(rows)
        signal_exit_short = prof.should_cover(rows)
        if exit_short:
            result = close_short(
                current_time, ltp, self.short_price, self.quantity,
                self.short_brokerage, self.final_investment,
                self.cumulative_profit, self.total_profit, action="Cover")
            self._apply_close(result, "Cover")
            if signal_exit_short and _flip_reverse_ok(
                    prof, float(result.transaction.get("Profit", 0.0)),
                    disable_after_loss=self.disable_reverse_after_loss):
                rev = self._flip_reverse_long(
                    prof, rows, causal, current_time, signal_close,
                    fallback, atr)
                if rev:
                    self.in_trade = True
                    self.highest_price = self.buy_price
                    self.had_entry_today = True
            return True
        return True

    # ---- flip reverses (ports of _try_flip_reverse_*) ----
    def _flip_reverse_short(self, prof, rows, causal, current_time,
                            signal_close, fallback, atr):
        if not prof.reverse_on_signal_exit or not _in_entry_window(rows):
            return False
        if not prof.should_short(causal):
            return False
        entry_px = fill_at_signal(
            self._m1, current_time, signal_close, fallback, side=Side.SHORT,
            max_slippage_pct=prof.max_slippage_pct,
            use_slippage_guard=prof.use_slippage_guard)
        if entry_px is None:
            return False
        opened = open_short(current_time, entry_px, self.final_investment)
        if opened is None:
            return False
        (self.quantity, self.short_price, self.short_brokerage,
         self.final_investment, txn) = opened
        self.transactions.append(txn)
        self.lowest_price = self.short_price
        self.trailing_stop_loss = (self.lowest_price
                                   + atr * self.stop_loss_multiplier * 2)
        self.lowest_price, self.trailing_stop_loss, _ = _update_trailing_v1(
            Side.SHORT, rows["High"].iloc[-1], rows["Low"].iloc[-1],
            signal_close, atr, self.lowest_price, self.trailing_stop_loss,
            self.stop_loss_multiplier, self.take_profit_multiplier)
        return True

    def _flip_reverse_long(self, prof, rows, causal, current_time,
                           signal_close, fallback, atr):
        if not prof.reverse_on_signal_exit or not _in_entry_window(rows):
            return False
        if not prof.should_buy(causal):
            return False
        entry_px = fill_at_signal(
            self._m1, current_time, signal_close, fallback, side=Side.LONG,
            max_slippage_pct=prof.max_slippage_pct,
            use_slippage_guard=prof.use_slippage_guard)
        if entry_px is None:
            return False
        opened = open_long(current_time, entry_px, self.final_investment)
        if opened is None:
            return False
        (self.quantity, self.buy_price, self.buy_brokerage,
         self.final_investment, txn) = opened
        self.transactions.append(txn)
        self.highest_price = self.buy_price
        self.trailing_stop_loss = (self.highest_price
                                   - atr * self.stop_loss_multiplier * 2)
        self.highest_price, self.trailing_stop_loss, _ = _update_trailing_v1(
            Side.LONG, rows["High"].iloc[-1], rows["Low"].iloc[-1],
            signal_close, atr, self.highest_price, self.trailing_stop_loss,
            self.stop_loss_multiplier, self.take_profit_multiplier)
        return True

    # ---- entries (port of _try_entry) ----
    def _try_entry(self, temp_rows, rows, causal, current_time,
                   signal_close, fallback, atr):
        prof = self.prof
        if not (not self.in_trade and not self.in_short
                and in_entry_window(pd.Timestamp(rows.index[-1]).time())):
            return
        if not self._can_take_trade():
            return
        first_entry = not self.had_entry_today
        entry_side = None
        if prof.name == "halftrend" and first_entry \
                and self.pending_first_entry is not None:
            from strategy.halftrend_conditions import _bearish_trend, _bullish_trend
            row = causal.iloc[-1]
            if self.pending_first_entry is Side.LONG \
                    and not _bullish_trend(row):
                self.pending_first_entry = None
            elif self.pending_first_entry is Side.SHORT \
                    and not _bearish_trend(row):
                self.pending_first_entry = None
        if first_entry and self.pending_first_entry is Side.LONG \
                and _profile_should_buy(prof, causal,
                                        first_entry_of_day=True, deferred=True):
            self.pending_first_entry = None
            entry_side = Side.LONG
        elif first_entry and self.pending_first_entry is Side.SHORT \
                and _profile_should_short(prof, causal,
                                          first_entry_of_day=True, deferred=True):
            self.pending_first_entry = None
            entry_side = Side.SHORT
        elif _profile_should_buy(prof, causal, first_entry_of_day=first_entry):
            entry_side = Side.LONG
        elif _profile_should_short(prof, causal, first_entry_of_day=first_entry):
            entry_side = Side.SHORT
        elif prof.name == "halftrend" and first_entry:
            from strategy.halftrend_conditions import defer_first_long, defer_first_short
            if defer_first_long(causal):
                self.pending_first_entry = Side.LONG
            elif defer_first_short(causal):
                self.pending_first_entry = Side.SHORT

        if entry_side is Side.LONG:
            entry_px = fill_at_signal(
                self._m1, current_time, signal_close, fallback,
                side=Side.LONG, max_slippage_pct=prof.max_slippage_pct,
                use_slippage_guard=prof.use_slippage_guard)
            if entry_px is None:
                return
            opened = open_long(current_time, entry_px, self.final_investment,
                               pct=self.position_size_pct)
            if opened is None:
                return
            (self.quantity, self.buy_price, self.buy_brokerage,
             self.final_investment, txn) = opened
            self.transactions.append(txn)
            self.in_trade = True
            self.had_entry_today = True
            self.highest_price = self.buy_price
            self.trailing_stop_loss = (self.highest_price
                                       - self.trailing_stop_atr_mult * atr)
            self.highest_price, self.trailing_stop_loss, _ = _update_trailing_v1(
                Side.LONG, rows["High"].iloc[-1], rows["Low"].iloc[-1],
                signal_close, atr, self.highest_price, self.trailing_stop_loss,
                self.trailing_stop_atr_mult, self.take_profit_multiplier)
        elif entry_side is Side.SHORT:
            entry_px = fill_at_signal(
                self._m1, current_time, signal_close, fallback,
                side=Side.SHORT, max_slippage_pct=prof.max_slippage_pct,
                use_slippage_guard=prof.use_slippage_guard)
            if entry_px is None:
                return
            opened = open_short(current_time, entry_px, self.final_investment,
                                pct=self.position_size_pct)
            if opened is None:
                return
            (self.quantity, self.short_price, self.short_brokerage,
             self.final_investment, txn) = opened
            self.transactions.append(txn)
            self.in_short = True
            self.had_entry_today = True
            self.lowest_price = self.short_price
            self.trailing_stop_loss = (self.lowest_price
                                       + self.trailing_stop_atr_mult * atr)
            self.lowest_price, self.trailing_stop_loss, _ = _update_trailing_v1(
                Side.SHORT, rows["High"].iloc[-1], rows["Low"].iloc[-1],
                signal_close, atr, self.lowest_price, self.trailing_stop_loss,
                self.trailing_stop_atr_mult, self.take_profit_multiplier)

    # ---- EOD (port of _eod_exit; driver calls explicitly) ----
    def eod_exit(self, last_bar: pd.Series, m1=None) -> None:
        if m1 is not None:
            self.set_m1(m1)
        if not (self.in_trade or self.in_short):
            return
        eod_time = last_bar.name
        temp_rows = self._ind.frame
        if eod_time not in temp_rows.index:
            try:
                temp_rows = self._ind.append(last_bar)
            except Exception:
                pass
        data_close = float(last_bar["Close"])
        if eod_time in temp_rows.index:
            signal_close = float(temp_rows.loc[eod_time, "Close"])
        elif not temp_rows.empty:
            signal_close = float(temp_rows["Close"].iloc[-1])
        else:
            signal_close = data_close
        exit_price = round_to_tick(signal_close)
        matching_row = get_next_minute_price_after_candle_close(self._m1, eod_time)
        exit_price = last_traded_price(matching_row, exit_price)
        if self.in_trade:
            result = close_long(
                eod_time, exit_price, self.buy_price, self.quantity,
                self.buy_brokerage, self.final_investment,
                self.cumulative_profit, self.total_profit, action="EOD Exit")
            self.transactions.append(result.transaction)
            self.final_investment = result.final_investment
            self.cumulative_profit = result.cumulative_profit
            self.total_profit = result.total_profit
            self.in_trade = False
            self._record_trade_result(float(result.transaction.get("Profit", 0.0)))
        if self.in_short:
            result = close_short(
                eod_time, exit_price, self.short_price, self.quantity,
                self.short_brokerage, self.final_investment,
                self.cumulative_profit, self.total_profit, action="EOD Exit")
            self.transactions.append(result.transaction)
            self.final_investment = result.final_investment
            self.cumulative_profit = result.cumulative_profit
            self.total_profit = result.total_profit
            self.in_short = False
            self._record_trade_result(float(result.transaction.get("Profit", 0.0)))
        if self.cumulative_profit <= -self.max_drawdown:
            self._halted = True

    # ---- checkpoint: state is f(tape); snapshot = scalars for verification ----
    _SNAP_FIELDS = ("in_trade", "in_short", "buy_price", "short_price",
                    "total_profit", "cumulative_profit", "final_investment",
                    "highest_price", "lowest_price", "quantity",
                    "buy_brokerage", "short_brokerage", "trailing_stop_loss",
                    "had_entry_today", "trade_count", "_has_loss_today",
                    "_halted", "_fed")

    def snapshot(self) -> dict:
        d = {k: getattr(self, k) for k in self._SNAP_FIELDS}
        d["pending_first_entry"] = (self.pending_first_entry.value
                                    if self.pending_first_entry else None)
        d["transactions"] = list(self.transactions)
        return d

    def restore(self, snap: dict, prefix_bars5, m1) -> "ParityEngine":
        """Event-sourced resume: replay the fed prefix, verify scalars match."""
        self.set_m1(m1)
        for i in range(snap["_fed"]):
            bar = prefix_bars5.iloc[i]
            nxt = (prefix_bars5.iloc[i + 1]["Open"]
                   if i + 1 < len(prefix_bars5) else None)
            self.on_bar5(bar, next_open=nxt)
        for k in self._SNAP_FIELDS:
            assert getattr(self, k) == snap[k], f"restore mismatch {k}"
        pfe = snap.get("pending_first_entry")
        assert (self.pending_first_entry.value if self.pending_first_entry else None) == pfe
        assert _norm_txns(self.transactions) == _norm_txns(snap["transactions"])
        return self
