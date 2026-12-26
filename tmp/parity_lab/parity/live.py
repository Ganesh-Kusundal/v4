"""LiveSession — incremental driver over a live 1m bar feed.

feed_1m() appends to the tape, closes 5m buckets via FiveMinGrouper, and
feeds the engine ONLY when the bucket's T+6 reference 1m bar exists —
the same moment the sim assumes its fill happens. Prior-day (warmup)
buckets feed immediately since they can never produce decisions.

Restart = replay the tape: from_tape() rebuilds grouper+engine state by
re-feeding every recorded bar, so crash recovery is exact by construction.
"""
from __future__ import annotations

import pandas as pd

from parity.drivers import feed_bar5, to_fills, engine_fills
from parity.engine import ParityEngine
from parity.tape import Tape, FiveMinGrouper, utc_epoch_to_wall


class LiveSession:
    def __init__(self, *, trade_day, tape_path=None, record=True, **engine_kw):
        self.trade_day = pd.Timestamp(trade_day).date()
        self.tape = Tape(tape_path, record=record)
        self.grouper = FiveMinGrouper()
        self.engine = ParityEngine(
            trade_day=self.trade_day, precompute_indicators=False,
            **engine_kw)
        self._pending5: list[dict] = []   # closed buckets awaiting T+6 data
        self._fed_labels: set[int] = set()

    # ---- ingest ----
    def feed_1m(self, bar: dict) -> None:
        """bar: {t,o,h,l,c,v} with t = wall epoch (see tape.utc_epoch_to_wall)."""
        self.tape.append(bar)
        closed = self.grouper.add(bar)
        if closed is not None:
            self._on_bar5_closed(closed)
        self._drain_pending()

    def prime(self, bars1m: list[dict]) -> None:
        """Replay historical 1m bars (warmup days) through the same path."""
        for b in bars1m:
            self.feed_1m(b)

    # ---- internals ----
    def _bar5_date(self, b5: dict):
        return pd.Timestamp(b5["t"], unit="s").date()

    def _on_bar5_closed(self, b5: dict) -> None:
        if self._bar5_date(b5) != self.trade_day:
            self._feed5_now(b5)
        else:
            self._pending5.append(b5)
            self._drain_pending()

    def _ready(self, b5: dict) -> bool:
        """T+6 reference bar = 1m stamped floor(label)+6min == label+6min
        (labels are minute-aligned)."""
        return self.tape.at(b5["t"] + 360) is not None

    def _drain_pending(self) -> None:
        still = []
        for b5 in sorted(self._pending5, key=lambda b: b["t"]):
            if self._ready(b5):
                self._feed5_now(b5)
            else:
                still.append(b5)
        self._pending5 = still

    def _feed5_now(self, b5: dict) -> None:
        if b5["t"] in self._fed_labels:
            return
        self._fed_labels.add(b5["t"])
        m1 = self.tape.df()
        bar = pd.Series(
            {"Open": b5["o"], "High": b5["h"], "Low": b5["l"],
             "Close": b5["c"], "Volume": b5["v"]}, name=pd.Timestamp(b5["t"], unit="s"))
        nxt = self._next_bucket_open(b5["t"])
        feed_bar5(self.engine, m1, bar, next_open=nxt)

    def _next_bucket_open(self, label_t: int):
        """Next 5m bucket's Open = 1m open at label+1min (first minute of
        the following bucket), matching v2's data['Open'].iloc[i+1]."""
        b = self.tape.at(label_t + 60)
        return float(b["o"]) if b else None

    # ---- outputs ----
    def fills(self) -> list[dict]:
        return to_fills(self.engine.transactions)

    def result(self) -> dict:
        fills = self.fills()
        first = next((f for f in fills if f["reason"] == "entry"), None)
        return {
            "fills": fills,
            "pnl": float(self.engine.total_profit),
            "open": ({"side": "buy" if self.engine.in_trade else "sell",
                      "qty": int(self.engine.quantity),
                      "entry_px": float(self.engine.buy_price if self.engine.in_trade
                                        else self.engine.short_price)}
                     if (self.engine.in_trade or self.engine.in_short) else None),
            "n_trades": sum(1 for f in fills if f["reason"] == "entry"),
            "direction": ("long" if first and first["side"] == "buy"
                          else ("short" if first else None)),
        }

    @classmethod
    def from_tape(cls, path, **kw):
        """Restart: rebuild all state by replaying the recorded tape.
        record=False so the replay does not duplicate the log."""
        sess = cls(tape_path=path, record=False, **kw)
        bars = list(sess.tape.bars)
        for b in bars:
            sess.feed_1m(b)
        return sess
