"""Append-only 1m bar tape + incremental 5m grouper matching v2 resample.

Time domain: `t` is the naive-IST-wall timestamp read as a UTC epoch
("wall epoch") — the same convention v2sim_worker uses after serve's +19800.
A live WS bar arrives as a real UTC epoch; convert with wall_epoch().
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

UTC = timezone.utc
IST_SHIFT = 19800  # seconds


def wall_epoch(ts) -> int:
    """naive-IST-wall Timestamp/epoch -> wall epoch int."""
    import pandas as pd
    if isinstance(ts, (int, float)):
        return int(ts) + (IST_SHIFT if ts < 1e12 else 0)
    return int(ts.replace(tzinfo=UTC).timestamp())


def wall_ts(t: int):
    import pandas as pd
    return pd.Timestamp(t, unit="s")


def utc_epoch_to_wall(t: int) -> int:
    """real UTC epoch (live WS) -> wall epoch."""
    return int(t) + IST_SHIFT


def _ceil_div(a: int, b: int) -> int:
    return -((-a) // b)


class Tape:
    """Append-only JSONL store of 1m bars — the event log everything replays."""

    def __init__(self, path=None, record=True):
        self.path = Path(path) if (path and record) else None
        self._record = record
        self.bars: list[dict] = []
        if self.path and self.path.exists():
            with self.path.open() as f:
                for line in f:
                    line = line.strip()
                    if line:
                        self.bars.append(json.loads(line))

    def append(self, bar: dict) -> None:
        self.bars.append(FiveMinGrouper._norm(bar))
        if self.path and self._record:
            with self.path.open("a") as f:
                f.write(json.dumps(bar, separators=(",", ":")) + "\n")

    def has(self, t: int) -> bool:
        return any(b["t"] == t for b in self.bars)

    def at(self, t: int):
        for b in self.bars:
            if b["t"] == t:
                return b
        return None

    def df(self):
        """All bars as a pandas df indexed by naive wall Timestamp (v2 shape)."""
        import pandas as pd
        rows = [{"t": b["t"], "Open": b["o"], "High": b["h"], "Low": b["l"],
                 "Close": b["c"], "Volume": b["v"]} for b in self.bars]
        df = pd.DataFrame(rows).set_index(
            pd.to_datetime([r["t"] for r in rows], unit="s"))
        return df[["Open", "High", "Low", "Close", "Volume"]].sort_index()


class FiveMinGrouper:
    """Incremental resampler producing v2-identical 5m bars.

    v2 resample_ohlcv: 5min, label=right, closed=right, origin=09:15,
    offset=4min -> bucket edges at :19,:24,:29,... A 1m bar stamped t joins
    the smallest edge >= t. Aggregation: O=first H=max L=min C=last V=sum.
    """

    PERIOD = 300

    def __init__(self):
        self._label = None      # wall epoch of open bucket's right edge
        self._agg = None        # [o,h,l,c,v]

    @staticmethod
    def _label_for(t: int) -> int:
        ts = wall_ts(t)
        base = wall_epoch(datetime(ts.year, ts.month, ts.day, 9, 14))
        diff = t - base
        k = _ceil_div(diff, FiveMinGrouper.PERIOD)
        return base + k * FiveMinGrouper.PERIOD

    @staticmethod
    def _norm(bar: dict) -> dict:
        """Accept {t,o,h,l,c,v} or {time,open,high,low,close,volume}."""
        if "t" in bar:
            return bar
        return {"t": bar["time"], "o": bar["open"], "h": bar["high"],
                "l": bar["low"], "c": bar["close"], "v": bar.get("volume", 0)}

    def add(self, bar: dict):
        """Feed a 1m bar {t,o,h,l,c,v} (wall epoch). Returns closed 5m bar dict or None."""
        bar = self._norm(bar)
        label = self._label_for(bar["t"])
        if self._agg is not None and label != self._label:
            out = self._emit()
            self._start(label, bar)
            return out
        self._start(label, bar)
        return None

    def _start(self, label, bar):
        if self._agg is None or label != self._label:
            self._label = label
            self._agg = [bar["o"], bar["h"], bar["l"], bar["c"], bar["v"]]
        else:
            a = self._agg
            a[1] = max(a[1], bar["h"]); a[2] = min(a[2], bar["l"])
            a[3] = bar["c"]; a[4] += bar["v"]

    def _emit(self):
        o, h, l, c, v = self._agg
        return {"t": self._label, "o": o, "h": h, "l": l, "c": c, "v": v}

    def flush(self):
        """Emit the still-open bucket (end of input)."""
        if self._agg is None:
            return None
        out = self._emit()
        self._agg = None
        self._label = None
        return out
