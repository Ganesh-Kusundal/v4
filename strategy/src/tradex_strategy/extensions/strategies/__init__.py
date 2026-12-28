"""User strategy classes — import each strategy module here.

Objects listed in ``__all__`` are validated against the runtime-checkable
``Strategy`` protocol by ``extensions/__init__.py``. Add a new strategy by
dropping a module in this package and importing it below.
"""

from tradex_strategy.extensions.strategies.bracket_breakout import (
    bracket_breakout_definition,
)
from tradex_strategy.extensions.strategies.ema_cross_long import (
    ema_cross_long_definition,
    ema_cross_long_strategy,
)
from tradex_strategy.extensions.strategies.halftrend_momentum import (
    halftrend_momentum_definition,
    halftrend_momentum_strategy,
)
from tradex_strategy.extensions.strategies.mean_reversion import (
    mean_reversion_definition,
    mean_reversion_strategy,
)
from tradex_strategy.extensions.strategies.sma_cross import (
    sma_cross_definition,
    sma_cross_strategy,
)

__all__ = [
    "bracket_breakout_definition",
    "ema_cross_long_definition",
    "ema_cross_long_strategy",
    "halftrend_momentum_definition",
    "halftrend_momentum_strategy",
    "mean_reversion_definition",
    "mean_reversion_strategy",
    "sma_cross_definition",
    "sma_cross_strategy",
]
