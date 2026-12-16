"""A route module is an adapter: it may not reach for storage, a concrete
broker, or another route module (one-API-surface plan, Phase 6).

``KNOWN`` is what breaks the rule today. It only shrinks: a new violation
fails, and so does a fixed one until its entry is removed here. The lake
entries go with remediation Tasks 2-3, the chart and stream ones with Task 6.
"""

from __future__ import annotations

import ast
from pathlib import Path

_ROUTES = Path(__file__).resolve().parent.parent / "interfaces/src/tradex_interfaces/routes"
_ROUTES_PKG = "tradex_interfaces.routes"
#: Not route modules: shared dependencies, private helpers, and the stream's
#: own parts (one unit split over several files).
_SUPPORT_PREFIXES = ("deps", "_", "stream_")

KNOWN: dict[str, set[str]] = {
    "artifacts.py": {"route:agent"},
    "chart.py": {"storage:ParquetStorage"},
    "deps.py": {"broker:paper"},
    "lake_query.py": {"duckdb", "storage:ParquetStorage", "route:chart"},
    "lake_simulator.py": {"duckdb", "route:chart", "route:lake_query"},
    "market_overview.py": {"route:lake_simulator"},
    "orders.py": {"broker:paper", "route:chart", "route:run_queries"},
    "research.py": {"route:chart"},
    "stream.py": {"storage:ParquetStorage", "route:run_queries"},
}


def _violations(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules, names = [alias.name for alias in node.names], []
        elif isinstance(node, ast.ImportFrom):
            modules, names = [node.module or ""], [alias.name for alias in node.names]
        else:
            continue
        for module in modules:
            if module.split(".")[0] == "duckdb":
                found.add("duckdb")
            if module.endswith("parquet_storage") or "ParquetStorage" in names:
                found.add("storage:ParquetStorage")
            parts = module.split(".")
            if parts[0] == "tradex_brokers" and len(parts) > 1 and parts[1] != "common":
                found.add(f"broker:{parts[1]}")
            targets = (
                [parts[2]] if module.startswith(_ROUTES_PKG + ".")
                else names if module == _ROUTES_PKG else []
            )
            found.update(
                f"route:{t}" for t in targets
                if not t.startswith(_SUPPORT_PREFIXES) and t != path.stem
            )
    return found


def test_route_modules_stay_thin() -> None:
    actual = {
        path.name: found
        for path in sorted(_ROUTES.glob("*.py"))
        if path.name != "__init__.py" and (found := _violations(path))
    }
    assert actual == KNOWN, (
        "a route module imports storage, a concrete broker or another route "
        "module. New: move the logic into market_data, analytics or "
        "application. Fixed: delete its entry from KNOWN."
    )
