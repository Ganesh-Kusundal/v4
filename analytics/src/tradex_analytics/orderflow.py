"""Order flow of one instrument, built from feed snapshots.

No threads and no I/O: the caller passes the time of every event, in epoch
seconds. The feed sends snapshots, not a trade tape, so trades are inferred from
the growth of the day's volume, and several real trades can show as one.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from decimal import Decimal
from itertools import takewhile
from statistics import median
from typing import Any

Level = tuple[float, float]

_MAX_TRADES = 5000
_STATS_S = 60
#: A wall is this many times the median level and has rested at least this long.
_WALL_TIMES_MEDIAN = 4
_WALL_MIN_AGE_S = 10


class OrderFlowBook:
    """One column a second, the trades, and the volume profile since the start.

    VWAP and CVD count from the start too: trades before it were never seen.

    Prices are never computed on, only compared, so a wrong ``tick_size`` cannot
    move them; it is reported for the reader to size its rows with.
    """

    def __init__(self, tick_size: float, window_s: int = 1800) -> None:
        self.tick_size = tick_size
        self._columns: deque[dict[str, Any]] = deque(maxlen=window_s)
        self._trades: deque[dict[str, Any]] = deque(maxlen=_MAX_TRADES)
        self._profile: dict[Decimal, Level] = {}
        #: (side, price) of each oversized level -> when it became one.
        self._wall_since: dict[tuple[str, Decimal], float] = {}
        self._bids: list[Level] = []
        self._asks: list[Level] = []
        self._best_bid: float | None = None
        self._best_ask: float | None = None
        self._last: float | None = None
        self._day_volume: float | None = None
        self._side = "buy"
        self._seq = 0
        self._traded = self._turnover = self._cvd = 0.0

    def on_quote(
        self,
        t: float,
        price: Any,
        bid: Any = None,
        ask: Any = None,
        volume: Any = None,
    ) -> None:
        """Take a quote; *volume* is the day's volume so far.

        A missing or zero *volume* is a price-only update, not a new day.
        """
        if price <= 0:
            return
        last = float(price)
        size = 0.0
        if volume:
            if self._day_volume is not None:
                size = max(0.0, float(volume) - self._day_volume)
            self._day_volume = float(volume)
        if size:
            self._trade(t, price, size)
        self._last = last
        if bid:
            self._best_bid = float(bid)
        if ask:
            self._best_ask = float(ask)
        column = self._column(t)
        column["vol"] += size
        column.update(
            last=last,
            best_bid=self._best_bid,
            best_ask=self._best_ask,
            vwap=round(self._turnover / self._traded, 4) if self._traded else None,
            cvd=self._cvd,
        )

    def _trade(self, t: float, price: Any, size: float) -> None:
        value = float(price)
        if self._best_ask is not None and value >= self._best_ask:
            self._side = "buy"
        elif self._best_bid is not None and value <= self._best_bid:
            self._side = "sell"
        elif self._last is not None and value != self._last:
            self._side = "buy" if value > self._last else "sell"
        self._seq += 1
        self._trades.append(
            {"seq": self._seq, "t": t, "price": value, "size": size, "side": self._side}
        )
        buying = self._side == "buy"
        self._traded += size
        self._turnover += value * size
        self._cvd += size if buying else -size
        bought, sold = self._profile.get(_key(price), (0.0, 0.0))
        self._profile[_key(price)] = (
            (bought + size, sold) if buying else (bought, sold + size)
        )

    def on_depth(
        self, t: float, bids: Iterable[tuple[Any, Any]], asks: Iterable[tuple[Any, Any]]
    ) -> None:
        """Take a book snapshot, best level first; an empty side keeps the last one.

        Dhan sends bids and asks in separate frames, each with the other side empty.
        shortcut: a side that really emptied (a circuit) keeps its last levels; tell
        them apart once ``Depth`` says which sides it carries.
        """
        if bid_levels := _levels(bids):
            self._bids, self._best_bid = bid_levels, bid_levels[0][0]
        if ask_levels := _levels(asks):
            self._asks, self._best_ask = ask_levels, ask_levels[0][0]
        if not self._bids and not self._asks:
            return
        self._wall_since = {
            key: self._wall_since.get(key, t) for key in self._oversized()
        }
        self._column(t).update(
            bids=self._bids, asks=self._asks, best_bid=self._best_bid, best_ask=self._best_ask
        )

    def _oversized(self) -> dict[tuple[str, Decimal], Level]:
        levels = [("bid", level) for level in self._bids]
        levels += [("ask", level) for level in self._asks]
        if not levels:
            return {}
        floor = _WALL_TIMES_MEDIAN * median(level[1] for _, level in levels)
        return {
            (side, _key(level[0])): level for side, level in levels if level[1] >= floor
        }

    def _column(self, t: float) -> dict[str, Any]:
        """The column of *t*'s second, after filling the quiet seconds before it."""
        second = int(t)
        if not self._columns:
            self._columns.append(
                dict.fromkeys(("last", "best_bid", "best_ask", "vwap"))
                | {"t": second, "cvd": 0.0, "vol": 0.0, "bids": [], "asks": []}
            )
        last = self._columns[-1]
        assert self._columns.maxlen is not None
        for missing in range(
            max(last["t"] + 1, second - self._columns.maxlen + 1), second + 1
        ):
            self._columns.append(last | {"t": missing, "vol": 0.0})
        return self._columns[-1]

    def snapshot(self, now: float, since_t: float = 0, since_trade: int = 0) -> dict[str, Any]:
        """The picture at *now*: columns from *since_t* on, trades after *since_trade*."""
        if self._columns:
            self._column(now)
        recent = list(
            takewhile(lambda trade: trade["t"] > now - _STATS_S, reversed(self._trades))
        )
        size = sum(trade["size"] for trade in recent)
        bought = sum(trade["size"] for trade in recent if trade["side"] == "buy")
        walls = [
            {"price": level[0], "side": key[0], "size": level[1], "age_s": age}
            for key, level in self._oversized().items()
            if (age := now - self._wall_since[key]) >= _WALL_MIN_AGE_S
        ]
        poc = max(self._profile, key=lambda price: sum(self._profile[price]), default=None)
        return {
            "tick_size": self.tick_size,
            "depth_levels": max(len(self._bids), len(self._asks)),
            "columns": [dict(column) for column in self._columns if column["t"] >= since_t],
            "trades": [trade for trade in self._trades if trade["seq"] > since_trade],
            "ladder": {"bids": self._bids, "asks": self._asks},
            "profile": [[float(price), *self._profile[price]] for price in sorted(self._profile)],
            "poc": None if poc is None else float(poc),
            "walls": sorted(walls, key=lambda wall: -wall["size"]),
            "stats": {
                "trades_per_s": len(recent) / _STATS_S,
                "avg_trade": size / len(recent) if recent else 0.0,
                "buy_60s": bought,
                "sell_60s": size - bought,
                "delta_60s": 2 * bought - size,
            },
        }


def _key(price: Any) -> Decimal:
    return round(Decimal(str(price)), 4)


def _levels(side: Iterable[tuple[Any, Any]]) -> list[Level]:
    """Plain floats, without the zero rows venues pad a thin book with."""
    return [(float(price), float(size)) for price, size in side if price > 0 and size > 0]


__all__ = ["OrderFlowBook"]
