"""A public top-level class/function name is defined in one module only.

Two modules defining the same name (``RecoveryResult`` in runtime and execution,
before 1b) make grep, imports and code review ambiguous. New collisions fail;
existing ones are listed below and must be removed from the list once resolved.
"""

from __future__ import annotations

import ast
import collections
import subprocess
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent

# Known collisions. Intentional: per-broker mixins, per-app entry points, route
# handlers vs the use case they call. The rest are debt; shrink this set.
_ALLOWED = {
    "AdminMixin", "MarketDataMixin", "OrdersMixin", "PortfolioMixin",  # dhan/upstox parallel
    "main", "health",  # one per deployable ("create_app" resolved at W3B: gateway app deleted)
    "cancel_order", "modify_order",  # route handler vs application use case
    "StrategyRegistry", "as_decimal", "as_price",
    # W4B desk types collide with domain/strategy names (Quote, MarketView,
    # TradingDay, EquityPoint) — rename pass owed (W5B). HistoryRequest:
    # gateway models vs compat router copy (shell dies 4c).
    "Quote", "MarketView", "TradingDay", "EquityPoint", "HistoryRequest",
    "get_session", "map_order_status", "parse_timestamp",
    # Pre-existing at refactor-base (verified at HEAD 6f889923): gateway vs
    # runtime feed classes. Removed by W3B wave 3a renames (C1: gateway
    # FeedSupervisor -> RebalanceActor; runtime FeedSupervisor -> FeedReadiness).
    # Added by W2A (domain types): remove "instrument_from_id" when W5B makes
    # the brokers copy a re-export. ("Trade" removed by W2B: analytics copy deleted.)
    "instrument_from_id",
    # Gateway compat router (W3B T10) duplicates the still-present gateway
    # shell route/model names. The shell is deleted at 4c (W4F) — remove
    # these entries then.
    "HistoryBatchRequest", "QuotesRequest", "option_chain", "futures",
    "depth", "expired_options", "expired_futures", "expired_candles",
    "fundamentals_batch", "brokers", "history", "history_batch", "metrics",
    "news", "portfolio", "quote", "quotes", "stream",
    # agent tool (interfaces/agent/tools.py, W1E T4) vs replay driver
    # (replay/drivers.py, W3A): same verb, different layers by design.
    "run_backtest",
}


def _collisions() -> dict[str, list[str]]:
    files = subprocess.check_output(
        ["git", "ls-files", "*/src/*.py"], cwd=_ROOT, text=True
    ).split()
    seen: dict[str, set[str]] = collections.defaultdict(set)
    for f in files:
        for n in ast.parse((_ROOT / f).read_text()).body:
            defn = ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
            if isinstance(n, defn) and not n.name.startswith("_"):
                seen[n.name].add(f)
    return {k: sorted(v) for k, v in seen.items() if len(v) > 1}


def test_no_new_duplicate_toplevel_names() -> None:
    new = {k: v for k, v in _collisions().items() if k not in _ALLOWED}
    assert not new, f"name defined in more than one module: {new}"


def test_allow_list_has_no_stale_entries() -> None:
    stale = _ALLOWED - set(_collisions())
    assert not stale, f"resolved, remove from _ALLOWED: {sorted(stale)}"
