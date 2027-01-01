"""DuckDBCatalog — owns the connection and registered views.

Two views over the same scan:

- ``ohlcv_raw``: every stored bar, hive columns (``symbol``/``year``/``month``)
  extracted by ``hive_partitioning=true``. Includes phantom post-market bars.
- ``ohlcv``: default analytical surface — bars inside the 09:15–15:30 IST
  session only, matching ``ParquetStorage.read(strip_post_market=True)``.

The store's ``timestamp`` column is tz-naive IST wall time
(``parquet_storage.py`` strips tz on write), so every comparison here uses
naive ``TIME``/``TIMESTAMP`` literals. Never introduce TIMESTAMPTZ.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
from datetime import datetime
from glob import iglob
from pathlib import Path

import duckdb

from duck_analytics.config import MARKET_CLOSE, MARKET_OPEN, AnalyticsConfig

_LIVE_DATE_RE = re.compile(r"date=(\d{4})-(\d{2})-\d{2}")


def _live_delta_months(files: list[str]) -> set[tuple[int, int]]:
    months: set[tuple[int, int]] = set()
    for path in files:
        if m := _LIVE_DATE_RE.search(path):
            months.add((int(m.group(1)), int(m.group(2))))
    return months


class DuckDBCatalog:
    """Lazy, read-only DuckDB connection with the ohlcv views registered.

    Usage::

        cat = DuckDBCatalog()
        con = cat.connection          # registers views on first access
        con.execute("SELECT count(*) FROM ohlcv WHERE symbol='RELIANCE'")
    """

    def __init__(self, config: AnalyticsConfig | None = None) -> None:
        self._config = config or AnalyticsConfig()
        self._con: duckdb.DuckDBPyConnection | None = None
        self._registered_live: bool = False
        self._lock = threading.RLock()

    @property
    def execution_lock(self) -> threading.RLock:
        return self._lock

    def _live_delta_glob(self) -> str:
        return str(
            Path(self._config.base_path).parent
            / "ohlcv_live"
            / "date=*"
            / "minute=*.parquet"
        )

    def _live_delta_files(self) -> list[str]:
        return sorted(iglob(self._live_delta_glob()))

    def _has_matching_live_files(self, live_files: list[str]) -> bool:
        if not live_files:
            return False
        if not self._config.months:
            return True
        wanted = {(int(y), int(m)) for y, m in self._config.months}
        return bool(wanted & _live_delta_months(live_files))

    def refresh_views(self) -> None:
        """Re-register views under the catalog lock if the connection is open."""
        with self._lock:
            if self._con is not None:
                self._register_views(self._con)

    @property
    def dataset_fingerprint(self) -> str:
        """Stable identity for the configured input files and policy.

        Recomputed on every access (no permanent memoization) so that
        file changes during a long-running session are detected.
        """
        digest = hashlib.sha256()
        digest.update(str(Path(self._config.glob).resolve()).encode())
        digest.update(f"|{MARKET_OPEN}|{MARKET_CLOSE}|IST".encode())
        # The files these views read, not the whole lake: a scoped catalog used
        # to walk and stat all ~27,000 files (2s+) on every query it answered.
        files = {f for pattern in self._config.globs() for f in iglob(pattern)}
        files.update(self._live_delta_files())
        # The root is resolved once above; resolving each file as well lstats
        # every parent folder and took longer than the query it labelled.
        base = str(self._config.base_path)
        for path in sorted(files):
            try:
                stat = os.stat(path)
            except FileNotFoundError:
                continue
            digest.update(
                f"|{path.removeprefix(base)}|{stat.st_size}|{stat.st_mtime_ns}".encode()
            )
        return digest.hexdigest()

    # ------------------------------------------------------------------ setup

    @property
    def connection(self) -> duckdb.DuckDBPyConnection:
        """Connection with views registered; created on first access."""
        with self._lock:
            if self._con is None:
                con = duckdb.connect(":memory:")
                con.execute(f"SET memory_limit='{self._config.memory_limit}'")
                con.execute(f"SET threads={self._config.threads}")
                # Agent SQL must never trigger an extension download: with
                # autoload on, merely naming an unknown function makes DuckDB
                # fetch and load a binary from the extension repository.
                con.execute("SET autoinstall_known_extensions=false")
                con.execute("SET autoload_known_extensions=false")
                self._register_views(con)
                self._con = con
            elif self._has_matching_live_files(self._live_delta_files()) != self._registered_live:
                self._register_views(self._con)
            return self._con

    def _register_views(self, con: duckdb.DuckDBPyConnection) -> None:
        globs = self._config.globs()
        live_files = self._live_delta_files()
        has_live = self._has_matching_live_files(live_files)
        if not globs and not has_live:
            raise FileNotFoundError("no datalake partitions match the requested symbols/months")
        # Types are pinned: left to detection, the zero-padded ``month=09``
        # directories made ``month`` a VARCHAR, so ``month >= 10`` was a binder
        # error and ``month = 9`` silently matched nothing.
        hive_types = "{'symbol': VARCHAR, 'year': BIGINT, 'month': BIGINT}"
        session_where = (
            f"CAST(timestamp AS TIME) >= TIME '{MARKET_OPEN}' "
            f"AND CAST(timestamp AS TIME) <= TIME '{MARKET_CLOSE}'"
        )
        live_glob = self._live_delta_glob().replace("'", "''")
        live_where_parts: list[str] = []
        if self._config.symbols:
            syms = ", ".join(
                "'" + s.replace("'", "''") + "'" for s in self._config.symbols
            )
            live_where_parts.append(f"symbol IN ({syms})")
        if self._config.months:
            ym_list = ", ".join(
                f"({int(y)}, {int(m)})" for y, m in self._config.months
            )
            live_where_parts.append(
                f"(CAST(EXTRACT(YEAR FROM timestamp) AS BIGINT), "
                f"CAST(EXTRACT(MONTH FROM timestamp) AS BIGINT)) IN ({ym_list})"
            )
        live_where = (
            f" WHERE {' AND '.join(live_where_parts)}" if live_where_parts else ""
        )
        if not has_live:
            files = ", ".join("'" + g.replace("'", "''") + "'" for g in globs)
            con.execute(
                f"CREATE OR REPLACE VIEW ohlcv_raw AS "
                f"SELECT *, CAST(timestamp AS TIMESTAMP) AS ts "
                f"FROM read_parquet([{files}], hive_partitioning=true, hive_types={hive_types})"
            )
        elif not globs:
            con.execute(
                f"CREATE OR REPLACE VIEW ohlcv_raw AS "
                f"SELECT *, CAST(timestamp AS TIMESTAMP) AS ts, "
                f"CAST(EXTRACT(YEAR FROM timestamp) AS BIGINT) AS year, "
                f"CAST(EXTRACT(MONTH FROM timestamp) AS BIGINT) AS month "
                f"FROM read_parquet(['{live_glob}'], hive_partitioning=false, union_by_name=true)"
                f"{live_where} "
                f"QUALIFY row_number() OVER ("
                f"PARTITION BY symbol, timeframe, timestamp ORDER BY timestamp DESC"
                f") = 1"
            )
        else:
            files = ", ".join("'" + g.replace("'", "''") + "'" for g in globs)
            con.execute(
                f"CREATE OR REPLACE VIEW ohlcv_raw AS "
                f"SELECT * EXCLUDE (_src) FROM ("
                f"SELECT *, CAST(timestamp AS TIMESTAMP) AS ts, 0 AS _src "
                f"FROM read_parquet([{files}], hive_partitioning=true, hive_types={hive_types}) "
                f"UNION ALL BY NAME "
                f"SELECT *, CAST(timestamp AS TIMESTAMP) AS ts, "
                f"CAST(EXTRACT(YEAR FROM timestamp) AS BIGINT) AS year, "
                f"CAST(EXTRACT(MONTH FROM timestamp) AS BIGINT) AS month, "
                f"1 AS _src "
                f"FROM read_parquet(['{live_glob}'], hive_partitioning=false, union_by_name=true)"
                f"{live_where}"
                f") "
                f"QUALIFY row_number() OVER ("
                f"PARTITION BY symbol, timeframe, timestamp ORDER BY _src DESC"
                f") = 1"
            )
        con.execute(
            f"CREATE OR REPLACE VIEW ohlcv AS "
            f"SELECT * FROM ohlcv_raw WHERE {session_where}"
        )
        self._registered_live = has_live

    # ------------------------------------------------------------------ meta

    def list_symbols(self) -> list[str]:
        """Distinct symbols present in any partition."""
        rows = self.connection.execute(
            "SELECT DISTINCT symbol FROM ohlcv_raw ORDER BY symbol"
        ).fetchall()
        return [r[0] for r in rows]

    def date_range(self, symbol: str) -> tuple[datetime, datetime] | None:
        """Min/max timestamp for a symbol (raw view, includes post-market)."""
        rows = self.connection.execute(
            "SELECT min(ts), max(ts) FROM ohlcv_raw WHERE symbol = ?",
            [symbol],
        ).fetchall()
        lo, hi = rows[0]
        if lo is None or hi is None:
            return None
        return lo, hi

    def schema_of(self, view: str = "ohlcv") -> list[tuple[str, str]]:
        """Column name/type pairs for a registered view."""
        if view not in ("ohlcv", "ohlcv_raw"):
            raise ValueError(f"unknown view {view!r}")
        rows = self.connection.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name = ? ORDER BY ordinal_position",
            [view],
        ).fetchall()
        return [(str(name), str(dtype)) for name, dtype in rows]

    def close(self) -> None:
        with self._lock:
            if self._con is not None:
                self._con.close()
                self._con = None

    def __enter__(self) -> DuckDBCatalog:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def default_config_for(repo_hint: Path | None = None) -> AnalyticsConfig:
    """Config resolved against *repo_hint* so MCP can start from any cwd."""
    cfg = AnalyticsConfig()
    if repo_hint is not None:
        cfg = cfg.resolve_base(repo_hint)
    return cfg


__all__ = ["DuckDBCatalog", "default_config_for"]
