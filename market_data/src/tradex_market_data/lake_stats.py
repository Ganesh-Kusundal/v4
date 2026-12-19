#!/usr/bin/env python3
"""Datalake coverage report — measure the lake, don't describe it from memory.

Ported from ``trading/scripts/datalake_stats.py`` (deleted, W1B T3) as the
read-only ``LakeWriter.stats`` op backing ``tradex lake stats``.


Why this exists: CLAUDE.md's "Datalake Facts" block carried hand-written
coverage numbers (``~261 MB``, ``~63+ trading days``) that had drifted to 745 MB
over 171 days with nothing failing anywhere. A number nobody can re-derive is a
number that is eventually wrong, so that block now points here instead of
asserting figures, and this script is the single source of truth for them.

Every figure below is computed from the parquet files on disk; nothing is
network-bound and nothing is written.

Three measurement choices, all about avoiding phantom gaps:

- **Density is judged within a day**, against that day's densest symbol, so the
  session length is derived from the data rather than assumed from a calendar.
- **Both session-edge stamps are counted apart from density.** The 09:15 open
  (Dhan's window is start-exclusive, so it is often absent) and the 15:30 close
  (neither broker's intraday series reaches it) are conventions, not data: if
  any symbol holds one, it becomes the day's "densest" and every other symbol is
  scored a bar short — ~500 phantom bars a day. Density is therefore measured
  over 09:16–15:14, with the two edges reported as their own counts. Skipping
  this is how a headline "11,555 bars missing" turned out to be mostly one
  convention stamp per symbol-day.
- **The 15:15–15:29 tail is a venue ceiling, not a hole.** Dhan's NSE 1m series
  stops at 15:14 however the window is asked for, while Upstox and live polling
  serve to 15:29 — so a Dhan-sourced symbol is always 15 bars "short" of a
  tail-serving one on the same day. That is unfetchable, not missing, and
  counting it as density shortfall is what made 2026-01-01 read as the lake's
  worst day at 5,385 bars no backfill can reach.

Usage::

    python trading/scripts/datalake_stats.py
    python trading/scripts/datalake_stats.py --json          # machine-readable
    python trading/scripts/datalake_stats.py --root /mnt/lake --top 10

``--root`` defaults to the repo-anchored root from ``datalake/paths.py``
(``$TRADEX_DATALAKE_ROOT`` when set), i.e. the same lake ``serve`` reads.

Exit codes: 0 for a report — an empty lake is a finding, not an error — and 2
when the lake was caught mid-write (a concurrent ``ParquetStorage.upsert``
rewrites its partitions in place), in which case re-run.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from tradex_config.broker_limits import DHAN_LIMITS
from tradex_domain.market_calendar import (
    MARKET_CLOSE,
    MARKET_CLOSE_STR,
    MARKET_OPEN,
    MARKET_OPEN_STR,
)

from tradex_market_data.paths import datalake_root


def _shifted_str(base: time, minutes: int) -> str:
    """``base`` wall time shifted by *minutes*, as ``HH:MM:SS``."""
    return (
        datetime.combine(date(2026, 1, 1), base) + timedelta(minutes=minutes)
    ).time().isoformat()


#: Session-edge stamps, straight from the canonical calendar.
OPEN_STR: str = MARKET_OPEN_STR
CLOSE_STR: str = MARKET_CLOSE_STR
#: The *interior* density band: deliberately one minute inside each session
#: edge, because 09:15 (Dhan's window is start-exclusive) and 15:30 (neither
#: broker's intraday series reaches it) are conventions rather than data. They
#: are counted apart, never as interior density.
INTERIOR_OPEN_STR: str = _shifted_str(MARKET_OPEN, 1)
INTERIOR_CLOSE_STR: str = _shifted_str(MARKET_CLOSE, -1)
#: The venue ceiling: Dhan's NSE 1m series stops here whatever window is asked
#: for (measured; the same window the audit measures at ``cli_lake.py:185``).
#: Stamps past it are a ceiling no backfill reaches, not missing data, so they
#: get their own count and never enter interior density. ``None`` would mean the
#: ceiling was lifted, in which case the interior band simply runs to the close.
CEILING: time = DHAN_LIMITS.last_1m or MARKET_CLOSE
CEILING_STR: str = CEILING.strftime("%H:%M:%S")
#: Human-facing ``HH:MM`` labels for the same stamps.
OPEN_LABEL: str = MARKET_OPEN.strftime("%H:%M")
CLOSE_LABEL: str = MARKET_CLOSE.strftime("%H:%M")
INTERIOR_OPEN_LABEL: str = datetime.strptime(INTERIOR_OPEN_STR, "%H:%M:%S").strftime("%H:%M")
INTERIOR_CLOSE_LABEL: str = datetime.strptime(INTERIOR_CLOSE_STR, "%H:%M:%S").strftime("%H:%M")
CEILING_LABEL: str = CEILING.strftime("%H:%M")

_PARQUET = "read_parquet(?, hive_partitioning=true)"

_SUMMARY_SQL = f"""
SELECT count(*) AS n_rows, count(DISTINCT symbol) AS symbols,
       min(timestamp) AS first_ts, max(timestamp) AS last_ts,
       count(DISTINCT CAST(timestamp AS DATE)) AS trading_days
FROM {_PARQUET}
"""

_BREAKDOWN_SQL = f"""
SELECT timeframe, kind, exchange, count(*) AS n
FROM {_PARQUET}
GROUP BY ALL
ORDER BY n DESC
"""

_PER_SYMBOL_SQL = f"""
WITH per_symbol AS (
    SELECT symbol,
           count(*) AS bars,
           count(DISTINCT CAST(timestamp AS DATE)) AS days,
           min(CAST(timestamp AS DATE)) AS first_day,
           max(CAST(timestamp AS DATE)) AS last_day
    FROM {_PARQUET}
    GROUP BY symbol
)
SELECT count(*) AS symbols,
       min(days) AS min_days,
       max(days) AS max_days,
       count(*) FILTER (WHERE days < (SELECT max(days) FROM per_symbol))
           AS symbols_below_max_days,
       -- Span is judged on *sessions*, not stamps: one symbol-day holding the
       -- intermittent 09:15 open would otherwise define the lake's first
       -- timestamp and make every other symbol look narrower than the lake.
       count(*) FILTER (
           WHERE first_day > (SELECT min(first_day) FROM per_symbol)
              OR last_day < (SELECT max(last_day) FROM per_symbol)
       ) AS symbols_narrower_span
FROM per_symbol
"""

# Session length per day = the interior bar count of that day's densest symbol.
# Anything smaller is a measured shortfall, never a calendar assumption. Both
# SESSION-EDGE stamps are excluded and counted on their own lines: the 09:15
# open (Dhan's window is start-exclusive, so it is often absent) and the 15:30
# close (neither broker's intraday series reaches it). Counting them as
# interior density is how "11,555 bars missing" mostly turned out to be one
# convention stamp per symbol-day.
_PER_DAY_SQL = f"""
WITH per_symbol AS (
    SELECT CAST(timestamp AS DATE) AS d,
           symbol,
           count(*) FILTER (
               WHERE CAST(timestamp AS TIME)
                     BETWEEN TIME '{INTERIOR_OPEN_STR}' AND TIME '{CEILING_STR}'
           ) AS interior_bars,
           count(*) FILTER (
               WHERE CAST(timestamp AS TIME) > TIME '{CEILING_STR}'
                     AND CAST(timestamp AS TIME) <= TIME '{INTERIOR_CLOSE_STR}'
           ) AS tail_bars,
           count(*) FILTER (WHERE CAST(timestamp AS TIME) = TIME '{OPEN_STR}')
               AS open_bars,
           count(*) FILTER (WHERE CAST(timestamp AS TIME) > TIME '{INTERIOR_CLOSE_STR}')
               AS close_bars
    FROM {_PARQUET}
    GROUP BY d, symbol
),
per_day AS (
    SELECT d,
           max(interior_bars) AS interior_len,
           count(*) AS syms,
           sum(interior_bars) AS interior_bars,
           count(*) FILTER (WHERE open_bars = 0) AS open_missing,
           count(*) FILTER (WHERE close_bars = 0) AS close_missing,
           max(interior_bars) * count(*) - sum(interior_bars) AS short_bars,
           max(tail_bars) * count(*) - sum(tail_bars) AS tail_short_bars
    FROM per_symbol
    GROUP BY d
)
SELECT d, interior_len, syms, interior_bars, open_missing, close_missing, short_bars,
       tail_short_bars
FROM per_day
ORDER BY short_bars DESC, d
"""


def _human_bytes(n: int) -> str:
    """Format a byte count the way a human reads a lake's size on disk."""
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{int(size)} B" if unit == "B" else f"{size:,.1f} {unit}"
        size /= 1024
    return f"{size:,.1f} TB"  # unreachable; keeps the type checker honest


def _fmt(ts: object) -> str | None:
    """Render a DuckDB timestamp as a stable, tz-naive IST wall-clock string."""
    return None if ts is None else str(ts)


def resolve_root(arg: str | None = None) -> Path:
    """Root to report on: ``--root``, else the lake ``serve`` itself reads.

    The default deliberately goes through ``paths.datalake_root()`` rather than
    a literal, so this reports on the repo-anchored lake whatever the cwd is —
    the same cwd-independence contract ``interface/routes`` is held to.
    """
    return Path(arg) if arg else Path(datalake_root())


def measure(root: Path) -> dict[str, Any]:
    """Build the coverage report for the lake at ``root`` (read-only).

    Returns a plain dict so ``--json`` and the text renderer share one shape.
    ``root`` is the store root in the ``ParquetStorage`` sense — the script
    nests ``ohlcv/`` under it, exactly like the store does.
    """
    import duckdb

    # Mirrors ParquetStorage.__init__: a root that already names the store is
    # used as-is, so ``--root data/ohlcv`` and ``--root data`` agree.
    ohlcv = root if root.name == "ohlcv" else root / "ohlcv"
    files = sorted(ohlcv.rglob("*.parquet"))
    report: dict[str, Any] = {
        "root": str(root),
        "ohlcv_root": str(ohlcv),
        "parquet_files": len(files),
        "bytes": sum(p.stat().st_size for p in files),
        "empty": not files,
    }
    if not files:
        return report

    glob = str(ohlcv / "**" / "*.parquet")
    con = duckdb.connect()
    try:
        rows, symbols, first_ts, last_ts, trading_days = con.execute(
            _SUMMARY_SQL, [glob]
        ).fetchone()
        report |= {
            "rows": int(rows),
            "symbols": int(symbols),
            "first_ts": _fmt(first_ts),
            "last_ts": _fmt(last_ts),
            "trading_days": int(trading_days),
        }

        report["breakdown"] = [
            {"timeframe": tf, "kind": kind, "exchange": ex, "rows": int(n)}
            for tf, kind, ex, n in con.execute(_BREAKDOWN_SQL, [glob]).fetchall()
        ]

        syms, min_days, max_days, below, narrower = con.execute(
            _PER_SYMBOL_SQL, [glob]
        ).fetchone()
        report |= {
            "min_days_per_symbol": int(min_days),
            "max_days_per_symbol": int(max_days),
            "symbols_below_max_days": int(below),
            "symbols_narrower_span": int(narrower),
        }

        days: list[dict[str, Any]] = [
            {
                "date": str(d),
                "interior_session_len": int(sl),
                "symbols": int(sy),
                "interior_bars": int(b),
                "open_bar_absent_symbol_days": int(om),
                "close_bar_absent_symbol_days": int(cm),
                "short_bars": int(sb),
                "tail_short_bars": int(tsb),
            }
            for d, sl, sy, b, om, cm, sb, tsb in con.execute(
                _PER_DAY_SQL, [glob]
            ).fetchall()
        ]
        short = [d for d in days if d["short_bars"] > 0]
        report |= {
            "days": len(days),
            "days_with_interior_shortfall": len(short),
            "interior_short_bars_total": sum(d["short_bars"] for d in short),
            "days_with_tail_shortfall": sum(1 for d in days if d["tail_short_bars"] > 0),
            "tail_short_bars_total": sum(d["tail_short_bars"] for d in days),
            "open_bar_absent_symbol_days": sum(
                d["open_bar_absent_symbol_days"] for d in days
            ),
            "close_bar_absent_symbol_days": sum(
                d["close_bar_absent_symbol_days"] for d in days
            ),
            "worst_days": short[:10],
            "interior_session_lengths": sorted(
                {d["interior_session_len"] for d in days}
            ),
        }
    finally:
        con.close()
    return report


def render(report: dict[str, Any], *, top: int = 5) -> str:
    """Render the report as an aligned, greppable text block."""
    out = [f"Datalake: {report['ohlcv_root']}"]
    if report["empty"]:
        out.append("  empty        no parquet files — run backfill_parquet.py "
                   "(or point --root/TRADEX_DATALAKE_ROOT at a populated lake)")
        return "\n".join(out)

    shape = ", ".join(
        f"{b['timeframe']} {b['kind']} {b['exchange']}"
        for b in report["breakdown"]
    )
    out.append(f"  files        {report['parquet_files']:,} parquet files, "
               f"{_human_bytes(report['bytes'])}")
    out.append(f"  shape        {report['rows']:,} rows · {report['symbols']} symbols "
               f"· {shape}")
    out.append(f"  range        {report['first_ts']} → {report['last_ts']}  "
               f"({report['trading_days']} trading days)")

    below = report["symbols_below_max_days"]
    span = report["symbols_narrower_span"]
    if below or span:
        out.append(f"  symbols      {below} below the {report['max_days_per_symbol']}-day "
                   f"max; {span} with a narrower span than the lake")
    else:
        out.append(f"  symbols      all {report['symbols']} cover all "
                   f"{report['max_days_per_symbol']} days")

    lens = report["interior_session_lengths"]
    sessions = f"{lens[0]}–{lens[-1]}" if len(lens) > 1 else str(lens[0])
    if report["days_with_interior_shortfall"]:
        out.append(f"  density      {report['interior_short_bars_total']:,} bars missing "
                   f"inside {INTERIOR_OPEN_LABEL}–{CEILING_LABEL} "
                   f"(vs each day's densest symbol, "
                   f"{sessions} bars when complete), on "
                   f"{report['days_with_interior_shortfall']} of {report['days']} days")
        for d in report["worst_days"][:top]:
            out.append(f"               {d['date']}  -{d['short_bars']:,}")
    else:
        out.append(f"  density      no interior shortfall inside "
                   f"{INTERIOR_OPEN_LABEL}–{CEILING_LABEL} — every symbol-day holds "
                   f"that band ({sessions} bars after the open)")
    for label, count_key, stamp, why in (
        ("open bar ", "open_bar_absent_symbol_days", OPEN_LABEL,
         "Dhan's intraday window is start-exclusive"),
        ("close bar", "close_bar_absent_symbol_days", CLOSE_LABEL,
         "neither broker's intraday series reaches it"),
    ):
        absent = report[count_key]
        if not absent:
            continue
        noun = "symbol-day" if absent == 1 else "symbol-days"
        out.append(f"  {label}   {absent:,} {noun} missing the {stamp} bar "
                   f"({why}) — a session-edge stamp, counted here and not in "
                   "density")
    tail = report["tail_short_bars_total"]
    if tail:
        noun = "symbol-day" if tail == 1 else "symbol-days"
        out.append(f"  tail bar   {tail:,} {noun} short after {CEILING_LABEL} "
                   f"(Dhan's NSE 1m series stops at {CEILING_LABEL}, Upstox serves "
                   "to the close) — a venue ceiling no backfill reaches, counted "
                   "here and not in density")
    return "\n".join(out)



__all__ = ["measure", "render", "resolve_root"]
