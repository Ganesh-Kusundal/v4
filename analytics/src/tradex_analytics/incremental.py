"""Stateful, incremental indicators — O(1) per bar, no history recompute.

The batch functions in :mod:`tradex_analytics.indicators` take a whole series
and return a whole series. A live/replay loop that calls them each bar is O(n)
per bar and O(n^2) over a session, and its warmup depends on how much history
happens to be in the slice. These classes keep the minimal state instead:

    ema = StreamingEMA(14)
    for candle in stream:
        ema.update(candle.close)   # O(1), emits the next EMA value

Each class is a drop-in match for its batch counterpart: feeding a series one
value at a time yields exactly the batch output, element for element, including
the ``None`` warmup. That parity is asserted in ``analytics/tests``.

The arithmetic mirrors the batch functions operation-for-operation (same seed,
same two-step running sum, same Wilder smoothing) so live and backtest cannot
drift by a floating-point rounding decision.
"""

from __future__ import annotations

import pickle
from collections import deque
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from tradex_domain.market import Candle
from tradex_domain.ports import IndicatorValue

if TYPE_CHECKING:
    from tradex_analytics.indicators import IndicatorSpec

__all__ = [
    "Indicator",
    "WindowAdapter",
    "build_indicator",
    "fold",
    "StatefulIndicator",
    "StreamingEMA",
    "StreamingRSI",
    "StreamingSMA",
    "StreamingBollinger",
    "StreamingMacd",
    "StreamingSmaSeededEma",
]


@runtime_checkable
class StatefulIndicator(Protocol):
    """A stateful indicator: feed one value, get the next value (or None)."""

    def update(self, value: float) -> float | None:
        """Consume one value and return the indicator value, or None (warmup)."""
        ...

    def reset(self) -> None:
        """Drop all state so the indicator can be reused on a new series."""
        ...

    @property
    def value(self) -> float | None:
        """The most recently emitted value (None before the first)."""
        ...


class StreamingEMA:
    """Exponential moving average, seeded from the first value.

    Matches :func:`tradex_analytics.indicators.ema`: ``out[0] = values[0]`` and
    ``prev = v * k + prev * (1 - k)`` with ``k = 2 / (period + 1)``.
    """

    def __init__(self, period: int) -> None:
        if period <= 0:
            raise ValueError("period must be positive")
        self._period = period
        self._k = 2.0 / (period + 1)
        self.reset()

    def reset(self) -> None:
        self._prev: float | None = None
        self._value: float | None = None

    def update(self, value: float) -> float | None:
        v = float(value)
        if self._prev is None:
            self._prev = v
            self._value = v
            return v
        self._prev = v * self._k + self._prev * (1.0 - self._k)
        self._value = self._prev
        return self._value

    @property
    def value(self) -> float | None:
        return self._value


class StreamingSMA:
    """Simple moving average with a two-step running sum.

    Matches :func:`tradex_analytics._math.sma`: ``None`` until the window is
    full, then ``sum += v; sum -= oldest`` (two IEEE-754 round-trips per step,
    exactly as the batch function does for golden parity).
    """

    def __init__(self, period: int) -> None:
        if period <= 0:
            raise ValueError("period must be positive")
        self._period = period
        self.reset()

    def reset(self) -> None:
        self._window: deque[float] = deque(maxlen=self._period)
        self._sum = 0.0
        self._value: float | None = None

    def update(self, value: float) -> float | None:
        v = float(value)
        if len(self._window) < self._period:
            self._window.append(v)
            self._sum += v
            if len(self._window) < self._period:
                return None
            self._value = self._sum / self._period
            return self._value
        oldest = self._window[0]
        self._sum += v
        self._window.append(v)  # evicts oldest
        self._sum -= oldest
        self._value = self._sum / self._period
        return self._value

    @property
    def value(self) -> float | None:
        return self._value


class StreamingRSI:
    """Wilder RSI, SMA-seeded then smoothed.

    Matches :func:`tradex_analytics.indicators.rsi`: ``None`` for the first
    ``period`` values, then the RSI of the first ``period`` changes, then
    ``avg = (avg * (period - 1) + change) / period`` per step.
    """

    def __init__(self, period: int) -> None:
        if period <= 0:
            raise ValueError("period must be positive")
        self._period = period
        self.reset()

    def reset(self) -> None:
        self._prev: float | None = None
        self._seed_gains: deque[float] = deque(maxlen=self._period)
        self._seed_losses: deque[float] = deque(maxlen=self._period)
        self._avg_gain: float | None = None
        self._avg_loss: float | None = None
        self._seeded = False
        self._value: float | None = None

    def update(self, value: float) -> float | None:
        v = float(value)
        if self._prev is None:
            self._prev = v
            return None
        change = v - self._prev
        self._prev = v
        gain = max(0.0, change)
        loss = max(0.0, -change)

        if not self._seeded:
            self._seed_gains.append(gain)
            self._seed_losses.append(loss)
            if len(self._seed_gains) < self._period:
                return None
            self._avg_gain = sum(self._seed_gains) / self._period
            self._avg_loss = sum(self._seed_losses) / self._period
            self._seeded = True
        else:
            assert self._avg_gain is not None and self._avg_loss is not None
            self._avg_gain = (
                self._avg_gain * (self._period - 1) + gain
            ) / self._period
            self._avg_loss = (
                self._avg_loss * (self._period - 1) + loss
            ) / self._period

        # Flat-series parity with batch rsi() (Task 20 item 7): both
        # averages zero means RSI is undefined (None), not 100.
        if self._avg_gain == 0 and self._avg_loss == 0:
            self._value = None
        elif self._avg_loss == 0:
            self._value = 100.0
        else:
            rs = self._avg_gain / self._avg_loss
            self._value = 100.0 - (100.0 / (1.0 + rs))
        return self._value

    @property
    def value(self) -> float | None:
        return self._value


class StreamingSmaSeededEma:
    """SMA-seeded EMA — the registry's ``ema`` (openalgo-charts ``smaSeededEma``).

    Seeds with the SMA of the first ``period`` values (emitted at index
    ``period-1``), then ``prev = v*k + prev*(1-k)``. ``None`` input is skipped
    (used for the MACD signal, which smooths a warmup-gapped line).
    """

    def __init__(self, period: int) -> None:
        if period <= 0:
            raise ValueError("period must be positive")
        self._period = period
        self._k = 2.0 / (period + 1)
        self._seed: list[float] = []
        self._prev: float | None = None
        self._value: float | None = None

    def update(self, value: float | None) -> float | None:
        if value is None:
            return None
        v = float(value)
        if self._prev is None:
            self._seed.append(v)
            if len(self._seed) < self._period:
                return None
            self._prev = sum(self._seed) / self._period
            self._value = self._prev
            return self._value
        self._prev = v * self._k + self._prev * (1.0 - self._k)
        self._value = self._prev
        return self._value

    @property
    def value(self) -> float | None:
        return self._value


class StreamingBollinger:
    """Bollinger bands: SMA middle with ±num_std population deviations.

    Matches :func:`tradex_analytics.indicators.bollinger` (middle = the two-step
    running-sum SMA; variance = ``sum((x-mid)^2)/period`` over the window).
    """

    def __init__(self, period: int, num_std: float) -> None:
        if period <= 0:
            raise ValueError("period must be positive")
        self._period = period
        self._num_std = float(num_std)
        self.reset()

    def reset(self) -> None:
        self._window: deque[float] = deque(maxlen=self._period)
        self._sum = 0.0
        self._value: dict[str, float | None] = {
            "upper": None, "middle": None, "lower": None,
        }

    def update(self, value: float) -> dict[str, float | None]:
        v = float(value)
        if len(self._window) < self._period:
            self._window.append(v)
            self._sum += v
            if len(self._window) < self._period:
                return {"upper": None, "middle": None, "lower": None}
        else:
            oldest = self._window[0]
            self._sum += v
            self._window.append(v)
            self._sum -= oldest
        mid = self._sum / self._period
        variance = sum((x - mid) ** 2 for x in self._window) / self._period
        sd = variance ** 0.5
        offset = self._num_std * sd
        self._value = {"upper": mid + offset, "middle": mid, "lower": mid - offset}
        return self._value

    @property
    def value(self) -> dict[str, float | None]:
        return self._value


class StreamingMacd:
    """MACD line / signal / histogram (openalgo-charts parity).

    Fast and slow legs are SMA-seeded EMAs; the signal is an SMA-seeded EMA over
    the (warmup-gapped) MACD line, seeded from its first ``signal`` real values.
    """

    def __init__(self, fast: int, slow: int, signal: int) -> None:
        self._fast = StreamingSmaSeededEma(fast)
        self._slow = StreamingSmaSeededEma(slow)
        self._signal = StreamingSmaSeededEma(signal)
        self._value: dict[str, float | None] = {
            "macd": None, "signal": None, "histogram": None,
        }

    def update(self, value: float) -> dict[str, float | None]:
        f = self._fast.update(value)
        s = self._slow.update(value)
        line = None if f is None or s is None else f - s
        sig = self._signal.update(line)
        hist = None if line is None or sig is None else line - sig
        self._value = {"macd": line, "signal": sig, "histogram": hist}
        return self._value

    @property
    def value(self) -> dict[str, float | None]:
        return self._value


# ---------------------------------------------------------------------------
# Candle-protocol indicators (W2B): ``update(Candle) -> IndicatorValue | None``
# with snapshot/restore. The value-fed ``Streaming*`` classes above stay as the
# arithmetic; the classes below adapt them (and add roc/atr/supertrend).
# ---------------------------------------------------------------------------


@runtime_checkable
class Indicator(Protocol):
    """One indicator folded candle by candle; plots are ``None`` during warmup."""

    warmup: int

    def update(self, c: Candle) -> IndicatorValue | None: ...

    def snapshot(self) -> bytes: ...

    def restore(self, state: bytes) -> None: ...


class _Snapshotting:
    """snapshot/restore over the instance state. The bytes are produced and
    consumed by this process only (never untrusted input), so pickle is fine."""

    def snapshot(self) -> bytes:
        return pickle.dumps(self.__dict__)

    def restore(self, state: bytes) -> None:
        self.__dict__.clear()
        self.__dict__.update(pickle.loads(state))  # noqa: S301


def _f(x: Any) -> float:
    return float(x)


class CloseStream(_Snapshotting):
    """Adapt a close-fed ``Streaming*`` object to the candle protocol."""

    def __init__(self, inner: Any, warmup: int) -> None:
        self.warmup = warmup
        self._inner = inner

    def update(self, c: Candle) -> IndicatorValue | None:
        out = self._inner.update(_f(c.ohlc.close.value))
        return dict(out) if isinstance(out, dict) else {"value": out}


class RocIndicator(_Snapshotting):
    """Rate of change: ``(v - v[-period]) / v[-period] * 100`` (0.0 for a zero base)."""

    def __init__(self, period: int) -> None:
        if period <= 0:
            raise ValueError("period must be positive")
        self.warmup = period + 1
        self._period = period
        self._window: deque[float] = deque(maxlen=period + 1)

    def update(self, c: Candle) -> IndicatorValue | None:
        v = _f(c.ohlc.close.value)
        self._window.append(v)
        if len(self._window) <= self._period:
            return {"value": None}
        base = self._window[0]
        return {"value": 0.0 if base == 0 else ((v - base) / base) * 100.0}


class _Atr(_Snapshotting):
    """Wilder ATR: SMA seed of the first ``period`` true ranges, then recursive."""

    def __init__(self, period: int) -> None:
        if period <= 0:
            raise ValueError("period must be positive")
        self._period = period
        self._seed: list[float] = []
        self._prev_close: float | None = None
        self._atr: float | None = None

    def step(self, c: Candle) -> float | None:
        h, low, cl = _f(c.ohlc.high.value), _f(c.ohlc.low.value), _f(c.ohlc.close.value)
        pc = self._prev_close
        tr = h - low if pc is None else max(h - low, abs(h - pc), abs(low - pc))
        self._prev_close = cl
        if self._atr is not None:
            self._atr = (self._atr * (self._period - 1) + tr) / self._period
        else:
            self._seed.append(tr)
            if len(self._seed) == self._period:
                self._atr = sum(self._seed) / self._period
                self._seed = []
        return self._atr


class AtrIndicator(_Snapshotting):
    def __init__(self, period: int) -> None:
        self.warmup = period
        self._atr = _Atr(period)

    def update(self, c: Candle) -> IndicatorValue | None:
        return {"value": self._atr.step(c)}


class SupertrendIndicator(_Snapshotting):
    """Supertrend, same band/flip rules as :func:`indicators.supertrend`."""

    def __init__(self, period: int, multiplier: float) -> None:
        self.warmup = period
        self._mult = multiplier
        self._atr = _Atr(period)
        self._prev_upper: float | None = None
        self._prev_lower: float | None = None
        self._prev_line: float | None = None
        self._prev_close: float | None = None
        self._started = False

    def update(self, c: Candle) -> IndicatorValue | None:
        a = self._atr.step(c)
        h, low, cl = _f(c.ohlc.high.value), _f(c.ohlc.low.value), _f(c.ohlc.close.value)
        pc, self._prev_close = self._prev_close, cl
        if a is None:
            return {"line": None, "direction": None, "up": None, "down": None}
        mid = (h + low) / 2.0
        bu, bl = mid + self._mult * a, mid - self._mult * a
        if not self._started:
            fu, fl = bu, bl
        else:
            assert self._prev_upper is not None and self._prev_lower is not None
            assert pc is not None
            fu = bu if (bu < self._prev_upper or pc > self._prev_upper) else self._prev_upper
            fl = bl if (bl > self._prev_lower or pc < self._prev_lower) else self._prev_lower
        if not self._started or self._prev_line == self._prev_upper:
            ts_dir = 1 if cl <= fu else -1
            st = fu if ts_dir == 1 else fl
        else:
            ts_dir = -1 if cl >= fl else 1
            st = fl if ts_dir == -1 else fu
        self._prev_upper, self._prev_lower, self._prev_line = fu, fl, st
        self._started = True
        d = float(-ts_dir)  # backend convention: +1 up / -1 down
        return {
            "line": st, "direction": d,
            "up": st if d == 1 else None, "down": st if d == -1 else None,
        }


class WindowAdapter(_Snapshotting):
    """Any registered indicator behind the protocol: bounded window + batch compute.

    O(window) per bar. Equals the batch result whenever the series is no longer
    than ``window``; past that, recursive indicators see a truncated history
    (shortcut: bounded; give the indicator an incremental form if it must be
    exact on long live runs). The hard four (williams-fractals, ichimoku,
    seasonality, rsi-divergence) revise or lag past values, so the last element
    of a window is only the provisional value for the newest bar.
    """

    def __init__(self, indicator_id: str, params: dict[str, Any], window: int = 1000) -> None:
        self.warmup = 0
        self._id = indicator_id
        self._params = params
        self._window: deque[Candle] = deque(maxlen=window)

    def update(self, c: Candle) -> IndicatorValue | None:
        from tradex_analytics.indicators import compute_indicator

        self._window.append(c)
        out = compute_indicator(self._id, list(self._window), self._params)
        return {k: v[-1] for k, v in out.items()}


def _fast(spec_id: str, p: dict[str, Any]) -> Indicator | None:
    """Incremental form for the close-fed streaming ids, or None."""
    if p.get("source", "close") != "close":
        return None
    if spec_id == "sma":
        return CloseStream(StreamingSMA(p["length"]), p["length"])
    if spec_id == "ema":
        return CloseStream(StreamingSmaSeededEma(p["length"]), p["length"])
    if spec_id == "rsi":
        return CloseStream(StreamingRSI(p["length"]), p["length"] + 1)
    if spec_id == "bollinger":
        return CloseStream(StreamingBollinger(p["length"], float(p["stdDev"])), p["length"])
    if spec_id == "macd":
        f, s, g = p["fastPeriod"], p["slowPeriod"], p["signalPeriod"]
        return CloseStream(StreamingMacd(f, s, g), s + g - 1)
    return None


def build_indicator(
    spec: IndicatorSpec, params: dict[str, Any] | None = None, *, registry: Any = None
) -> Indicator:
    """Resolve ``params`` against ``spec`` and return a candle-fed indicator.

    Required set (sma, ema, rsi, bollinger, macd, roc, atr, supertrend) is
    incremental; everything else is a :class:`WindowAdapter`.
    """
    from tradex_analytics.indicators import _resolve_indicator_params

    p = _resolve_indicator_params(spec.id, params, registry)
    ind = _fast(spec.id, p)
    if ind is not None:
        return ind
    if spec.id == "roc":
        return RocIndicator(p["length"])
    if spec.id == "atr":
        return AtrIndicator(p["period"])
    if spec.id == "supertrend":
        return SupertrendIndicator(p["period"], float(p["multiplier"]))
    return WindowAdapter(spec.id, p)


def fold(indicator: Indicator, candles: Iterable[Candle]) -> list[IndicatorValue | None]:
    """Feed ``candles`` in order; one output per candle."""
    return [indicator.update(c) for c in candles]
