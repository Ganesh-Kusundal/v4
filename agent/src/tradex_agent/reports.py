"""Deterministic markdown reports from stored run rows.

A report is a *transcription*, not an analysis. Every number in it is read from
a stored ``agent_runs`` row — the row the run detail page reads — and no model
is consulted, so a report cannot disagree with the run it cites or invent a
figure the engine never produced. That is the whole reason this is a function
over rows rather than a prompt: a paragraph written by a model about a run is a
second, unverifiable account of the same numbers.

``num_trades`` is a **fill** count and ``num_round_trips`` a closed-position
count. Both are printed, labelled, and a missing pairing is printed as unknown
with the reason — never derived from the fill count.
"""

from __future__ import annotations

from typing import Any

DASH = "—"

_COUNT_KEYS = frozenset({"num_trades", "num_round_trips", "num_rejected", "num_unfilled"})

#: ``(label, metric key)`` in the order a person reads a run: what it made,
#: how risky it was, how often it traded.
_METRIC_ROWS: tuple[tuple[str, str], ...] = (
    ("Total return", "total_return"),
    ("Sharpe", "sharpe"),
    ("Sortino", "sortino"),
    ("Calmar", "calmar"),
    ("Max drawdown", "max_drawdown"),
    ("Win rate", "win_rate"),
    ("Profit factor", "profit_factor"),
    ("Expectancy", "expectancy"),
    ("Exposure", "exposure"),
    ("Ulcer index", "ulcer_index"),
    ("Pain index", "pain_index"),
    ("Fills", "num_trades"),
    ("Round trips", "num_round_trips"),
    ("Rejected", "num_rejected"),
    ("Unfilled", "num_unfilled"),
    ("Fees", "total_fees"),
)


def _format(key: str, value: Any) -> str:
    """A metric as it should appear in the table: counts exact, ratios to 3dp."""
    if value is None:
        return DASH
    if key in _COUNT_KEYS:
        try:
            return str(int(round(float(value))))
        except (TypeError, ValueError):
            return str(value)
    try:
        return f"{float(value):.3f}"
    except (TypeError, ValueError):
        return str(value)


def _section(run: dict[str, Any], index: int) -> list[str]:
    args = run.get("args") or {}
    result = run.get("result") or {}
    metrics = result.get("metrics") or {}

    strategy = str(args.get("strategy") or "run")
    symbol = str(args.get("symbol") or "?")
    interval = str(args.get("interval") or "")
    heading = f"{index}. {strategy} — {symbol} {interval}".rstrip()

    lines = [
        f"## {heading}",
        "",
        f"- Window: {args.get('start', '?')} → {args.get('end', '?')}",
        f"- Run id: `{run.get('run_id', '?')}`",
        f"- Saved: {run.get('created_at', '?')}",
    ]
    if result.get("source"):
        lines.append(f"- Source: {result['source']}")
    if result.get("as_of"):
        lines.append(f"- Last bar: {result['as_of']}")

    lines += ["", "| Metric | Value |", "| --- | --- |"]
    for label, key in _METRIC_ROWS:
        lines.append(f"| {label} | {_format(key, metrics.get(key))} |")

    lines.append("")
    if metrics.get("num_round_trips") is None:
        lines.append(
            "- Round trips are **unknown** for this run: the fills cannot be "
            "paired unambiguously (a multi-symbol run without instruments on "
            "the records). The fill count is not a round-trip count."
        )
    lines.append(
        "- Every figure above was read from the stored run row. No model "
        "generated or edited this report."
    )
    lines.append("")
    return lines


def render_report(runs: list[dict[str, Any]], *, title: str = "TradeX run report") -> str:
    """Render one markdown report over ``runs`` (stored ``agent_runs`` rows).

    Pure and deterministic: same rows in, same markdown out. An empty ``runs``
    list is a caller error (the route refuses it), so it raises rather than
    emitting an empty report that would read like a run with no numbers.
    """
    if not runs:
        raise ValueError("a report needs at least one run")

    lines = [f"# {title or 'TradeX run report'}", ""]
    lines.append(
        f"{len(runs)} stored run{'s' if len(runs) != 1 else ''}. Fills are filled "
        "orders; round trips are closed positions."
    )
    lines.append("")
    for index, run in enumerate(runs, start=1):
        lines += _section(run, index)
    return "\n".join(lines).rstrip() + "\n"
