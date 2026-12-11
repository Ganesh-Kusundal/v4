"""Single lake writer guard (INT-added, master §5 W1B T5).

Raw parquet writes (``pq.write_table``, ``df.to_parquet``, ``write_parquet``,
``ParquetWriter``) may exist only in the storage layer:
``parquet_storage.py`` and ``fundamentals/store.py``. Everything else goes
through ``LakeWriter``/``ParquetStorage.upsert`` (callers may call
``.upsert()`` — the *raw write* is what is confined).

AST-based so docstrings/comments mentioning the calls don't count.
Known violations are listed explicitly (ratchet style, like
``test_unique_toplevel_names``): shrink the list when fixed; a stale entry
fails the second test.
"""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent

_ALLOWED = {
    "market_data/src/tradex_market_data/parquet_storage.py",
    "market_data/src/tradex_market_data/fundamentals/store.py",
}

# Pre-existing violations at refactor-wave-0 (2026-12-11). Remove each entry
# when the fix lands; do not add new ones — route writes through LakeWriter.
_KNOWN_VIOLATIONS = {
    # Test-seeding helper in the duckdb service src tree writes fixture
    # parquet directly. Owner: W4D (move under tests/ or route via writer).
    "services/duckdb-analytics/src/duck_analytics/testing.py",
}

_RAW_WRITES = {"write_table", "to_parquet", "write_parquet", "ParquetWriter"}


def _raw_write_sites() -> dict[str, list[str]]:
    files = subprocess.check_output(
        ["git", "ls-files", "*/src/*.py"], cwd=_ROOT, text=True
    ).split()
    sites: dict[str, list[str]] = {}
    for f in files:
        if f in _ALLOWED:
            continue
        tree = ast.parse((_ROOT / f).read_text())
        hits: list[str] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = ""
            if isinstance(func, ast.Attribute):
                name = func.attr
            elif isinstance(func, ast.Name):
                name = func.id
            if name in _RAW_WRITES:
                hits.append(f"{f}:{node.lineno} {name}")
        if hits:
            sites[f] = hits
    return sites


def test_no_new_raw_parquet_write_sites() -> None:
    sites = _raw_write_sites()
    new = {f: hits for f, hits in sites.items() if f not in _KNOWN_VIOLATIONS}
    assert not new, f"raw parquet writes outside the storage layer: {new}"


def test_known_violations_list_has_no_stale_entries() -> None:
    sites = _raw_write_sites()
    stale = _KNOWN_VIOLATIONS - set(sites)
    assert not stale, f"resolved, remove from _KNOWN_VIOLATIONS: {sorted(stale)}"
