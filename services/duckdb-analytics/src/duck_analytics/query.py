"""QueryService — guarded, read-only SQL execution with result metadata.

Guards:
- SELECT/WITH statements only; mutations, ATTACH/COPY/INSTALL/PRAGMA/CALL and
  multi-statement strings are rejected before touching DuckDB. Keywords
  inside single-quoted literals are ignored (a symbol named 'DROP' is data).
- Server-side row cap: an extra ``LIMIT`` is appended when the user's SQL has
  none; results beyond the cap are reported as ``truncated``.
- Statement timeout: the query is interrupted after
  ``AnalyticsConfig.statement_timeout_s`` seconds. The truncated-result
  count re-run is bounded by the same timeout.
- Retry-once on read IO errors (backfills rewrite partition files in place;
  a concurrent reader can observe a torn file).
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass

import duckdb

from duck_analytics.catalog import DuckDBCatalog
from duck_analytics.config import AnalyticsConfig

_FORBIDDEN = (
    "INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER", "ATTACH",
    "DETACH", "COPY", "EXPORT", "IMPORT", "INSTALL", "LOAD", "CALL",
    "PRAGMA", "SET", "VACUUM", "GRANT", "REVOKE", "CHECKPOINT",
)

# Table allowlist — only these views may appear in FROM / JOIN clauses.
_ALLOWED_TABLES = frozenset({"ohlcv", "ohlcv_raw"})

# File-read functions that must never appear anywhere in the SQL.
_FILE_READ_PATTERNS = (
    "READ_CSV", "READ_PARQUET", "READ_JSON", "READ_TEXT", "READ_BLOB",
    "SNIFF_CSV", "GLOB(", "_SCAN(",
)

# Keywords that end a FROM/JOIN table list at the current query level: a
# comma after one of these separates expressions, not table references.
_CLAUSE_ENDERS = frozenset({
    "WHERE", "GROUP", "ORDER", "LIMIT", "HAVING", "WINDOW",
    "UNION", "EXCEPT", "INTERSECT", "OFFSET", "FETCH",
})

# Previous significant token marking ``TABLE <name>`` as a query term (the
# ``SELECT * FROM <name>`` shorthand) rather than an ordinary identifier.
_TABLE_TERM_PREVIOUS = frozenset({
    "", "(", "EXISTS", "UNION", "EXCEPT", "INTERSECT", "ALL",
})

# DuckDB dollar-quoted string opener: ``$$`` or ``$tag$`` (tag follows
# identifier rules — unicode letters allowed — and cannot start with a
# digit: ``$1`` is a parameter, not an opener).
_DOLLAR_QUOTE_RE = re.compile(r"\$(?:[^\W\d]\w*)?\$")

# A transformed double-quoted identifier span (see _guard_code), blanked
# before the file-read pattern scan so inert alias text cannot trip it.
_QUOTED_IDENT_RE = re.compile(r'"(?:[^"]|"")*"')


class QueryNotAllowedError(ValueError):
    """Raised when a statement fails the read-only guard."""


@dataclass(frozen=True, slots=True)
class QueryResult:
    """Rows plus execution metadata for callers/MCP."""

    columns: list[str]
    rows: list[tuple]
    row_count: int
    total_row_count: int | None  # None when unknown (LIMIT hit without count)
    truncated: bool
    elapsed_ms: float
    point_in_time_safe: bool
    dataset_fingerprint: str


def _first_keyword(sql: str) -> str:
    stripped = sql.strip().lstrip("( \n\t")
    return stripped.split(None, 1)[0].upper() if stripped else ""


def _guard_code(sql: str) -> str:
    """Guard-only view of *sql*: literals blanked, comments removed.

    Single left-to-right scan handling whichever construct starts first:

    - ``'...'`` plain literal (doubled ``''`` escapes) → placeholder ``''``.
    - ``E'...'`` escape string (backslash escapes apply) → ``''``.
    - ``$$...$$`` / ``$tag$...$tag$`` dollar-quoted string → ``''``.
    - ``"..."`` quoted identifier (doubled ``""`` escapes) → one atomic
      token, inner text preserved except whitespace/``(),;`` become
      ``_`` so nothing inside it — comment markers, quotes, commas,
      parens, CTE syntax — can affect any downstream guard scan, while
      the inner name stays available for table validation.
    - ``/* ... */`` comment (non-nested; unterminated runs to end) or
      ``--`` comment to end-of-line → one space.

    One pass matters: two sequential passes let an apostrophe inside a
    comment (``-- don't``) open a phantom literal that swallows the code
    up to the next quote — exactly where a hidden table reference could
    sit — and let a ``--`` inside a block comment eat the rest of the
    line. Every guard scan (first keyword, forbidden words, CTE
    extraction, paren context, tokenizer) runs on this text, so comments
    can neither glue tokens together (``FROM/**/pg_tables``), hide a
    query context (``( /*x*/ SELECT ...``), nor smuggle a fake CTE name
    past the allowlist. The original SQL is what executes.
    """
    out: list[str] = []
    i = 0
    while i < len(sql):
        c = sql[i]
        if c == "'":
            i += 1
            while i < len(sql):
                if sql[i] != "'":
                    i += 1
                elif sql[i + 1 : i + 2] == "'":  # doubled quote = escape
                    i += 2
                else:
                    i += 1
                    break
            out.append("''")
        elif (
            c in "eE"
            and sql[i + 1 : i + 2] == "'"
            and not (i > 0 and (sql[i - 1].isalnum() or sql[i - 1] in "_$"))
        ):
            # E'...' escape string: backslash escapes the next char.
            i += 2
            while i < len(sql):
                if sql[i] == "\\":
                    i += 2
                elif sql[i] == "'":
                    if sql[i + 1 : i + 2] == "'":
                        i += 2
                    else:
                        i += 1
                        break
                else:
                    i += 1
            out.append("''")
        elif c == '"':
            i += 1
            inner: list[str] = []
            closed = False
            while i < len(sql):
                if sql[i] != '"':
                    inner.append(sql[i])
                    i += 1
                elif sql[i + 1 : i + 2] == '"':  # doubled quote = escape
                    inner.append('""')
                    i += 2
                else:
                    i += 1
                    closed = True
                    break
            sanitized = "".join(
                "_" if (ch.isspace() or ch in "(),;") else ch
                for ch in "".join(inner)
            )
            out.append(f'"{sanitized}"' if closed else f'"{sanitized}')
        elif c == "$" and (m := _DOLLAR_QUOTE_RE.match(sql, i)):
            end = sql.find(m.group(0), m.end())
            out.append("''")
            i = len(sql) if end < 0 else end + len(m.group(0))
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            out.append(" ")
            i = len(sql) if end < 0 else end + 2
        elif sql.startswith("--", i):
            end = sql.find("\n", i + 2)
            out.append(" ")
            i = len(sql) if end < 0 else end
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _table_component(tok: str) -> str:
    """Last dot-separated component of a table token, quotes removed.

    Dots inside a double-quoted span do not split (``"a.b"`` is one
    identifier), and ``""`` unescapes to ``"`` — so ``"ohlcv"`` validates
    as ``ohlcv`` and ``"information_schema"."tables"`` as ``tables``.
    """
    parts: list[str] = []
    cur: list[str] = []
    in_quote = False
    i = 0
    while i < len(tok):
        c = tok[i]
        if c == '"':
            if in_quote and tok[i + 1 : i + 2] == '"':
                cur.append('""')
                i += 2
                continue
            in_quote = not in_quote
            cur.append(c)
            i += 1
        elif c == "." and not in_quote:
            parts.append("".join(cur))
            cur = []
            i += 1
        else:
            cur.append(c)
            i += 1
    parts.append("".join(cur))
    name = parts[-1]
    if len(name) >= 2 and name.startswith('"') and name.endswith('"'):
        name = name[1:-1]
    return name.replace('""', '"')


def _next_significant(tokens: list[str], i: int) -> str:
    """First non-empty token after index *i* (paren separators included)."""
    for raw in tokens[i + 1:]:
        tok = raw.strip()
        if tok:
            return tok
    return ""


def _contains_forbidden(sql: str) -> str | None:
    code = _guard_code(sql).upper()
    tokens = code.replace("(", " ").replace(")", " ").replace(";", " ").split()
    for word in _FORBIDDEN:
        if any(tok == word or tok.startswith(word + "(") for tok in tokens):
            return word
    return None


class QueryService:
    """Execute read-only SQL against the catalog's views."""

    def __init__(
        self,
        catalog: DuckDBCatalog,
        config: AnalyticsConfig | None = None,
    ) -> None:
        self._catalog = catalog
        self._config = config or AnalyticsConfig()

    # ------------------------------------------------------------------ guard

    def _validate(self, sql: str) -> None:
        code = _guard_code(sql)
        first = _first_keyword(code)
        if first not in ("SELECT", "WITH"):
            raise QueryNotAllowedError(
                f"only SELECT/WITH queries are allowed (got {first!r})"
            )
        body = code.strip().rstrip(";")
        if ";" in body:
            # Allow one trailing semicolon only.
            raise QueryNotAllowedError("multiple statements are not allowed")
        forbidden = _contains_forbidden(sql)
        if forbidden is not None:
            raise QueryNotAllowedError(f"forbidden keyword: {forbidden}")
        # Deny arbitrary file-read functions (Phase 0 security). Quoted
        # identifier spans are blanked first: inert alias text such as
        # ``AS "read_parquet"`` is not a function call (a quoted *table*
        # with such a name is still rejected by the allowlist below).
        code_upper = _QUOTED_IDENT_RE.sub('""', code).upper()
        for pattern in _FILE_READ_PATTERNS:
            if pattern in code_upper:
                raise QueryNotAllowedError(
                    f"forbidden file-read pattern: {pattern}"
                )
        # Allowlist FROM/JOIN targets — only ohlcv / ohlcv_raw.
        self._check_table_allowlist(sql)

    def _check_table_allowlist(self, sql: str) -> None:
        """Reject SQL that references tables outside the allowlist.

        Every FROM/JOIN target is checked at every nesting depth — a
        subquery, CTE body, or EXISTS clause is not a hiding place. A FROM
        inside a non-query parenthesised expression (``EXTRACT(x FROM y)``,
        ``TRIM(... FROM ...)``) is not a table source and is ignored: a
        paren group counts as a query context when its first token is
        SELECT, WITH or TABLE. Quoted-string table references
        (``FROM '<file>'``) are rejected explicitly — after literal
        stripping they appear as the placeholder token ``''``.

        Commas are tokens too: a comma in a FROM/JOIN table list at the
        current query level (``FROM ohlcv , pg_tables``) re-arms table
        expectation, so the next reference is validated like any other.
        Commas in a select list, a clause after WHERE/GROUP BY/..., or
        inside a nested paren are not table separators. A ``TABLE <name>``
        query term (``(TABLE t)``, ``EXISTS (TABLE t)``, a UNION branch)
        is validated the same way, since it carries no FROM/JOIN keyword.

        Double-quoted identifiers arrive as single sanitized tokens (see
        ``_guard_code``); ``_table_component`` strips the quotes (dots
        inside a span do not split), so ``"ohlcv"`` validates by its
        inner name and ``"information_schema"."tables"`` is rejected.
        """
        code = _guard_code(sql).upper()
        # Collect CTE names so FROM <cte_alias> is not rejected. Names may
        # be double-quoted (``WITH "my cte" AS (…`` — guard code has the
        # inner space sanitized to ``_``). Quoted-span *contents* cannot
        # fabricate a match here: guard code contains no whitespace,
        # comma or paren from inside a quoted identifier.
        cte_names: set[str] = set()
        with_re = r'\bWITH\b(?:\s+RECURSIVE)?\s+"?(\w+)"?(?:\s*\([^)]*\))?\s+AS\s*\('
        for m in re.finditer(with_re, code):
            cte_names.add(m.group(1))
        # Also match subsequent CTE definitions: , name AS (
        for m in re.finditer(r',\s*"?(\w+)"?\s+AS\s*\(', code):
            cte_names.add(m.group(1))

        # Individual tokens: parens and commas are their own tokens, so
        # spaced and attached forms (``ohlcv , t``, ``ohlcv,t``) alike
        # surface the comma instead of gluing it to a neighbour.
        tokens = re.findall(r"\(|\)|,|[^\s(),]+", code)
        expect_table = False
        prev_tok = ""
        # Stacks over open parens. paren_is_query: True = query context
        # (SELECT/WITH/TABLE ...). table_active: whether the current level
        # is inside a FROM/JOIN table list (a comma there re-arms
        # expect_table). Index 0 is the top level; "(" pushes a level
        # whose table_active starts False and ")" pops it, restoring the
        # enclosing level's state (``FROM (SELECT ...) t , other``).
        paren_is_query: list[bool] = []
        table_active: list[bool] = [False]
        for i, tok in enumerate(tokens):
            if tok == "(":
                paren_is_query.append(
                    _next_significant(tokens, i) in ("SELECT", "WITH", "TABLE")
                )
                table_active.append(False)
                # Parenthesised table source (subquery): the FROM/JOIN
                # targets inside are validated as tokens arrive; the alias
                # after the matching ")" is an ordinary ignored token.
                expect_table = False
                prev_tok = tok
                continue
            if tok == ")":
                if paren_is_query:
                    paren_is_query.pop()
                if len(table_active) > 1:
                    table_active.pop()
                expect_table = False
                prev_tok = tok
                continue
            if tok == ",":
                if table_active[-1]:
                    expect_table = True
                prev_tok = tok
                continue
            if tok in ("FROM", "JOIN"):
                if not paren_is_query or paren_is_query[-1]:
                    expect_table = True
                    table_active[-1] = True
                prev_tok = tok
                continue
            if tok in _CLAUSE_ENDERS and not expect_table:
                table_active[-1] = False
                prev_tok = tok
                continue
            if (
                tok == "TABLE"
                and not expect_table
                and prev_tok in _TABLE_TERM_PREVIOUS
            ):
                expect_table = True
                prev_tok = tok
                continue
            if expect_table:
                expect_table = False
                if tok == "AS":
                    # skip alias keyword + next token is alias name
                    prev_tok = tok
                    continue
                if tok == "''":
                    raise QueryNotAllowedError(
                        "quoted-string table references are not allowed "
                        f"(table allowlist: {_ALLOWED_TABLES})"
                    )
                table = _table_component(tok)
                if table not in cte_names and table.lower() not in _ALLOWED_TABLES:
                    raise QueryNotAllowedError(
                        f"table {table!r} not in allowlist {_ALLOWED_TABLES}"
                    )
            prev_tok = tok

    def _apply_limit(self, sql: str, limit: int) -> tuple[str, bool]:
        """Wrap SQL so the service cap cannot be bypassed by caller SQL."""
        return f"SELECT * FROM ({sql.rstrip().rstrip(';')}) AS _limited_q LIMIT {limit}", True

    # ------------------------------------------------------------------ exec

    def execute(
        self,
        sql: str,
        params: dict[str, object] | list[object] | None = None,
        *,
        limit: int | None = None,
        require_complete: bool = False,
    ) -> QueryResult:
        """Run *sql* read-only. Named params use DuckDB ``$name`` syntax.

        Raw SQL is never classified as verified point-in-time safe. Scanner
        wrappers expose that property separately after constructing a bounded
        query.
        """
        self._validate(sql)
        cap = min(limit or self._config.default_row_limit, self._config.max_row_limit)
        limited_sql, _applied = self._apply_limit(sql, cap)

        con = self._catalog.connection
        args: list[object] | dict[str, object] = (
            params if params is not None else []
        )
        start = time.perf_counter()
        timer: threading.Timer | None = None
        timeout_s = self._config.statement_timeout_s
        with self._catalog.execution_lock:
          try:
            if timeout_s and timeout_s > 0:
                timer = threading.Timer(timeout_s, con.interrupt)
                timer.daemon = True
                timer.start()
            rel = con.execute(limited_sql, args)
            rows = rel.fetchall()
            col_names = [c[0] for c in (rel.description or [])]
          except duckdb.IOException as e:
            # Torn parquet file during a concurrent upsert rewrite — retry once.
            try:
                rel = con.execute(limited_sql, args)
                rows = rel.fetchall()
                col_names = [c[0] for c in (rel.description or [])]
            except duckdb.IOException:
                raise RuntimeError(
                    f"data file unreadable after retry (concurrent rewrite?): {e}"
                ) from e
          finally:
            if timer is not None:
                timer.cancel()

          elapsed_ms = (time.perf_counter() - start) * 1000.0
          truncated = len(rows) >= cap
          total: int | None = None
          if truncated:
              # Best-effort true count so callers know what they missed.
              # Runs inside the lock to avoid racing with schema changes.
              # Re-arm the same interrupt timer (the first timer was
              # cancelled above): an unbounded re-run of caller SQL inside
              # the lock would outlive statement_timeout_s. On timeout the
              # count is reported unknown (None).
              count_timer: threading.Timer | None = None
              try:
                  if timeout_s and timeout_s > 0:
                      count_timer = threading.Timer(timeout_s, con.interrupt)
                      count_timer.daemon = True
                      count_timer.start()
                  count_sql = f"SELECT count(*) FROM ({sql.rstrip().rstrip(';')}) AS _q"
                  total = int(con.execute(count_sql, args).fetchone()[0])  # type: ignore[index]
              except Exception:
                  total = None
              finally:
                  if count_timer is not None:
                      count_timer.cancel()
          if truncated and require_complete:
              raise QueryNotAllowedError(f"query result truncated at {cap} rows")

        return QueryResult(
            columns=col_names,
            rows=rows[:cap],
            row_count=len(rows),
            total_row_count=total,
            truncated=truncated,
            elapsed_ms=round(elapsed_ms, 2),
            point_in_time_safe=False,
            dataset_fingerprint=self._catalog.dataset_fingerprint,
        )


__all__ = ["QueryService", "QueryResult", "QueryNotAllowedError"]
