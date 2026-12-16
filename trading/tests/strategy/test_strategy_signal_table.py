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
from tradex_strategy.extensions.strategies.bollinger_breakout import BollingerBreakoutStrategy
from tradex_strategy.extensions.strategies.bracket_breakout import BracketBreakoutStrategy
from tradex_strategy.extensions.strategies.ema_ribbon_pullback import EmaRibbonPullbackStrategy
from tradex_strategy.extensions.strategies.macd_cross import MacdCrossStrategy
from tradex_strategy.extensions.strategies.mean_reversion import MeanReversionStrategy
from tradex_strategy.extensions.strategies.multi_symbol_sma_cross import MultiSymbolSmaCross
from tradex_strategy.extensions.strategies.regime_filtered_supertrend import (
    RegimeFilteredSupertrendStrategy,
)
from tradex_strategy.extensions.strategies.rsi_reversal import RsiReversalStrategy
from tradex_strategy.extensions.strategies.sma_cross import SmaCrossStrategy
from tradex_strategy.extensions.strategies.supertrend_flip import SupertrendFlipStrategy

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
    from tradex_strategy.extensions.strategies.study_base import CandleShim

    study = hasattr(strategy, "_warmup") or isinstance(
        strategy,
        (
            BollingerBreakoutStrategy,
            EmaRibbonPullbackStrategy,
            MacdCrossStrategy,
            RsiReversalStrategy,
            SupertrendFlipStrategy,
            RegimeFilteredSupertrendStrategy,
        ),
    )
    sigs = []
    for i, c in enumerate(_closes()):
        if study:
            candle = CandleShim(T0 + timedelta(minutes=i), c - 0.5, c + 1.0, c - 1.0, c, 1000.0)
        else:
            candle = _candle(i, c)
        s = strategy.on_bar(_Ctx(i), candle)  # type: ignore[attr-defined]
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
    "bollinger_breakout": (lambda: BollingerBreakoutStrategy("t", REL)),
    "bracket_breakout": (lambda: BracketBreakoutStrategy("t", REL)),
    "ema_ribbon_pullback": (lambda: EmaRibbonPullbackStrategy("t", REL)),
    "macd_cross": (lambda: MacdCrossStrategy("t", REL)),
    "mean_reversion": (lambda: MeanReversionStrategy("t", REL)),
    "multi_symbol_sma_cross": (lambda: MultiSymbolSmaCross()),
    "regime_filtered_supertrend": (lambda: RegimeFilteredSupertrendStrategy("t", REL)),
    "rsi_reversal": (lambda: RsiReversalStrategy("t", REL)),
    "sma_cross": (lambda: SmaCrossStrategy("t", REL)),
    "supertrend_flip": (lambda: SupertrendFlipStrategy("t", REL)),
}

_EXPECTED = {
    "bollinger_breakout": (67, "e36fb652a710fe9b", False),
    # Entries only: the exit is the engine's protective legs, and this harness
    # holds no position for the strategy's backstop exit to act on.
    "bracket_breakout": (32, "3779ceca04dbabd0", True),
    "ema_ribbon_pullback": (48, "a89539ca48bcd76a", False),
    "macd_cross": (9, "843590da93773775", False),
    "mean_reversion": (11, "d70bc147c3198e8b", False),
    "multi_symbol_sma_cross": (10, "9a7befeaca5c8dab", False),
    "regime_filtered_supertrend": (9, "8735afdabe6f5ef3", False),
    "rsi_reversal": (12, "fbae6713988e7f2a", False),
    "sma_cross": (10, "8a6578598da27200", False),
    "supertrend_flip": (9, "8735afdabe6f5ef3", False),
}


@pytest.mark.parametrize("name", sorted(_TABLE))
def test_strategy_signals_unchanged_and_bracket_only_where_declared(name: str) -> None:
    """Count, content hash and bracket presence per strategy (also the T6 adoption gate)."""
    count, digest, has_bracket = _fingerprint(_TABLE[name]())
    assert (count, digest, has_bracket) == _EXPECTED[name]
    assert has_bracket is (name == "bracket_breakout")


@pytest.mark.parametrize(
    "module",
    [
        "bollinger_breakout",
        "macd_cross",
        "supertrend_flip",
        "rsi_reversal",
        "regime_filtered_supertrend",
        "ema_ribbon_pullback",
    ],
)
def test_study_strategies_use_incremental_indicators_not_batch(module: str) -> None:
    """W2C T6: no batch-indicator import; the fingerprint table above is the equality gate."""
    import importlib
    import inspect

    src = inspect.getsource(
        importlib.import_module(f"tradex_strategy.extensions.strategies.{module}")
    )
    assert "tradex_analytics.indicators import" not in src
