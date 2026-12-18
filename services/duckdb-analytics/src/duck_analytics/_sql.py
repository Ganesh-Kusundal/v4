"""Shared SQL literal helpers — single source for quoting and IN-list building."""

from __future__ import annotations

import json
import threading

import duckdb


def quote_literal(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def symbol_in_list(symbols: list[str]) -> str:
    if not symbols:
        return "AND false"
    return "AND symbol IN (" + ", ".join(quote_literal(s) for s in symbols) + ")"


__all__ = ["quote_literal", "symbol_in_list"]


# --------------------------------------------------------------------- guard
# Read-only guard: DuckDB's own parser decides what a statement *is*; no text
# matching. ``json_serialize_sql`` parses without binding or executing, on a
# private connection so a hostile string never reaches the analytics catalog.

#: Views user SQL may read. Anything else (catalog tables, files, functions
#: that open files) is rejected.
ALLOWED_TABLES = frozenset({"ohlcv", "ohlcv_raw"})
MAX_SQL_CHARS = 100_000
# Scalar functions that leak or mutate host state. Table functions are rejected
# wholesale (every file reader, ``query``, ``duckdb_*``, ``range`` is a
# TABLE_FUNCTION). ``write_log`` writes attacker text into the server log.
_DENIED_FUNCTIONS = frozenset(
    {"getenv", "current_setting", "which_secret", "write_log"}
)
_DENIED_TABLE_REFS = frozenset(
    {"TABLE_FUNCTION", "SHOW_REF", "COLUMN_DATA", "DELIM_GET", "INVALID", "CTE"}
)


class QueryNotAllowedError(ValueError):
    """Raised when a statement fails the read-only guard."""


_parser_con: duckdb.DuckDBPyConnection | None = None
_parser_lock = threading.Lock()


def _parse(sql: str) -> list[dict]:
    global _parser_con
    with _parser_lock:
        if _parser_con is None:
            _parser_con = duckdb.connect(":memory:")
        try:
            raw = _parser_con.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0]
        except duckdb.Error as e:  # parse errors surface as exceptions
            raise QueryNotAllowedError(f"SQL does not parse: {e}") from e
    doc = json.loads(raw)
    if doc.get("error"):
        # Non-SELECT statements (DDL/DML/COPY/ATTACH/PRAGMA/SET/...) land here.
        raise QueryNotAllowedError(
            f"only SELECT/WITH queries are allowed: {doc.get('error_message')}"
        )
    return doc["statements"]


def _walk(n: object, ctes: frozenset[str]) -> None:
    if isinstance(n, list):
        for x in n:
            _walk(x, ctes)
        return
    if not isinstance(n, dict):
        return
    cte_map = (n.get("cte_map") or {}).get("map")
    if cte_map:
        # A CTE is visible to later CTEs and the body, and to itself only when
        # recursive; a body naming a real table of the same name is not shadowed.
        for entry in cte_map:
            # DuckDB 2.x renamed the CTE body key from "query" to "query_node".
            query = entry["value"].get("query") or entry["value"]["query_node"]
            recursive = (query.get("node") or query).get("type") == "RECURSIVE_CTE_NODE"
            _walk(query, ctes | {entry["key"]} if recursive else ctes)
            ctes = ctes | {entry["key"]}
    t = n.get("type")
    if isinstance(t, str) and t in _DENIED_TABLE_REFS:
        raise QueryNotAllowedError(f"table source {t} (file/catalog function) is not allowed")
    if t == "BASE_TABLE":
        name = n["table_name"].lower()
        allow = f"allowlist {sorted(ALLOWED_TABLES)}"
        if n["catalog_name"] or n["schema_name"] not in ("", "main"):
            raise QueryNotAllowedError(
                f"qualified table {n['catalog_name']}.{n['schema_name']}.{name} not in {allow}"
            )
        if "/" in name or "." in name:  # FROM 'file.csv' parses as a table named by the string
            raise QueryNotAllowedError(
                f"quoted-string table references are not allowed (table {allow})"
            )
        if not (name in ALLOWED_TABLES or (name in ctes and not n["schema_name"])):
            raise QueryNotAllowedError(f"table {name!r} not in {allow}")
    fn = n.get("function_name")
    if isinstance(fn, str) and fn.lower() in _DENIED_FUNCTIONS:
        raise QueryNotAllowedError(f"function {fn} is not allowed")
    for k, v in n.items():
        if k != "cte_map":
            _walk(v, ctes)


def check_read_only(sql: str) -> None:
    """Raise QueryNotAllowedError unless *sql* is one SELECT over allowed views."""
    if len(sql) > MAX_SQL_CHARS:
        raise QueryNotAllowedError(f"statement longer than {MAX_SQL_CHARS} characters")
    stmts = _parse(sql)
    if len(stmts) != 1:
        raise QueryNotAllowedError(f"exactly one statement is required (got {len(stmts)})")
    _walk(stmts[0], frozenset())
