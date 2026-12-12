"""Set-wise research evaluation (W3E).

``evaluate_screen`` is the same ``ScreenSpec`` the pipeline's screen stage
evaluates, computed over a lake window in one pass instead of bar by bar. It
computes no fills, no fees and no PnL: a screen selects candidates, it does not
trade them.
"""

from .screen import (
    Candidate,
    LakePort,
    ScreenOutcome,
    evaluate_scan,
    evaluate_screen,
)

__all__ = [
    "Candidate",
    "LakePort",
    "ScreenOutcome",
    "evaluate_scan",
    "evaluate_screen",
]
