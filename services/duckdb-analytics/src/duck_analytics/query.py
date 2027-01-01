"""QueryService — guarded, read-only SQL execution with result metadata.

Guards:
- Exactly one SELECT/WITH statement over the allowlisted views, decided by
  DuckDB's own parser (``_sql.check_read_only``), not text matching: DDL/DML,
  ATTACH/COPY/PRAGMA/SET, multi-statement strings, table functions (file
  readers), quoted-path tables and host-leaking scalars are rejected before
  the catalog connection sees the SQL.
- Server-side row cap: an extra ``LIMIT cap+1`` is wrapped around the user's
  SQL; the extra row is the truncation signal, so no second full scan is ever
  needed and ``total_row_count`` reports unknown (None) on truncation.
- Statement timeout: the query is interrupted after
  ``AnalyticsConfig.statement_timeout_s`` seconds.
- Retry-once on read IO errors (backfills rewrite partition files in place;
  a concurrent reader can observe a torn file).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import duckdb

from duck_analytics._sql import QueryNotAllowedError, check_read_only
from duck_analytics.catalog import DuckDBCatalog
from duck_analytics.config import AnalyticsConfig


class QueryTimeoutError(RuntimeError):
    """Raised when DuckDB interrupts a statement after exceeding timeout."""


def _is_transient_read_error(exc: BaseException) -> bool:
    """True for torn-parquet read errors caused by concurrent upsert rewrites."""
    if isinstance(exc, duckdb.IOException):
        return True
    if isinstance(exc, duckdb.Error):
        msg = str(exc)
        return "TProtocolException" in msg or "don't know what type" in msg
    return False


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
        check_read_only(sql)

    def _apply_limit(self, sql: str, limit: int) -> tuple[str, bool]:
        """Wrap SQL so the service cap cannot be bypassed by caller SQL."""
        return f"SELECT * FROM ({sql.rstrip().rstrip(';')}\n) AS _limited_q LIMIT {limit}", True

    # ------------------------------------------------------------------ exec

    def execute(
        self,
        sql: str,
        params: dict[str, object] | list[object] | None = None,
        *,
        limit: int | None = None,
        require_complete: bool = False,
        include_fingerprint: bool = True,
    ) -> QueryResult:
        """Run *sql* read-only. Named params use DuckDB ``$name`` syntax.

        Raw SQL is never classified as verified point-in-time safe. Scanner
        wrappers expose that property separately after constructing a bounded
        query.
        """
        self._validate(sql)
        cap = min(limit or self._config.default_row_limit, self._config.max_row_limit)
        # cap+1: the extra row is the truncation signal — no count re-run.
        limited_sql, _applied = self._apply_limit(sql, cap + 1)

        con = self._catalog.connection
        args: list[object] | dict[str, object] = params if params is not None else []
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
            except duckdb.InterruptException as exc:
                raise QueryTimeoutError(f"query timed out after {timeout_s}s") from exc
            except duckdb.Error as e:
                if not _is_transient_read_error(e):
                    raise
                # Torn parquet file or drained live delta during compaction — refresh & retry once.
                if callable(getattr(self._catalog, "refresh_views", None)):
                    try:
                        self._catalog.refresh_views()
                    except (FileNotFoundError, duckdb.Error):
                        pass
                try:
                    rel = con.execute(limited_sql, args)
                    rows = rel.fetchall()
                    col_names = [c[0] for c in (rel.description or [])]
                except duckdb.InterruptException as exc:
                    raise QueryTimeoutError(f"query timed out after {timeout_s}s") from exc
                except duckdb.Error as retry_exc:
                    if _is_transient_read_error(retry_exc):
                        raise RuntimeError(
                            f"data file unreadable after retry (concurrent rewrite?): {e}"
                        ) from e
                    raise
            finally:
                if timer is not None:
                    timer.cancel()

            elapsed_ms = (time.perf_counter() - start) * 1000.0
            truncated = len(rows) > cap
            rows = rows[:cap]
            if truncated and require_complete:
                raise QueryNotAllowedError(f"query result truncated at {cap} rows")

        return QueryResult(
            columns=col_names,
            rows=rows,
            row_count=len(rows),
            # Exact totals cost a second full scan of caller SQL inside the
            # execution lock; cap+1 already proved truncation, so the count is
            # reported unknown rather than doubling the hold time.
            total_row_count=None,
            truncated=truncated,
            elapsed_ms=round(elapsed_ms, 2),
            point_in_time_safe=False,
            dataset_fingerprint=(
                self._catalog.dataset_fingerprint if include_fingerprint else ""
            ),
        )


__all__ = ["QueryService", "QueryResult", "QueryNotAllowedError", "QueryTimeoutError"]
