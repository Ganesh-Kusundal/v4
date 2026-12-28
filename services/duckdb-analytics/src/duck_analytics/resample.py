"""Canonical OHLCV resampling SQL — the one blessed aggregation.

The datalake stores M1 bars. Every higher timeframe derives from them via
this template, using DuckDB ordered aggregates so open/close follow
timestamp order even when rows arrive unordered:

    first(open ORDER BY timestamp), last(close ORDER BY timestamp)

Bucket labels are the bucket START (``time_bucket`` semantics), matching how
pandas ``resample(...).agg(...)`` labels bins by default.

The intraday origin is the 09:15 IST session open, passed explicitly so
SQL buckets land on the domain grid (``tradex_domain.timeframe``): the
unanchored midnight origin put 09:20 in a 09:00 M30/H1 bucket while the
domain put it in 09:15 (Finding 10). Daily keeps the midnight origin
(session-stripped M1 in, so one bucket is still one trading day) and
weekly anchors to IST Monday 00:00, matching the domain weekly branch.
"""

from __future__ import annotations

from datetime import datetime


def canonical_timestamp(value: str, *, end_inclusive: bool = True) -> str:
    """Parse *value* as an ISO date/datetime; return canonical SQL-safe text.

    Only digits and ``-``, space, ``:``, ``.`` separators survive, so the
    result cannot break out of a ``TIMESTAMP '…'`` literal. Naive values
    only (the lake is IST-naive); date-only and minute-precision inputs
    keep their precision, leaving generated SQL unchanged for valid
    callers. Anything else raises ``ValueError``.

    A date-only value is an inclusive *end* — the whole day — so it
    canonicalizes to ``23:59:59``; midnight would exclude the end day's
    entire session (M6). Pass ``end_inclusive=False`` wherever the result
    is a *start* bound (or an as_of ceiling that must not swallow an extra
    day): those keep the bare date.
    """
    try:
        parsed = datetime.fromisoformat(value.strip())
    except (AttributeError, ValueError):
        raise ValueError(f"invalid timestamp {value!r}") from None
    if parsed.tzinfo is not None:
        raise ValueError(f"timestamp {value!r} must be timezone-naive")
    text = value.strip()
    if ":" not in text:
        if end_inclusive:
            # Date-only end means the whole day (docstring: inclusive).
            # Midnight would exclude the end day's entire session (M6).
            return f"{parsed.date().isoformat()} 23:59:59"
        return parsed.date().isoformat()
    if parsed.microsecond:
        return parsed.isoformat(sep=" ")
    if text.count(":") == 1:
        return parsed.strftime("%Y-%m-%d %H:%M")
    return parsed.strftime("%Y-%m-%d %H:%M:%S")


RESAMPLE_SQL = """
SELECT
    symbol,
    time_bucket(INTERVAL '{interval}', ts{origin_clause}) AS bucket,
    first(open  ORDER BY timestamp) AS open,
    max(high)                        AS high,
    min(low)                         AS low,
    last(close ORDER BY timestamp)   AS close,
    sum(volume)                      AS volume,
    count(*)                         AS n_bars
FROM ohlcv
WHERE timestamp >= TIMESTAMP '{start}'
  AND timestamp <= TIMESTAMP '{end}'
  {symbols_clause}
GROUP BY symbol, bucket
ORDER BY symbol, bucket
"""

TF_TO_INTERVAL: dict[str, str] = {
    "1m": "1 minute",
    "5m": "5 minutes",
    "15m": "15 minutes",
    "30m": "30 minutes",
    "1h": "1 hour",
    "1d": "1 day",
    "1w": "1 week",
}

#: Intraday ``time_bucket`` origin: the 09:15 IST session open (the domain
#: grid's anchor).  1970-01-01 09:15 is a whole number of days plus the
#: open offset, so every intraday width floors from the session open.
SESSION_OPEN_ORIGIN = "1970-01-01 09:15:00"
#: Weekly origin: Monday 1970-01-05 00:00 (the domain weekly branch floors
#: to IST Monday; the epoch itself was a Thursday).
WEEK_ORIGIN = "1970-01-05 00:00:00"


def bucket_origin(timeframe: str, interval: str) -> str | None:
    """``time_bucket`` origin clause for *timeframe*, or ``None`` (daily).

    Intraday widths anchor at the session open; weekly at IST Monday;
    daily stays unanchored (midnight), preserving the one-bucket-per-
    trading-day semantics on session-stripped M1 input.
    """
    if timeframe in ("1m", "5m", "15m", "30m", "1h"):
        return f", TIMESTAMP '{SESSION_OPEN_ORIGIN}'"
    if timeframe == "1w" or interval == "1 week":
        return f", TIMESTAMP '{WEEK_ORIGIN}'"
    return None


def resample_sql(
    timeframe: str,
    start: str,
    end: str,
    symbols: list[str] | None = None,
    *,
    end_inclusive: bool = True,
) -> str:
    """Render RESAMPLE_SQL for a timeframe over an inclusive window.

    *timeframe* must be a key of ``TF_TO_INTERVAL`` (session-stripped M1 in,
    so a '1d' bucket equals one NSE trading day). When *symbols* is given it
    is expanded into an IN-list of quoted literals — values come from our own
    symbol list / universe CSVs, never free user text. A date-only *end*
    covers the end day (M6); pass ``end_inclusive=False`` when the end is a
    point-in-time ceiling that must stay at midnight (breadth's ``as_of``).
    """
    interval = TF_TO_INTERVAL.get(timeframe)
    if interval is None:
        raise ValueError(f"unsupported timeframe {timeframe!r}; expected {sorted(TF_TO_INTERVAL)}")
    start = canonical_timestamp(start, end_inclusive=False)
    end = canonical_timestamp(end, end_inclusive=end_inclusive)
    symbols_clause = ""
    if symbols is not None:
        if not symbols:
            # Empty selection means no data, not everything.
            symbols_clause = "AND false"
        else:
            quoted = ", ".join("'" + s.replace("'", "''") + "'" for s in symbols)
            symbols_clause = f"AND symbol IN ({quoted})"
    return RESAMPLE_SQL.format(
        interval=interval,
        origin_clause=bucket_origin(timeframe, interval) or "",
        start=start,
        end=end,
        symbols_clause=symbols_clause,
    )


__all__ = [
    "RESAMPLE_SQL",
    "SESSION_OPEN_ORIGIN",
    "TF_TO_INTERVAL",
    "WEEK_ORIGIN",
    "bucket_origin",
    "canonical_timestamp",
    "resample_sql",
]
