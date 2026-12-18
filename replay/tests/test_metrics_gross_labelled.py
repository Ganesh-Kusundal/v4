"""R09 (updated): trade metrics now attribute per-order fees on BacktestResult."""

from __future__ import annotations

import inspect
from dataclasses import fields

from tradex_replay.backtest import BacktestResult

NET_METRICS = ("win_rate", "expectancy")


def test_gross_metrics_is_empty_and_cost_by_order_exists():
    by_name = {f.name: f for f in fields(BacktestResult)}
    assert {"win_rate", "profit_factor", "expectancy", "cost_by_order"} <= set(by_name)
    assert tuple(by_name["gross_metrics"].default) == ()


def test_docs_reflect_fee_attribution_accurately():
    lines = inspect.getsource(BacktestResult).splitlines()

    def _doc_for(name: str) -> str:
        i = next(n for n, text in enumerate(lines) if text.strip().startswith(f"{name}:"))
        j = i
        while lines[j - 1].strip().startswith("#:"):
            j -= 1
        return " ".join(lines[j:i]).lower()

    for name in NET_METRICS:
        assert "net of fees" in _doc_for(name), name
    assert "gross_pnl" in _doc_for("profit_factor")
