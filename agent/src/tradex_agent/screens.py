"""Chat-built intraday screens: one test result for the page, and the saved ones.

A screen is the intraday screener's own filters plus how a pick is traded
(entry, exit, stop, target). ``build_screen_test`` joins today's picks and the
replay over past sessions into one result; the store keeps named screens in a
JSON file beside the agent's other state.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

#: The filters a screen can set, in the order the page shows them.
FILTERS = (
    "scan_time",
    "direction",
    "gap_min_pct",
    "gap_max_pct",
    "pre_ret_min_pct",
    "pre_ret_max_pct",
    "rel_vol_min",
    "rel_vol_max",
    "close_pos_min",
    "above_sma_days",
    "min_price",
    "max_price",
    "rank_by",
    "vol_lookback_days",
)
TRADE_RULES = ("entry_time", "exit_time", "stop_loss_pct", "target_pct", "top_k_per_day")
MAX_SCREENS = 50
_NAME = re.compile(r"[a-z0-9][a-z0-9 _-]{0,39}")


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 2) if values else None


def build_screen_test(
    params: dict[str, Any],
    run: dict[str, Any],
    backtest: dict[str, Any],
    *,
    name: str | None = None,
) -> dict[str, Any]:
    """One screen's result: the picks now, and how its picks did over past sessions."""
    head = {
        "view": "screen_test",
        "name": name,
        "screen": {k: params[k] for k in (*FILTERS, *TRADE_RULES) if params.get(k) is not None},
        "lookback_days": params.get("lookback_days"),
    }
    if backtest.get("ok") is False:
        refusal = {"error": backtest.get("error"), "detail": backtest.get("detail")}
        return {**head, "ok": False, **refusal}
    trades = list(backtest.get("trades") or [])
    by_day: dict[str, list[float]] = {}
    for trade in trades:
        by_day.setdefault(str(trade["date"]), []).append(float(trade["ret_pct"]))
    exits: dict[str, int] = {}
    for trade in trades:
        exits[str(trade["exit_reason"])] = exits.get(str(trade["exit_reason"]), 0) + 1
    return {
        **head,
        "ok": True,
        "source": "datalake",
        "period": backtest.get("period"),
        "rules": backtest.get("rules"),
        "metrics": backtest.get("metrics"),
        "moves": {
            # Gross, while the trade was open: how far picks ran for and against.
            "avg_best_pct": _mean([float(t["best_pct"]) for t in trades]),
            "avg_worst_pct": _mean([float(t["worst_pct"]) for t in trades]),
            "exits": exits,
        },
        "today": {
            "date": run.get("as_of_date"),
            "error": run.get("error") if run.get("ok") is False else None,
            "picks": list(run.get("rows") or []),
        },
        "by_day": [
            {"date": day, "picks": len(rets), "avg_ret_pct": _mean(rets)}
            for day, rets in sorted(by_day.items())
        ],
        "equity_curve": backtest.get("equity_curve"),
        # Last: a long list, and the model's copy of the result is cut at its end.
        "trades": trades,
    }


def default_screens_path() -> Path:
    """``TRADEX_AGENT_SCREENS`` or ``screens.json`` beside the agent's session store."""
    override = os.environ.get("TRADEX_AGENT_SCREENS")
    if override:
        return Path(override)
    from tradex_agent.store import default_db_path

    return default_db_path().with_name("agent_screens.json")


def clean_name(name: str) -> str:
    cleaned = " ".join(str(name or "").lower().split())
    if not _NAME.fullmatch(cleaned):
        raise ValueError(
            f"invalid name: {name!r} (1-40 characters: letters, digits, space, - or _)"
        )
    return cleaned


def load_screens(path: Path | None = None) -> dict[str, dict[str, Any]]:
    target = path or default_screens_path()
    if not target.exists():
        return {}
    data = json.loads(target.read_text())
    return data if isinstance(data, dict) else {}


def _write(screens: dict[str, dict[str, Any]], path: Path | None) -> None:
    target = path or default_screens_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = target.with_suffix(".tmp")
    scratch.write_text(json.dumps(screens, indent=2, sort_keys=True))
    os.replace(scratch, target)  # a crash mid-write leaves the old file whole


def save_screen(name: str, params: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    key = clean_name(name)
    screens = load_screens(path)
    if key not in screens and len(screens) >= MAX_SCREENS:
        raise ValueError(f"invalid name: {MAX_SCREENS} screens are saved already; delete one first")
    screens[key] = {
        "params": {k: v for k, v in params.items() if v is not None},
        "saved_at": datetime.now().isoformat(timespec="seconds"),
    }
    _write(screens, path)
    return screens[key]


def delete_screen(name: str, path: Path | None = None) -> bool:
    key = clean_name(name)
    screens = load_screens(path)
    if key not in screens:
        return False
    del screens[key]
    _write(screens, path)
    return True
