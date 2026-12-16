"""Lake SQL in the interface layer goes through the guardrailed QueryService.

A raw ``duckdb.connect()`` bypasses its read-only check, row cap, statement
timeout and the retry on a parquet file caught mid-rewrite by ``tradex sync``.

``routes/lake_query.py`` still holds raw connects (remediation Task 2); it
joins ``MIGRATED`` when that lands.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "interfaces" / "src" / "tradex_interfaces"
MIGRATED = ("cli_lake.py", "routes/lake_simulator.py")


def _raw_connects(path: Path) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "connect"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "duckdb"
    ]


def test_migrated_modules_hold_no_raw_duckdb_connect() -> None:
    found = {name: lines for name in MIGRATED if (lines := _raw_connects(SRC / name))}
    assert not found, f"raw duckdb.connect() calls: {found}"
