"""Set-wise research evaluation (W3E).

``evaluate_screen`` is the same ``ScreenSpec`` the pipeline's screen stage
evaluates, computed over a lake window in one pass instead of bar by bar. It
computes no fills, no fees and no PnL: a screen selects candidates, it does not
trade them.

The names are prefixed on purpose: ``domain.ports.LakePort`` and
``application.desk.types.Candidate`` already exist, and a public top-level name
lives in one module only (``tests/test_unique_toplevel_names.py``). This port
reads per-instrument bars, which is not the lake port's surface, and a screened
row is not a desk candidate.
"""

from .screen import (
    BarHistoryPort,
    ScreenCandidate,
    ScreenOutcome,
    evaluate_scan,
    evaluate_screen,
)

__all__ = [
    "BarHistoryPort",
    "ScreenCandidate",
    "ScreenOutcome",
    "evaluate_scan",
    "evaluate_screen",
]
