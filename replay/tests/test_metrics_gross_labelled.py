"""R09: win_rate / profit_factor / expectancy are gross of fees and must say so."""

from __future__ import annotations

import inspect
from dataclasses import fields

from tradex_replay.backtest import BacktestResult

GROSS = ("win_rate", "profit_factor", "expectancy")


def test_gross_metrics_are_marked_on_the_result():
    by_name = {f.name: f for f in fields(BacktestResult)}
    assert set(GROSS) <= set(by_name)
    assert tuple(by_name["gross_metrics"].default) == GROSS


def test_docs_do_not_call_gross_metrics_net():
    lines = inspect.getsource(BacktestResult).splitlines()
    for name in GROSS:
        i = next(n for n, text in enumerate(lines) if text.strip().startswith(f"{name}:"))
        j = i
        while lines[j - 1].strip().startswith("#:"):
            j -= 1
        assert "gross of fees" in " ".join(lines[j:i]).lower(), name
    assert "net p&l" not in "\n".join(lines).lower()
