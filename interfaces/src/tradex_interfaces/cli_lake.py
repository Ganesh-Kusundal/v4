"""Lake CLI ops (W1B T3) — the ``tradex lake`` surface, registered by INT.

Audit that every lake symbol is the security the universe says it is.

Two questions, because they fail in different places:

1. **Resolution** — does ``NSE:<symbol>`` resolve to the security the universe
   CSV names? Checked against whatever *identity* the master actually carries:
   Upstox publishes an ISIN per row, so the check is exact; Dhan's master has
   no ISIN, so the check is that the winning row is a cash-equity series
   (``EQ``/``BE``). A symbol resolving to another security is the CHOLAFIN bug —
   an equity request served by a debenture that never trades, which reads
   downstream as "this broker has no history for the symbol".

2. **Plausibility** — does the lake's *stored* history look like that security?
   Resolution can be correct today while the bars are wrong anyway: a vendor
   re-bases its history when a security splits, or a broker prints garbage for
   one day, and neither is visible to a gap detector (the bars exist, they are
   just the wrong bars). Judged on turnover, no-trade minutes and single-day
   jumps — none of which a debenture, warrant or bond produces in equity size.

The resolution half is offline: it reads the dated master cache the trading
layer already keeps in ``runtime/`` and runs the *production* loader against it
(``load_instruments``), so what is audited is the resolution the live system
actually performs, not a re-implementation of it. ``--verify-source N`` adds a
network step for the N worst single-day jumps: fetch those days from every
broker and compare against the lake, which is what separates "a real move" from
"a bad print" from "the stored series is at a different level".

Usage::

    tradex lake audit
    tradex lake audit --verify-source 5 --json
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import logging
import sys
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from tradex_brokers.common.instruments import build_instrument_from_row
from tradex_brokers.dhan.adapter import DhanBroker
from tradex_brokers.dhan.master import parse_dhan_master
from tradex_brokers.upstox.adapter import UpstoxBroker
from tradex_brokers.upstox.master import parse_upstox_master
from tradex_domain.enums import BrokerId
from tradex_domain.instruments import Equity
from tradex_domain.market_calendar import MARKET_CLOSE, MARKET_OPEN
from tradex_market_data.lake_writer import LakeWriter
from tradex_market_data.paths import datalake_root

#: Repo root, derived from this file (interfaces/src/tradex_interfaces/).
ROOT = Path(__file__).resolve().parents[3]

#: Series codes that mean "the exchange's equity series" in a cash segment.
_CASH_EQUITY_SERIES = frozenset({"EQ", "BE"})

#: A Nifty-500 equity clears far more than this per day; a debenture clears
#: almost nothing. Deliberately loose — this is a debt detector, not a
#: liquidity screen (the lake's thinnest name still turns over ~Rs 4 crore).
_DEFAULT_MIN_TURNOVER = 1e7

#: Single-day close-to-close moves beyond this are past NSE's widest circuit
#: band, so they are a corporate action or a bad print rather than a price move.
_DEFAULT_JUMP = 0.25


def _latest_master(masters_dir: Path, prefix: str) -> Path | None:
    """Newest dated master cache file for *prefix*, or None."""
    found = sorted(masters_dir.glob(f"{prefix}-instruments-*.json"))
    return found[-1] if found else None


def _read_master(path: Path) -> bytes:
    """Raw master bytes (the cache stores the download verbatim, maybe gzipped)."""
    raw = path.read_bytes()
    if raw[:2] == b"\x1f\x8b":
        return gzip.decompress(raw)
    return raw


def _contested(rows: list[dict[str, Any]], key_name: str) -> dict[str, list[str]]:
    """Symbols a single master lists under more than one provider key.

    The domain keys cash equities by *trading symbol*, so two rows for one
    symbol collapse onto one instrument and the loader's claim priority decides
    which key owns it. Anything listed here is worth a look: it is the shape the
    CHOLAFIN bug had.
    """
    claims: dict[str, list[str]] = {}
    for row in rows:
        iid = build_instrument_from_row(row).instrument_id
        claims.setdefault(str(iid), []).append(str(row.get(key_name, "")))
    return {iid: keys for iid, keys in claims.items() if len(set(keys)) > 1}


def _upstox_resolution(raw: bytes, symbols: dict[str, str]) -> dict[str, Any]:
    """Resolve every universe symbol through the Upstox master; check the ISIN."""
    isin_by_key = {
        str(row.get("instrument_key")): str(row.get("isin") or "").upper()
        for row in json.loads(raw.decode("utf-8"))
    }
    rows = parse_upstox_master(raw, strict=False)
    broker = UpstoxBroker(transport=None)
    broker.load_instruments(rows)
    wrong, unresolved = [], []
    for symbol, isin in sorted(symbols.items()):
        key = broker.registry.provider_key(Equity.of("NSE", symbol).instrument_id)
        if key is None:
            unresolved.append(symbol)
        elif isin_by_key.get(key, "") != isin:
            wrong.append({"symbol": symbol, "expected_isin": isin, "key": key,
                          "key_isin": isin_by_key.get(key, "")})
    return {
        "rows": len(rows),
        "unresolved": unresolved,
        "wrong_isin": wrong,
        "contested": _contested(rows, "key"),
    }


def _dhan_resolution(raw: bytes, symbols: dict[str, str]) -> dict[str, Any]:
    """Resolve every universe symbol through the Dhan master; check the series.

    Dhan's master carries no ISIN, so the strictest available identity check is
    that the winning row is a cash-equity series.
    """
    series_by_id: dict[str, str] = {}
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8", "replace"))):
        if row.get("SEM_EXM_EXCH_ID") == "NSE" and row.get("SEM_SEGMENT") == "E":
            series_by_id[str(row.get("SEM_SMST_SECURITY_ID"))] = str(
                row.get("SEM_SERIES") or ""
            ).upper()
    rows = parse_dhan_master(raw, strict=False)
    broker = DhanBroker(transport=None)
    broker.load_instruments(rows)
    wrong, unresolved = [], []
    for symbol in sorted(symbols):
        key = broker.registry.provider_key(Equity.of("NSE", symbol).instrument_id)
        if key is None:
            unresolved.append(symbol)
            continue
        series = series_by_id.get(str(key).split(":", 1)[-1], "")
        if series not in _CASH_EQUITY_SERIES:
            wrong.append({"symbol": symbol, "key": key, "series": series or "?"})
    return {
        "rows": len(rows),
        "unresolved": unresolved,
        "wrong_series": wrong,
        "contested": _contested(rows, "key"),
    }


def _lake_rows(store: Path, sql: str, params: list[Any] | None = None, *,
               symbols: tuple[str, ...] = ()) -> Any:
    """Run read-only *sql* over the lake at *store* through the query service.

    The service brings the read-only check, the row cap and the retry on a
    partition caught mid-rewrite by a running ``tradex sync``. The audit is an
    offline batch over the whole lake, so it gets a long statement timeout and
    must come back complete: a truncated answer would hide symbols.
    """
    from duck_analytics import AnalyticsConfig, DuckDBCatalog
    from duck_analytics.query import QueryService

    cfg = AnalyticsConfig(
        base_path=store / "ohlcv", symbols=symbols, statement_timeout_s=600.0,
    )
    with DuckDBCatalog(cfg) as cat:
        return QueryService(cat, cfg).execute(
            sql, params, limit=cfg.max_row_limit, require_complete=True,
        )


def _lake_plausibility(store: Path, universe: str, *, min_turnover: float,
                       jump: float, holidays: frozenset | set,
                       ) -> dict[str, Any]:
    """Per-symbol liquidity and jump metrics over the stored lake.

    Measured on 09:16-15:14, the window both brokers can serve: outside it the
    session edges are an intermittent stamp (09:15) and a carry-forward
    convention (15:15-15:28), and counting those would measure the convention
    rather than the symbol.
    """
    import pandas as pd

    result = _lake_rows(
        store,
        """
        WITH d AS (
          SELECT symbol, CAST(date_trunc('day', timestamp) AS DATE) AS day,
                 max(close) AS dc, sum(volume) AS vol, count(*) AS bars,
                 sum(CASE WHEN volume = 0 THEN 1 ELSE 0 END) AS zerovol
          FROM ohlcv_raw
          WHERE CAST(timestamp AS TIME) BETWEEN TIME '09:16' AND TIME '15:14'
            AND CAST(timestamp AS DATE) NOT IN (SELECT unnest(?))
          GROUP BY 1, 2
        ),
        lagged AS (
          SELECT symbol, day, dc, vol, bars, zerovol,
                 lag(dc) OVER (PARTITION BY symbol ORDER BY day) AS prev,
                 lag(day) OVER (PARTITION BY symbol ORDER BY day) AS prev_day
          FROM d
        )
        SELECT symbol,
               count(*) AS days,
               median(dc * vol) AS med_turnover,
               median(dc) AS med_close,
               sum(zerovol) * 1.0 / nullif(sum(bars), 0) AS zerovol_share,
               max(abs(ln(dc / prev))) AS max_jump,
               arg_max(day, abs(ln(dc / prev))) AS jump_day,
               arg_max(prev_day, abs(ln(dc / prev))) AS jump_prev_day
        FROM lagged WHERE prev IS NOT NULL GROUP BY symbol
        """,
        [sorted(holidays)],
    )
    df = pd.DataFrame(result.rows, columns=result.columns)
    # Timestamps, as DuckDB's own frame gave them, so dates print as before.
    for col in ("jump_day", "jump_prev_day"):
        df[col] = pd.to_datetime(df[col])
    thin = df[df.med_turnover < min_turnover]
    jumpy = df[df.max_jump > jump].sort_values("max_jump", ascending=False)
    return {
        "symbols": int(len(df)),
        "min_turnover": float(df.med_turnover.min()),
        "median_turnover": float(df.med_turnover.median()),
        "thin": thin[["symbol", "med_close", "med_turnover", "zerovol_share"]]
        .round(4).to_dict("records"),
        "jumps": jumpy[["symbol", "jump_day", "jump_prev_day", "max_jump",
                        "med_close", "med_turnover", "zerovol_share"]]
        .round(4).to_dict("records"),
        "thin_turnover_floor": min_turnover,
        "jump_threshold": jump,
    }


def _load_universe(path: Path) -> dict[str, str]:
    """Universe CSV -> ``{symbol: ISIN}``."""
    with open(path, newline="", encoding="utf-8") as fh:
        return {
            row["Symbol"].strip().upper(): row["ISIN Code"].strip().upper()
            for row in csv.DictReader(fh)
        }


def leaf(value: float | None) -> str:
    """Format a possibly-absent lake close for the cross-check table."""
    return f"{value:.2f}" if value is not None else "-"


def _agrees(a: float, b: float) -> bool:
    """Same instrument, one close: allow a tick of slack, not half a price."""
    return abs(a - b) <= max(0.01, 0.005 * max(abs(a), abs(b)))


def _verdict(lake: float | None, per_broker: list[tuple[str, float | None]]) -> str:
    """Classify one day: is the lake's bar the security's, and whose is it?

    Three outcomes matter. Brokers agreeing *and* the lake agreeing is a plain
    move. Brokers agreeing against the lake means the stored series is at a
    different level — a re-based or unadjusted history. Brokers disagreeing
    means a bad print exists somewhere, and naming which value the lake took
    says whether the lake inherited it.
    """
    quoted = [(name, high) for name, high in per_broker if high is not None]
    if lake is None or not quoted:
        return ""
    reference = quoted[0][1]
    split = [name for name, high in quoted[1:] if not _agrees(high, reference)]
    if split:
        matches = [name for name, high in quoted if _agrees(high, lake)]
        return f"lake == {matches[0]}" if matches else "LAKE MATCHES NEITHER"
    if _agrees(lake, reference):
        return ""
    return f"LAKE != BOTH ({lake / reference:.2f}x)"


def _lake_day_high(store: Path, symbol: str, day: Any) -> float | None:
    """The highest close the lake holds for *symbol* on *day*, or ``None``."""
    try:
        result = _lake_rows(
            store,
            "SELECT round(max(close), 2) FROM ohlcv_raw WHERE CAST(timestamp AS DATE) = ?",
            [day], symbols=(symbol,),
        )
    except FileNotFoundError:  # the lake holds no partition for this symbol
        return None
    value = result.rows[0][0] if result.rows else None
    return float(value) if value is not None else None


def _verify_against_source(cases: list[dict[str, Any]], store: Path, limit: int) -> None:
    """Fetch the worst jump days from every broker and compare with the lake.

    This is what separates the three explanations a jump can have: a real move
    (broker and lake agree, neighbours agree), a bad print (one broker disagrees
    and the neighbours disagree with the lake), or a re-based series (the whole
    stored history sits at a different level than any broker now reports).
    """
    from datetime import date, datetime

    from tradex_config.env import load_env_file
    from tradex_runtime.live import build_broker_from_env

    load_env_file(str(ROOT / ".env.local"))
    brokers: dict[str, Any] = {}
    for name in ("upstox", "dhan"):
        try:
            broker = build_broker_from_env(name)
            broker.connect()
            brokers[name] = broker
        except Exception as exc:  # noqa: BLE001 — audit reports, never raises
            print(f"  [{name} unavailable: {exc}]", flush=True)

    print("\nsource cross-check (lake vs each broker, both sides of the jump)")
    print(f"  {'symbol':11s} {'day':11s} {'lake':>10s} " +
          " ".join(f"{n:>10s}" for n in brokers) + "   verdict")
    for case in cases[:limit]:
        symbol = str(case["symbol"])
        for day, tag in ((case["jump_prev_day"], "pre "), (case["jump_day"], "jump")):
            day = day.date() if isinstance(day, datetime) else date.fromisoformat(str(day))
            lake = _lake_day_high(store, symbol, day)
            cells, per_broker = [], []
            for name, broker in brokers.items():
                start = datetime.combine(day, datetime.min.time()).replace(hour=9, minute=15)
                end = start.replace(hour=15, minute=35)
                series = broker.history(Equity.of("NSE", symbol), "1m", start, end)
                closes = [c.ohlc.close.value for c in series.candles]
                high = float(max(closes)) if closes else None
                per_broker.append((name, high))
                cells.append(f"{high:>10.2f}" if high is not None else f"{'-':>10s}")
            lake_close = float(lake) if lake is not None else None
            print(f"  {symbol:11s} {day!s:11s} {leaf(lake_close):>10s} "
                  + " ".join(cells) + f"   {tag} "
                  + _verdict(lake_close, per_broker))



def build_audit_report(*, universe: str = "nifty500", root: Path | None = None,
                       masters_dir: Path | None = None,
                       min_turnover: float = _DEFAULT_MIN_TURNOVER,
                       jump: float = _DEFAULT_JUMP) -> dict[str, Any]:
    """Offline resolution + plausibility audit as data (no network, no writes)."""
    logging.disable(logging.WARNING)  # contested warning reported structurally
    from tradex_domain.market_calendar import NSE_HOLIDAYS

    store = Path(root) if root else Path(datalake_root())
    masters = Path(masters_dir) if masters_dir else ROOT / "runtime"
    symbols = _load_universe(ROOT / "Dependencies" / f"{universe}_list.csv")
    report: dict[str, Any] = {"universe": universe, "symbols": len(symbols)}
    for name, prefix, check in (
        ("upstox", "upstox", _upstox_resolution),
        ("dhan", "dhan", _dhan_resolution),
    ):
        path = _latest_master(masters, prefix)
        if path is None:
            report[name] = {"master": None}
            continue
        raw = _read_master(path)
        entry = check(raw, symbols)
        entry["master"] = path.name
        report[name] = entry
    report["lake"] = _lake_plausibility(
        store, universe, min_turnover=min_turnover, jump=jump,
        holidays=NSE_HOLIDAYS,
    )
    report["_masters_dir"] = str(masters)
    return report


def render_audit(report: dict[str, Any]) -> str:
    """Human-readable audit report (text form of the old script output)."""
    masters = report.get("_masters_dir", "")
    lines = [f"resolution audit — {report['universe']} ({report['symbols']} symbols)"]
    for name in ("upstox", "dhan"):
        entry = report[name]
        if entry.get("master") is None:
            lines.append(f"  {name:7s}: no cached master under {masters}")
            continue
        wrong = entry.get("wrong_isin") or entry.get("wrong_series") or []
        ident = "ISIN" if BrokerId(name.upper()) is BrokerId.UPSTOX else "series"
        lines.append(f"  {name:7s}: {entry['rows']:,} rows | {len(entry['unresolved'])} "
                     f"unresolved | {len(wrong)} resolving to the wrong {ident} | "
                     f"{len(entry['contested'])} contested symbol(s)")
        for item in wrong[:10]:
            lines.append(f"           MISMATCH {item}")
    lake = report["lake"]
    lines.append(f"\nlake plausibility — {lake['symbols']} symbols")
    lines.append(f"  median daily turnover {lake['median_turnover'] / 1e7:,.1f} crore, "
                 f"lowest {lake['min_turnover'] / 1e7:,.1f} crore")
    lines.append(f"  debt-like (below {lake['thin_turnover_floor'] / 1e7:,.1f} crore): "
                 f"{len(lake['thin'])}")
    for item in lake["thin"][:10]:
        lines.append(f"           {item}")
    lines.append(f"  single-day jumps beyond {lake['jump_threshold']:.0%}: "
                 f"{len(lake['jumps'])}")
    for item in lake["jumps"][:10]:
        lines.append(f"           {item['symbol']:11s} {str(item['jump_day'])[:10]} "
                     f"{item['max_jump']:.3f} close {item['med_close']:.0f}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI dispatch (`tradex lake <op> ...`). INT registers this module with the
# top-level CLI at merge; nothing here is wired into cli.py/fastapi_app yet.
# ---------------------------------------------------------------------------

import argparse  # noqa: E402


def _build_broker(name: str):
    """Live broker via the standard env-auth path (runtime composition root)."""
    from tradex_config.env import load_env_file
    from tradex_runtime.live import build_broker_from_env

    load_env_file(str(ROOT / ".env.local"))
    broker = build_broker_from_env(name)
    broker.connect()
    return broker


def _writer(args: argparse.Namespace) -> LakeWriter:
    return LakeWriter(root=getattr(args, "data_root", None) or None)


def _cmd_stats(args: argparse.Namespace) -> int:
    from tradex_market_data import lake_stats

    try:
        report = lake_stats.measure(lake_stats.resolve_root(args.root))
    except Exception as exc:  # noqa: BLE001 — mid-write case exits 2, else raise
        import duckdb

        if isinstance(exc, duckdb.IOException):
            print(f"[lake stats] lake is being written ({exc}); re-run")
            return 2
        raise
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(lake_stats.render(report, top=args.top))
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    report = build_audit_report(
        universe=args.universe,
        root=Path(args.root) if args.root else None,
        masters_dir=Path(args.masters_dir) if args.masters_dir else None,
        min_turnover=args.min_turnover, jump=args.jump,
    )
    if args.json:
        print(json.dumps(
            {k: v for k, v in report.items() if not k.startswith("_")},
            indent=2, default=str,
        ))
        return 0
    print(render_audit(report))
    if args.verify_source:
        store = Path(args.root) if args.root else Path(datalake_root())
        _verify_against_source(report["lake"]["jumps"], store, args.verify_source)
    return 0


def _cmd_clean(args: argparse.Namespace) -> int:
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()] or None
    report = _writer(args).clean_phantom(symbols, dry_run=args.dry_run)
    label = "DRY RUN" if args.dry_run else "COMPLETE"
    print(f"clean_phantom ({label}): files={report.files} "
          f"bars_before={report.bars_before:,} bars_after={report.bars_after:,} "
          f"removed={report.removed:,}")
    return 0


def _cmd_rename(args: argparse.Namespace) -> int:
    try:
        report = _writer(args).rename_symbol(args.frm, args.to, dry_run=args.dry_run)
    except (ValueError, FileExistsError, FileNotFoundError) as exc:
        print(f"rename_symbol: {exc}")
        return 1
    print(f"rename_symbol: {report.old} -> {report.new}: "
          f"{report.files_moved} file(s), {report.rows_moved:,} row(s)"
          f"{' (dry run)' if report.dry_run else ''}")
    return 0


def _cmd_rescale(args: argparse.Namespace) -> int:
    try:
        report = _writer(args).rescale(
            args.symbol, before=args.before, ratio=args.ratio, apply=args.apply)
    except (ValueError, FileExistsError, FileNotFoundError) as exc:
        print(f"rescale: {exc}")
        return 1
    print(f"rescale: {report.symbol}: {report.rows:,} row(s) on {report.days:,} day(s) "
          f"in {report.files} file(s) before {args.before}: "
          f"price / {args.ratio:g}, volume x {args.ratio:g}")
    print(f"  last close before: {report.close_before:,.2f} -> "
          f"{report.close_before / args.ratio:,.2f}; "
          f"first open after: {report.open_after:,.2f}")
    print(f"applied; original kept at {report.backup}" if report.backup
          else "dry run: nothing written, pass --apply")
    return 0


def _reconcile_bound(value: str | None, edge: time) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.combine(date.fromisoformat(value), edge)
    except ValueError:
        return datetime.fromisoformat(value)


def _cmd_reconcile(args: argparse.Namespace) -> int:
    from tradex_market_data import reconcile as reconcile_mod

    writer = _writer(args)
    broker = _build_broker(args.broker)
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    start = _reconcile_bound(args.start, MARKET_OPEN)
    end = _reconcile_bound(args.end, MARKET_CLOSE)
    report = writer.reconcile(
        symbols, broker=broker, start=start, end=end,
        tol=args.tol, min_coverage=args.min_coverage,
        min_bars=args.min_bars, window_days=args.window_days,
        apply=args.apply, repair_authority=args.apply,
    )
    if args.json:
        print(json.dumps(report.as_dict(), indent=2, default=str))
    else:
        for rep in report.reports:
            print(reconcile_mod.render_reconcile_report(rep))
        if args.apply:
            unfixed = (report.residual
                       + sum(len(r.skipped) for r in report.reports)
                       + sum(len(r.partial) for r in report.reports))
            print(f"\n{'CONFIRMED' if not unfixed else 'INCOMPLETE'}: "
                  f"{report.rows_written} rows written, "
                  f"{report.residual} residual disagreements, "
                  f"{sum(len(r.skipped) for r in report.reports)} days not rewritten, "
                  f"{sum(len(r.partial) for r in report.reports)} days partial")
        else:
            pending = sum(
                len([d for d in r.days if d.rewrite]) for r in report.reports
            )
            print(f"\ndry run: {pending} day(s) would be rewritten — pass --apply")
    return 0


def _backfill_indices(args: argparse.Namespace, start: Any, end: Any) -> int:
    """Index + ETF benchmarks from Dhan (the only broker with the ids mapped)."""
    import pandas as pd
    from tradex_domain import Equity, Timeframe
    from tradex_domain.market_calendar import IST
    from tradex_market_data.backfill import clip_to_closed
    from tradex_market_data.parallel_fetcher import ParallelHistoryFetcher
    from tradex_market_data.parquet_storage import CONFLICT_REPLACE
    from tradex_market_data.paths import BENCHMARK_SYMBOLS as _INDEX_UNIVERSE
    from tradex_market_data.sync_service import series_to_frame

    if args.dry_run:
        print(f"backfill (dry run): would backfill {len(_INDEX_UNIVERSE)} "
              f"benchmark(s) {start.date()}..{end.date()}")
        return 0
    broker = _build_broker("dhan")
    try:
        # Dhan's master types index rows as Equity on exchange IDX.
        by_id = {
            str(Equity.of(exch, name).instrument_id): (lake, exch, Equity.of(exch, name))
            for lake, (exch, name) in _INDEX_UNIVERSE.items()
        }
        results, _errors = ParallelHistoryFetcher({"dhan": broker}, max_workers=args.workers).fetch(
            [inst for _, _, inst in by_id.values()], Timeframe(args.timeframe), start, end
        )
    finally:
        broker.close()
    frames = []
    for inst_id, (lake, exch, _inst) in by_id.items():
        series = results.get(inst_id)
        frame = series_to_frame(series, lake) if series is not None else pd.DataFrame()
        if frame.empty:
            print(f"backfill: {lake}: no data")
            continue
        if exch == "IDX":
            # An index has no traded volume; 0 is the truth, not a missing value.
            frame["kind"], frame["volume"] = "index", frame["volume"].fillna(0.0)
        frames.append(frame)
    if not frames:
        return 1
    combined = clip_to_closed(pd.concat(frames, ignore_index=True), datetime.now(IST))
    written = _writer(args).store.upsert(combined, conflict=CONFLICT_REPLACE)
    print(f"backfill: {written} rows written for {len(frames)}/{len(by_id)} benchmark(s)")
    return 0 if len(frames) == len(by_id) else 1


def _cmd_backfill(args: argparse.Namespace) -> int:
    from tradex_domain.universe import load_universe
    from tradex_market_data.backfill import date_args

    start, end = date_args(args.months, args.start, args.end)
    if args.universe == "indices":
        return _backfill_indices(args, start, end)
    instruments = load_universe(args.universe)
    if args.limit > 0:
        instruments = instruments[:args.limit]
    if args.dry_run:
        print(f"backfill (dry run): would backfill {len(instruments)} "
              f"instrument(s) {start.date()}..{end.date()}")
        return 0
    brokers: dict[str, Any] = {}
    if args.broker in ("dhan", "both"):
        try:
            brokers["dhan"] = _build_broker("dhan")
        except Exception as exc:  # noqa: BLE001 — other brokers continue
            print(f"backfill: dhan unavailable ({exc}) — continuing without it")
    if args.broker in ("upstox", "both"):
        try:
            brokers["upstox"] = _build_broker("upstox")
        except Exception as exc:  # noqa: BLE001
            print(f"backfill: upstox unavailable ({exc}) — continuing without it")
    if not brokers:
        print("backfill: no brokers available")
        return 1
    report = _writer(args).backfill(
        brokers=brokers, instruments=instruments, start=start, end=end,
        timeframe=args.timeframe, batch_size=args.batch_size,
        max_workers=args.workers, skip_existing=args.skip_existing,
        min_gap_stamps=args.min_gap_stamps,
    )
    print(f"backfill: {report.rows_written} rows written across "
          f"{report.batches} batch(es); {report.symbols_fetched} symbol(s) fetched; "
          f"{len(report.failed)} failed; {report.conflicts} conflicting refused")
    return 1 if report.failed else 0


def _cmd_sync_universe(args: argparse.Namespace) -> int:
    writer = _writer(args)
    broker = None if args.dry_run else _build_broker(args.broker)
    report = writer.sync_universe(
        args.universe, broker=broker, skip_rename=args.skip_rename,
        skip_retry=args.skip_retry, dry_run=args.dry_run,
    )
    if args.dry_run:
        print(f"sync-universe (dry run): would add {len(report.added)}, "
              f"remove {len(report.removed)}")
    else:
        print(f"sync-universe: +{len(report.universe.added)} "
              f"-{len(report.universe.removed)} removed, "
              f"{len(report.renames)} renames, {report.elapsed_s:.0f}s")
    return 0


def _cmd_sync_fundamentals(args: argparse.Namespace) -> int:
    from tradex_domain.universe import load_universe
    from tradex_domain.value_objects import InstrumentId
    from tradex_market_data.fundamentals.providers import build_providers

    if args.symbols:
        ids = [InstrumentId.parse(s.strip()) for s in args.symbols.split(",") if s.strip()]
    else:
        ids = [i.instrument_id for i in load_universe(args.universe)]
    store = None
    writer = _writer(args)
    if args.store_dir:
        from tradex_market_data.fundamentals.store import FundamentalsStore

        store = FundamentalsStore(args.store_dir)
        writer = LakeWriter(root=args.data_root or None, fundamentals_store=store)
    providers = build_providers(
        nse_enabled=not args.no_nse, yahoo_enabled=not args.no_yahoo
    )
    if args.dry_run:
        print(f"would sync {len(ids)} instruments via {[p.name for p in providers]}")
        return 0
    wrote = writer.sync_fundamentals(ids, providers=providers)
    print(f"synced {wrote}/{len(ids)} instruments -> {writer.fundamentals_store.root}")
    return 0 if wrote else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tradex lake", description="Datalake ops")
    sub = parser.add_subparsers(dest="op", required=True)

    p = sub.add_parser("stats", help="Read-only coverage report")
    p.add_argument("--root", default=None)
    p.add_argument("--json", action="store_true")
    p.add_argument("--top", type=int, default=5)
    p.set_defaults(fn=_cmd_stats)

    p = sub.add_parser("audit", help="Resolution + plausibility audit (read-only)")
    p.add_argument("--universe", default="nifty500")
    p.add_argument("--root", default=None)
    p.add_argument("--masters-dir", default=None)
    p.add_argument("--min-turnover", type=float, default=_DEFAULT_MIN_TURNOVER)
    p.add_argument("--jump", type=float, default=_DEFAULT_JUMP)
    p.add_argument("--verify-source", type=int, default=0, metavar="N")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=_cmd_audit)

    for name, fn in (("clean", _cmd_clean), ("rename", _cmd_rename),
                     ("rescale", _cmd_rescale),
                     ("reconcile", _cmd_reconcile), ("backfill", _cmd_backfill),
                     ("sync-universe", _cmd_sync_universe),
                     ("sync-fundamentals", _cmd_sync_fundamentals)):
        p = sub.add_parser(name)
        p.add_argument("--data-root", default=None)
        p.set_defaults(fn=fn)
    sub.choices["clean"].add_argument("--symbols", default="")
    sub.choices["clean"].add_argument("--dry-run", action="store_true")
    p = sub.choices["rename"]
    p.add_argument("--from", dest="frm", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("--dry-run", action="store_true")
    p = sub.choices["rescale"]
    p.add_argument("--symbol", required=True)
    p.add_argument("--before", type=date.fromisoformat, required=True,
                   help="ex-date: every bar before it is rescaled")
    p.add_argument("--ratio", type=float, required=True,
                   help="old price / new price, e.g. 20 for a 20-for-1 split")
    p.add_argument("--apply", action="store_true")
    p = sub.choices["reconcile"]
    p.add_argument("--symbols", required=True)
    p.add_argument("--broker", default="upstox")
    p.add_argument("--from", dest="start", default=None)
    p.add_argument("--to", dest="end", default=None)
    p.add_argument("--tol", type=float, default=None)
    p.add_argument("--min-coverage", type=float, default=None)
    p.add_argument("--min-bars", type=int, default=None)
    p.add_argument("--window-days", type=int, default=None)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--json", action="store_true")
    p = sub.choices["backfill"]
    p.add_argument("--universe", default="nifty50",
                   choices=["nifty50", "nifty100", "nifty200", "nifty500", "indices"])
    p.add_argument("--timeframe", default="1m")
    p.add_argument("--months", type=int, default=3)
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--broker", default="dhan", choices=["dhan", "upstox", "both"])
    p.add_argument("--batch-size", type=int, default=20)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--skip-existing", action="store_true")
    p.add_argument("--min-gap-stamps", type=int, default=15)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--dry-run", action="store_true")
    p = sub.choices["sync-universe"]
    p.add_argument("--universe", default="nifty500")
    p.add_argument("--broker", default="dhan")
    p.add_argument("--skip-rename", action="store_true")
    p.add_argument("--skip-retry", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p = sub.choices["sync-fundamentals"]
    p.add_argument("--symbols", default="")
    p.add_argument("--universe", default="nifty50")
    p.add_argument("--store-dir", default=None)
    p.add_argument("--no-nse", action="store_true")
    p.add_argument("--no-yahoo", action="store_true")
    p.add_argument("--dry-run", action="store_true")

    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
