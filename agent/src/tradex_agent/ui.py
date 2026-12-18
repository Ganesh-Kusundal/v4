"""OpenUI Lang frames for the cockpit's generated pane.

A frame is a *reference*, never a value. ``Candles("RELIANCE", "1d")`` names a
request the component resolves against our own read-only chart route, and
``Metrics("run_…")`` names a stored run. That is the whole constraint: if a
frame could carry a price, a P&L or a trade count, the pane could display a
number no tool produced, which is the one thing this desk does not do.

The frames therefore composed here, in the backend, from tool results the turn
already has. The model is deliberately not asked to write UI — it answers in
prose and the pane shows what its tools returned. Model-authored frames would
be prettier and would put the numbers back in the model's mouth.
"""

from __future__ import annotations

from typing import Any

#: Intervals the chart route accepts (`INTERVALS` in the cockpit's history
#: client). A tool may be asked for ``1D``; the frame has to speak the route's
#: vocabulary or the component cannot resolve it.
_HISTORY_INTERVALS = {"5m", "15m", "30m", "1h", "1d"}


def _quote(value: object) -> str:
    """Escape a value for an OpenUI Lang string literal."""
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def frame_for(tool: str, args: dict[str, Any], result: Any) -> str | None:
    """The frame a successful tool call earns, or ``None`` when it has none.

    ``None`` is the common answer on purpose: a tool that returned nothing has
    nothing to draw, and an empty window must not produce an empty chart that
    looks like a flat price series.
    """
    if not isinstance(result, dict):
        return None

    if tool == "market_history":
        bars = result.get("bars")
        if not bars:
            return None
        symbol = result.get("symbol") or args.get("symbol")
        interval = str(result.get("interval") or args.get("interval") or "1D").lower()
        if not symbol or interval not in _HISTORY_INTERVALS:
            return None
        return f"root = Stack([Candles({_quote(symbol)}, {_quote(interval)})])"

    if tool == "data_coverage":
        symbol = result.get("symbol")
        if not symbol:
            return None
        return f"root = Stack([Coverage({_quote(symbol)})])"

    return None


def metrics_frame(run_id: str) -> str:
    """The frame for a saved backtest: the run id, never the metrics."""
    return f"root = Stack([Metrics({_quote(run_id)})])"


__all__ = ["frame_for", "metrics_frame"]
