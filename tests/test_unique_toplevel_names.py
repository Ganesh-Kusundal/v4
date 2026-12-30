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
    "main",  # one per deployable ("create_app" resolved at W3B: gateway app deleted)
    "cancel_order", "modify_order",  # route handler vs application use case
    "StrategyRegistry", "as_decimal", "as_price",
    # HistoryRequest: gateway models vs compat router copy (shell dies 4c).
    # The W4B desk types now carry desk names (CandidateQuote, MarketEvidence,
    # DeskDay, JournalEquityPoint); get_session, map_order_status and
    # parse_timestamp were renamed or made a re-export in the 2026-12-12 pass.
    # Pre-existing at refactor-base (verified at HEAD 6f889923): gateway vs
    # runtime feed classes. Removed by W3B wave 3a renames (C1: gateway
    # FeedSupervisor -> RebalanceActor; runtime FeedSupervisor -> FeedReadiness).
    # ("Trade" removed by W2B: analytics copy deleted.)
    # agent tool (interfaces/agent/tools.py, W1E T4) vs replay driver
    # (replay/drivers.py, W3A): same verb, different layers by design.
    "run_backtest",
    # Agent tools (agent/tools.py) named after what they wrap: the route
    # handler (market_history, get_portfolio) or the analytics function
    # (compute_indicator). The tool names are the MCP contract.
    "market_history", "get_portfolio", "compute_indicator",
    "run_intraday_screener",  # agent/MCP tool vs lake service: same verb, different layers
    "run_breadth",  # agent/MCP tool vs lake service: same verb, different layers
    # Strategy-local copy of the analytics study; the merge is listed under Backlog in
    # docs/superpowers/plans/2026-12-30-gates-green-and-audit-fixes.md
    "halftrend",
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
