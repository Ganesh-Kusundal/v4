"""Guardrailed lake SQL query and plain data reads."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from tradex_interfaces.lake import store


def run_query(
    sql: str,
    limit: int,
    symbols: tuple[str, ...] = (),
    months: tuple[tuple[int, int], ...] = (),
) -> dict[str, Any]:
    import duckdb
    from duck_analytics.query import QueryNotAllowedError, QueryTimeoutError

    try:
        # Unscoped calls pass no arguments, as they always have.
        cat, svc = (
            store.make_query_service(symbols=symbols, months=months)
            if symbols or months
            else store.make_query_service()
        )
    except (FileNotFoundError, ValueError) as exc:
        return {"ok": False, "error": "empty_scope", "detail": str(exc)}
    try:
        res = svc.execute(sql, limit=limit, include_fingerprint=False)
        return {
            "ok": True,
            "source": "datalake",
            "columns": list(res.columns),
            "rows": [[store.json_safe(v) for v in row] for row in res.rows],
            "row_count": res.row_count,
            "truncated": res.truncated,
            "point_in_time_safe": res.point_in_time_safe,
        }
    except QueryNotAllowedError as exc:
        return {"ok": False, "error": "query_not_allowed", "detail": str(exc)}
    except QueryTimeoutError as exc:
        return {"ok": False, "error": "query_timeout", "detail": str(exc)}
    except (duckdb.ProgrammingError, duckdb.DataError) as exc:
        # The caller's SQL is wrong (unknown column, bad cast, syntax): theirs
        # to fix, so not a 500 that reads as "the server broke" and gets retried.
        return {"ok": False, "error": "invalid_sql", "detail": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": "query_failed", "detail": str(exc)}
    finally:
        cat.close()


# The stored type is a plain TIMESTAMP, so the type alone reads as UTC to a client.
LAKE_TIMESTAMP_TIMEZONE = "Asia/Kolkata (IST wall clock, stored without a timezone)"


def run_schema(view: str) -> dict[str, Any]:
    cat, _svc = store.make_query_service()
    try:
        columns = cat.schema_of(view)
    except ValueError as exc:
        return {"ok": False, "error": "invalid_window", "detail": str(exc)}
    finally:
        cat.close()
    return {
        "ok": True,
        "source": "datalake",
        "view": view,
        "columns": [{"name": name, "type": dtype} for name, dtype in columns],
        "timestamp_timezone": LAKE_TIMESTAMP_TIMEZONE,
    }


def run_symbols() -> dict[str, Any]:
    # Partition directory names, not a DISTINCT over 27,000 files.
    names = sorted(
        p.name.removeprefix("symbol=")
        for p in store.ohlcv_base_path().glob("symbol=*")
        if p.is_dir()
    )
    return {"ok": True, "source": "datalake", "symbols": names, "count": len(names)}


def run_date_range(symbol: str) -> dict[str, Any]:
    missing = {
        "ok": False,
        "error": "no_matching_existing_symbols",
        "detail": f"the lake holds no bars for {symbol!r}",
    }
    try:
        cat, _svc = store.make_query_service(symbols=(symbol,))
    except (FileNotFoundError, ValueError):
        return missing
    try:
        found = cat.date_range(symbol)
    finally:
        cat.close()
    if found is None:
        return missing
    start, end = found
    return {
        "ok": True,
        "source": "datalake",
        "symbol": symbol,
        "start": store.json_safe(start),
        "end": store.json_safe(end),
    }


def run_bars(body: Any) -> dict[str, Any]:
    from duck_analytics.config import months_between
    from duck_analytics.resample import canonical_timestamp, resample_sql

    symbols = tuple(dict.fromkeys(s.strip().upper() for s in body.symbols if s.strip()))
    if not 1 <= len(symbols) <= 50:
        return {"ok": False, "error": "invalid_window", "detail": "name 1 to 50 symbols"}
    # A date-only end means the whole of that day, not its midnight.
    end_text = body.end if ":" in body.end else f"{body.end.strip()} 23:59:59"
    try:
        start = datetime.fromisoformat(canonical_timestamp(body.start))
        end = datetime.fromisoformat(canonical_timestamp(end_text))
        if end < start:
            raise ValueError("end is before start")
        sql = resample_sql(body.timeframe, body.start, end_text, list(symbols))
    except ValueError as exc:
        return {"ok": False, "error": "invalid_window", "detail": str(exc)}
    # Scoped to the named symbols and months: the unscoped views list the whole
    # lake before any filter can prune it.
    return run_query(
        sql,
        max(1, min(50_000, int(body.limit or 5000))),
        symbols=symbols,
        months=months_between(start.date(), end.date()),
    )
