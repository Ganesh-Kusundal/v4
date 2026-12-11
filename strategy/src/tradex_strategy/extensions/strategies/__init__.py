"""User strategy classes — import each strategy module here.

Objects listed in ``__all__`` are validated against the runtime-checkable
``Strategy`` protocol by ``extensions/__init__.py``. Add a new strategy by
dropping a module in this package and importing it below.
"""

from tradex_strategy.extensions.strategies.bollinger_breakout import (
    bollinger_breakout_strategy,
)
from tradex_strategy.extensions.strategies.bracket_breakout import (
    bracket_breakout_definition,
)
from tradex_strategy.extensions.strategies.ema_ribbon_pullback import (
    ema_ribbon_pullback_strategy,
)
from tradex_strategy.extensions.strategies.macd_cross import (
    macd_cross_strategy,
)
from tradex_strategy.extensions.strategies.mean_reversion import (
    mean_reversion_definition,
    mean_reversion_strategy,
)
from tradex_strategy.extensions.strategies.multi_symbol_sma_cross import (
    multi_symbol_sma_cross,
)
from tradex_strategy.extensions.strategies.regime_filtered_supertrend import (
    regime_filtered_supertrend_strategy,
)
from tradex_strategy.extensions.strategies.rsi_reversal import (
    rsi_reversal_strategy,
)
from tradex_strategy.extensions.strategies.sma_cross import (
    sma_cross_definition,
    sma_cross_strategy,
)
from tradex_strategy.extensions.strategies.supertrend_flip import (
    supertrend_flip_strategy,
)

__all__ = [
    "bollinger_breakout_strategy",
    "bracket_breakout_definition",
    "ema_ribbon_pullback_strategy",
    "macd_cross_strategy",
    "mean_reversion_definition",
    "mean_reversion_strategy",
    "multi_symbol_sma_cross",
    "regime_filtered_supertrend_strategy",
    "rsi_reversal_strategy",
    "sma_cross_definition",
    "sma_cross_strategy",
    "supertrend_flip_strategy",
]
