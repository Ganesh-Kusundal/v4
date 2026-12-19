"""W2C T2 gate: per strategy, the signals emitted on a fixed series.

D3 (accepted): no strategy gains a stop in wave 2b. The fingerprints below were
captured on the pre-W2C tree (levels carried in ``Signal.metadata``); the typed
bracket must carry exactly the same prices, and every other field is unchanged.
Only ``bracket_breakout`` declares levels.
"""

from __future__ import annotations

import hashlib
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from tradex_domain import OHLC, Candle, Price, Quantity, Timeframe
from tradex_domain.enums import ExchangeId
from tradex_domain.instruments import Equity
from tradex_strategy.extensions.strategies.bracket_breakout import BracketBreakoutStrategy
from tradex_strategy.extensions.strategies.mean_reversion import MeanReversionStrategy
from tradex_strategy.extensions.strategies.sma_cross import SmaCrossStrategy

REL = Equity.of(ExchangeId.NSE, "RELIANCE")
T0 = datetime(2026, 1, 1, tzinfo=UTC)


class _Ctx:
    def __init__(self, i: int) -> None:
        self.timestamp = T0 + timedelta(minutes=i)
        self.analytics = None


def _closes() -> list[float]:
    # Trend then oscillation with a breakout, deterministic.
    return [
        100 + 25 * math.sin(i / 9) + (i % 7) * 0.6 + (i / 12 if i < 120 else 0) for i in range(300)
    ]


def _candle(i: int, c: float) -> Candle:
    d = Decimal
    return Candle(
        instrument=REL,
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=d(str(round(c - 0.5, 4)))),
            high=Price(value=d(str(round(c + 1.0, 4)))),
            low=Price(value=d(str(round(c - 1.0, 4)))),
            close=Price(value=d(str(round(c, 4)))),
        ),
        volume=Quantity(value=d("1000")),
        timestamp=T0 + timedelta(minutes=i),
    )


def _levels(sig: object) -> tuple[object, object]:
    b = getattr(sig, "bracket", None)
    if b is not None:
        return (b.stop.value, b.target.value)
    m = sig.metadata  # type: ignore[attr-defined]
    return (m.get("stop_loss_price"), m.get("target_price"))


def _fingerprint(strategy: object) -> tuple[int, str, bool]:
    sigs = []
    for i, c in enumerate(_closes()):
        s = strategy.on_bar(_Ctx(i), _candle(i, c))  # type: ignore[attr-defined]
        if s is not None:
            sigs.append(s)
    h = hashlib.sha256()
    has_bracket = False
    for s in sigs:
        lv = tuple(None if x is None else round(float(x), 6) for x in _levels(s))
        has_bracket = has_bracket or lv != (None, None)
        meta = {k: v for k, v in s.metadata.items() if k not in ("stop_loss_price", "target_price")}
        h.update(
            repr(
                (s.direction.value, s.reason, s.strength, s.timestamp, sorted(meta.items()), lv)
            ).encode()
        )
    return len(sigs), h.hexdigest()[:16], has_bracket


_TABLE = {
    "bracket_breakout": (lambda: BracketBreakoutStrategy("t", REL)),
    "mean_reversion": (lambda: MeanReversionStrategy("t", REL)),
    "sma_cross": (lambda: SmaCrossStrategy("t", REL)),
}

_EXPECTED = {
    # Entries only: the exit is the engine's protective legs, and this harness
    # holds no position for the strategy's backstop exit to act on.
    "bracket_breakout": (32, "3779ceca04dbabd0", True),
    "mean_reversion": (11, "d70bc147c3198e8b", False),
    "sma_cross": (10, "8a6578598da27200", False),
}


@pytest.mark.parametrize("name", sorted(_TABLE))
def test_strategy_signals_unchanged_and_bracket_only_where_declared(name: str) -> None:
    """Count, content hash and bracket presence per strategy."""
    count, digest, has_bracket = _fingerprint(_TABLE[name]())
    assert (count, digest, has_bracket) == _EXPECTED[name]
    assert has_bracket is (name == "bracket_breakout")
