"""Shared lake storage, paths, query service, cache, and clock seam."""

from __future__ import annotations

import asyncio
import csv
import glob
import os
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tradex_market_data.cache import (
    SingleFlight,
    TTLCache,
    cached_call,
    start_refresh_if_stale,
)
from tradex_market_data.paths import datalake_root

if TYPE_CHECKING:
    from tradex_interfaces.lake.worker import LakeComputePort

_LAKE_POOL_WORKERS = 2
_lake_pool_lock = threading.Lock()
_lake_pool: ThreadPoolExecutor | None = None
_lake_port_lock = threading.Lock()
_lake_port: LakeComputePort | None = None


def get_lake_port() -> LakeComputePort:
    global _lake_port
    with _lake_port_lock:
        if _lake_port is None:
            from tradex_interfaces.lake.worker import InProcessLakeAdapter

            _lake_port = InProcessLakeAdapter()
        return _lake_port


def set_lake_port(port: LakeComputePort) -> None:
    global _lake_port
    with _lake_port_lock:
        _lake_port = port


def _get_lake_pool() -> ThreadPoolExecutor:
    global _lake_pool
    with _lake_pool_lock:
        if _lake_pool is None:
            _lake_pool = ThreadPoolExecutor(
                max_workers=_LAKE_POOL_WORKERS, thread_name_prefix="lake-query"
            )
        return _lake_pool


async def run_in_lake_pool[T](fn: Callable[..., T], *args: Any) -> T:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_get_lake_pool(), fn, *args)


def shutdown_lake_pool() -> None:
    global _lake_pool
    with _lake_pool_lock:
        pool = _lake_pool
        _lake_pool = None
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)

CACHE_TTL_S = 300.0
CACHE_MAXSIZE = 256

result_cache = TTLCache(maxsize=CACHE_MAXSIZE)
flights = SingleFlight()

#: The service's hard row cap. Every lake statement asks for it together with
#: ``require_complete``, so a result that would not fit raises instead of
#: silently dropping rows and changing a ranking.
LAKE_ROW_CAP = 50_000


def now(tz: Any = None) -> datetime:
    return datetime.now(tz)


def json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def ohlcv_base_path() -> Path:
    return datalake_root() / "ohlcv"


def data_root() -> Path:
    return datalake_root()


def normalize_lake_symbol(raw: str) -> str:
    sym = raw.strip().upper()
    for prefix in ("NSE:", "BSE:", "IDX:"):
        if sym.startswith(prefix):
            sym = sym[len(prefix) :]
            break
    for suffix in (".NS", ".BO"):
        if sym.endswith(suffix):
            sym = sym[: -len(suffix)]
            break
    return sym


def discover_existing_instruments(symbols_filter: list[str] | None) -> list:
    from tradex_domain.instruments import Equity
    from tradex_domain.universe import load_universe

    ohlcv_dir = ohlcv_base_path()
    existing_names = sorted(
        p.name.split("=", 1)[1].upper()
        for p in ohlcv_dir.glob("symbol=*")
        if p.is_dir() and "=" in p.name
    )
    if symbols_filter:
        wanted = {s.strip().upper() for s in symbols_filter if s.strip()}
        existing_set = set(existing_names)
        target_names = sorted(wanted & existing_set)
    else:
        target_names = existing_names

    universe_by_sym: dict[str, Any] = {}
    try:
        for inst in load_universe("nifty500"):
            universe_by_sym[inst.symbol.upper()] = inst
    except (OSError, ValueError, csv.Error):  # missing or malformed CSV
        universe_by_sym = {}

    return [universe_by_sym.get(sym) or Equity.of("NSE", sym) for sym in target_names]


def lake_universe_symbols() -> list[str]:
    """Every stock ``symbol=*`` partition on disk, sorted (benchmarks left out).

    One definition serves both the denominator the coverage floor divides by and
    the member set the ``coverage`` statement enumerates, so the two cannot drift
    into describing different universes. It is a directory listing, not a dated
    membership source — which is exactly why the coverage policy shipped beside
    it says ``exploratory_named_subset``.
    """
    from tradex_market_data.paths import BENCHMARK_SYMBOLS

    ohlcv_dir = ohlcv_base_path()
    return sorted(
        name
        for p in ohlcv_dir.glob("symbol=*")
        if p.is_dir() and "=" in p.name
        and (name := p.name.split("=", 1)[1]) not in BENCHMARK_SYMBOLS
    )


def recent_parquet_files(
    months_back: int = 3, symbols: list[str] | None = None
) -> tuple[list[str], int]:
    ohlcv_dir = ohlcv_base_path()
    existing_symbols = lake_universe_symbols()
    current = now()
    ym_pairs: list[tuple[int, int]] = []
    cur_y, cur_m = current.year, current.month
    for _ in range(max(1, months_back)):
        ym_pairs.append((cur_y, cur_m))
        cur_m -= 1
        if cur_m == 0:
            cur_m = 12
            cur_y -= 1
    files: list[str] = []
    sym_globs = [f"symbol={s}" for s in symbols] if symbols else ["symbol=*"]
    for sym_glob in sym_globs:
        for y, m in ym_pairs:
            pattern = str(
                # data.parquet only: the one file the query service reads.
                ohlcv_dir / sym_glob / f"year={y}" / f"month={m:02d}" / "data.parquet"
            )
            files.extend(glob.glob(pattern))
    if not symbols:
        # A whole-lake scan is a scan of the stock universe: indices and the
        # gold ETF stored for Market Overview would count as advancers,
        # movers and screener rows. A caller that names symbols gets them.
        from tradex_market_data.paths import BENCHMARK_SYMBOLS

        skip = tuple(f"{os.sep}symbol={b}{os.sep}" for b in BENCHMARK_SYMBOLS)
        files = [f for f in files if not any(part in f for part in skip)]
        files.extend(_live_delta_files_for_months(ym_pairs))
    return sorted(files), len(existing_symbols)


def make_query_service(
    symbols: tuple[str, ...] = (), months: tuple[tuple[int, int], ...] = ()
):
    """A query service over the lake, or over only ``symbols``/``months`` of it.

    Scope it whenever the caller knows what it reads: the unscoped views list
    every file in the lake before a filter can prune them (seconds per query),
    while a scoped one names the partitions and answers in a fraction of that.
    Raises ``FileNotFoundError`` when the scope holds no partition at all.
    """
    from duck_analytics import AnalyticsConfig, DuckDBCatalog
    from duck_analytics.query import QueryService

    cfg = AnalyticsConfig(base_path=ohlcv_base_path(), symbols=symbols, months=months)
    cat = DuckDBCatalog(cfg)
    cat.connection.execute("SET enable_progress_bar = false;")
    cat.connection.execute("SET threads TO 4;")
    return cat, QueryService(cat, cfg)


def service_for_files(files: list[str], *, symbols: tuple[str, ...] | None = None):
    """A query service over the partitions ``recent_parquet_files`` chose."""
    scope = [m.groups() for f in files if (m := _PARTITION.search(f))]
    cold_symbols = {s for s, _, _ in scope}
    cold_months = {(int(y), int(mo)) for _, y, mo in scope}
    live_in_files = [f for f in files if _LIVE_FILE.search(f)]
    live_file_months = {
        (int(m.group(1)), int(m.group(2)))
        for f in live_in_files
        if (m := _LIVE_FILE.search(f))
    }
    extra_live_months = _live_delta_months()
    if cold_months:
        min_month = min(cold_months)
        extra_live_months = {ym for ym in extra_live_months if ym >= min_month}
    months = tuple(sorted(cold_months | live_file_months | extra_live_months))
    if symbols is not None:
        scoped_symbols = symbols
    elif live_in_files:
        from tradex_market_data.paths import BENCHMARK_SYMBOLS

        live_syms = _live_delta_symbols(live_in_files) - set(BENCHMARK_SYMBOLS)
        scoped_symbols = tuple(sorted(cold_symbols | live_syms))
    else:
        scoped_symbols = tuple(sorted(cold_symbols))
    return make_query_service(symbols=scoped_symbols, months=months)


_PARTITION = re.compile(r"symbol=([^/\\]+)[/\\]year=(\d+)[/\\]month=(\d+)")
_LIVE_DATE_DIR = re.compile(r"^date=(\d{4})-(\d{2})-\d{2}$")
_LIVE_FILE = re.compile(
    r"ohlcv_live[/\\]date=(\d{4})-(\d{2})-\d{2}[/\\]minute=[^/\\]+\.parquet$"
)


def _live_delta_months() -> set[tuple[int, int]]:
    """(year, month) pairs present in uncompacted ``ohlcv_live/date=*/minute=*.parquet``."""
    live_root = data_root() / "ohlcv_live"
    if not live_root.is_dir():
        return set()
    months: set[tuple[int, int]] = set()
    for day_dir in live_root.glob("date=*"):
        if not day_dir.is_dir():
            continue
        m = _LIVE_DATE_DIR.match(day_dir.name)
        if m and next(day_dir.glob("minute=*.parquet"), None) is not None:
            months.add((int(m.group(1)), int(m.group(2))))
    return months


def _live_delta_files_for_months(ym_pairs: list[tuple[int, int]]) -> list[str]:
    """Live delta parquet files whose ``date=YYYY-MM-DD`` month is in ``ym_pairs``."""
    live_root = data_root() / "ohlcv_live"
    if not live_root.is_dir():
        return []
    wanted = set(ym_pairs)
    files: list[str] = []
    for day_dir in live_root.glob("date=*"):
        if not day_dir.is_dir():
            continue
        m = _LIVE_DATE_DIR.match(day_dir.name)
        if m and (int(m.group(1)), int(m.group(2))) in wanted:
            files.extend(str(p) for p in day_dir.glob("minute=*.parquet") if p.is_file())
    return files


def _live_delta_symbols(live_files: list[str]) -> set[str]:
    if not live_files:
        return set()
    import pyarrow.parquet as pq

    found: set[str] = set()
    for path in live_files:
        try:
            col = pq.read_table(path, columns=["symbol"]).column("symbol")
        except OSError:
            continue
        found.update(str(v) for v in col.unique().to_pylist() if v is not None)
    return found


def gap_metadata(max_date_str: str | None) -> tuple[str, bool]:
    from tradex_domain.market_calendar import NSE_HOLIDAYS
    from tradex_market_data.sync_service import last_closed

    expected_dt = last_closed(now(), set(NSE_HOLIDAYS))
    expected_date_str = expected_dt.date().isoformat()
    has_gap = max_date_str is None or max_date_str < expected_date_str
    return expected_date_str, has_gap


def newest_month() -> tuple[int, int] | None:
    """The newest (year, month) partition across cold OHLCV and live delta dirs."""
    base = ohlcv_base_path()
    candidates: set[tuple[int, int]] = _live_delta_months()
    years = {int(p.name[5:]) for p in base.glob("symbol=*/year=*") if p.name[5:].isdigit()}
    if years:
        year = max(years)
        cold_months = {
            (year, int(p.name[6:]))
            for p in base.glob(f"symbol=*/year={year}/month=*")
            if p.name[6:].isdigit()
        }
        candidates.update(cold_months)
    return max(candidates) if candidates else None


def latest_lake_date(svc=None) -> tuple[str | None, int]:
    """The last stored session day and the stock count (benchmarks left out),
    read from the newest month partition only (the whole-lake scan this
    replaces took 10s+)."""
    existing_symbols = lake_universe_symbols()
    sql = "SELECT max(timestamp)::DATE::VARCHAR AS max_date FROM ohlcv"
    max_date: str | None = None
    newest = newest_month()
    if newest is not None:
        cat, scoped = make_query_service(months=(newest,))
        try:
            res = scoped.execute(sql, limit=1, include_fingerprint=False)
        finally:
            cat.close()
        if res.rows and res.rows[0] and res.rows[0][0] is not None:
            max_date = str(res.rows[0][0])
    if max_date is None and svc is not None:
        # The newest month held no session bar (only phantom post-market ones):
        # fall back to the wide read rather than report an empty lake.
        res = svc.execute(
            f"{sql} WHERE year >= {now().year - 1}",
            limit=1,
            include_fingerprint=False,
        )
        if res.rows and res.rows[0] and res.rows[0][0] is not None:
            max_date = str(res.rows[0][0])
    return max_date, len(existing_symbols)


def invalidate_lake_cache() -> None:
    result_cache.clear()


def mark_lake_cache_stale() -> None:
    """After a live-sync write: serve what is cached while it is recomputed."""
    result_cache.mark_stale(time.monotonic())


def _keep_lake_ok(value: Any) -> bool:
    return isinstance(value, dict) and value.get("ok") is True


def peek_lake_cache(
    key: tuple[Any, ...],
) -> dict[str, Any] | None:
    """Non-blocking cache lookup; returns a shallow copy on fresh or stale hit."""
    result = result_cache.get(key, time.monotonic())
    if result is None:
        return None
    return dict(result) if isinstance(result, dict) else result


def cached_lake_call(
    key: tuple[Any, ...],
    fn: Callable[[], dict[str, Any]],
    ttl_seconds: float = CACHE_TTL_S,
) -> dict[str, Any]:
    result = cached_call(
        result_cache,
        flights,
        key,
        fn,
        ttl_seconds,
        keep=_keep_lake_ok,
    )
    return dict(result) if isinstance(result, dict) else result


async def cached_lake_call_in_pool(
    key: tuple[Any, ...],
    fn: Callable[[], dict[str, Any]],
    ttl_seconds: float = CACHE_TTL_S,
) -> dict[str, Any]:
    """Serve fresh/stale cache hits on the event loop without entering the lake pool."""
    hit = result_cache.get(key, time.monotonic())
    if hit is not None:
        start_refresh_if_stale(
            result_cache, flights, key, fn, ttl_seconds, keep=_keep_lake_ok
        )
        return dict(hit) if isinstance(hit, dict) else hit
    return await run_in_lake_pool(cached_lake_call, key, fn, ttl_seconds)
