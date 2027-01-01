"""Intraday screener, run, official-change and coverage services."""

from __future__ import annotations

import logging
import re
from datetime import date, datetime
from typing import Any

from tradex_interfaces.lake import store

logger = logging.getLogger(__name__)


def parse_hhmm(raw: Any, default: str) -> str:
    text = str(raw if raw is not None else default).strip()
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?", text)
    if not m:
        raise ValueError(f"Invalid IST time '{text}'; expected HH:MM (09:15..15:30)")
    hh, mm = int(m.group(1)), int(m.group(2))
    mins = hh * 60 + mm
    if mins < 9 * 60 + 15 or mins > 15 * 60 + 30:
        raise ValueError(f"Time '{text}' outside NSE session 09:15..15:30")
    return f"{hh:02d}:{mm:02d}"


RANK_COLUMNS = {"rel_vol": "rel_vol", "pre_ret": "pre_ret_pct", "gap_pct": "gap_pct"}


def invalid_rank_by(rank_by: str) -> dict[str, Any] | None:
    if rank_by in RANK_COLUMNS:
        return None
    return {
        "ok": False,
        "error": "invalid_rank_by",
        "detail": f"rank_by {rank_by!r} must be one of {sorted(RANK_COLUMNS)}.",
    }


def build_intraday_screener_ctes(
    *,
    scan_time: str,
    vol_lookback_days: int,
    above_sma_days: int | None,
    gap_min_pct: float | None,
    gap_max_pct: float | None,
    pre_ret_min_pct: float | None,
    pre_ret_max_pct: float | None,
    rel_vol_min: float | None,
    rel_vol_max: float | None = None,
    close_pos_min: float | None,
    min_price: float,
    max_price: float | None,
    direction: str,
    rank_by: str,
) -> str:
    sma_len = max(5, min(200, int(above_sma_days))) if above_sma_days else 20
    vol_lb = max(3, min(60, int(vol_lookback_days)))
    filters = [
        "prev_close > 0",
        "open_px > 0",
        f"scan_px >= {float(min_price)}",
    ]
    if max_price is not None:
        filters.append(f"scan_px <= {float(max_price)}")
    if gap_min_pct is not None:
        filters.append(f"gap_pct >= {float(gap_min_pct)}")
    if gap_max_pct is not None:
        filters.append(f"gap_pct <= {float(gap_max_pct)}")
    if pre_ret_min_pct is not None:
        filters.append(f"pre_ret_pct >= {float(pre_ret_min_pct)}")
    if pre_ret_max_pct is not None:
        filters.append(f"pre_ret_pct <= {float(pre_ret_max_pct)}")
    if rel_vol_min is not None:
        filters.append(f"rel_vol >= {float(rel_vol_min)}")
    if rel_vol_max is not None:
        filters.append(f"rel_vol <= {float(rel_vol_max)}")
    if close_pos_min is not None:
        filters.append(f"close_pos >= {float(close_pos_min)}")
    if above_sma_days:
        if direction == "short":
            filters.append("prev_sma IS NOT NULL AND scan_px < prev_sma")
        else:
            filters.append("prev_sma IS NOT NULL AND scan_px > prev_sma")

    rank_col = RANK_COLUMNS[rank_by]
    if rank_col in ("pre_ret_pct", "gap_pct") and direction == "short":
        order_expr = f"{rank_col} ASC, rel_vol DESC, symbol ASC"
    else:
        ret_dir = "ASC" if direction == "short" else "DESC"
        order_expr = f"{rank_col} DESC, pre_ret_pct {ret_dir}, symbol ASC"

    from tradex_market_data.intraday_selector import build_intraday_feature_ctes

    feature_ctes = build_intraday_feature_ctes(
        scan_time=scan_time,
        vol_lookback_days=vol_lb,
        above_sma_days=sma_len,
        source_table="ohlcv_raw",
        include_kind_filter=False,
    )

    return f"""{feature_ctes},
        features AS (
            SELECT
                symbol,
                dt,
                round(open_px, 2) AS open_px,
                round(scan_px, 2) AS scan_px,
                round(prev_day_close, 2) AS prev_close,
                round(prev_sma, 2) AS prev_sma,
                vol_scan::BIGINT AS scan_volume,
                round(avg_vol_scan)::BIGINT AS avg_scan_volume,
                round(
                    ((open_px / NULLIF(prev_day_close, 0)) - 1.0) * 100.0,
                    2
                ) AS gap_pct,
                round(
                    ((scan_px / NULLIF(open_px, 0)) - 1.0) * 100.0,
                    2
                ) AS pre_ret_pct,
                round(vol_scan / NULLIF(avg_vol_scan, 0), 2) AS rel_vol,
                round(
                    (scan_px - lo_scan) / NULLIF(hi_scan - lo_scan, 0),
                    3
                ) AS close_pos
            FROM scan_hist
            WHERE avg_vol_scan IS NOT NULL
              AND avg_vol_scan > 0
              AND hist_vol_count >= {max(3, min(vol_lb, 5))}
        ),
        filtered AS (
            SELECT
                *,
                row_number() OVER (PARTITION BY dt ORDER BY {order_expr}) AS day_rank
            FROM features
            WHERE {" AND ".join(filters)}
        )
    """


def run_intraday_screener(
    limit: int,
    min_price: float,
    min_avg_volume: int,
    *,
    symbols: list[str] | None = None,
    order_by: str = "rank",
) -> dict[str, Any]:
    """With ``symbols``, facts for just those stocks: no limit and no list filters."""
    recent_files, universe_count = store.recent_parquet_files(months_back=3, symbols=symbols)
    expected_date_str, _ = store.gap_metadata(None)
    if not recent_files:
        return {
            "ok": False,
            "error": "no_matching_existing_symbols" if symbols else "empty_datalake",
            "universe_count": universe_count,
            "data_max_date": None,
            "expected_last_closed_date": expected_date_str,
            "has_gap": True,
            "rows": [],
        }

    list_filters = "" if symbols else f"""
              AND bar_count >= 16
              AND close >= {min_price}
              AND avg_daily_volume >= {min_avg_volume}"""
    # Pace from an older day is not comparable with the newest day's.
    order = (
        "(l.last_date = m.data_max_date) DESC, l.pace_ratio DESC NULLS LAST"
        if order_by == "pace"
        else "l.rank_score DESC"
    )
    cap = "" if symbols else f"LIMIT {limit}"

    cat, svc = store.service_for_files(recent_files)
    from duck_analytics.query import QueryTimeoutError

    try:
        sql = f"""
        WITH cutoff AS (
            -- each stock's own last stored minute, on its latest day
            SELECT symbol, max(timestamp)::TIME AS at_time
            FROM ohlcv_raw
            GROUP BY symbol
        ),
        daily AS (
            SELECT
                symbol,
                timestamp::DATE AS dt,
                -- NULL, so left out of the average, when nothing is stored by then
                sum(volume) FILTER (WHERE timestamp::TIME <= at_time) AS pace_volume,
                arg_min(open, timestamp) AS open,
                max(high) AS high,
                min(low) AS low,
                arg_max(close, timestamp) AS close,
                sum(volume) AS volume
            FROM ohlcv_raw
            JOIN cutoff USING (symbol)
            GROUP BY symbol, dt
        ),
        with_prev AS (
            SELECT
                symbol,
                dt,
                open,
                high,
                low,
                close,
                volume,
                pace_volume,
                avg(pace_volume) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING
                ) AS avg_pace_volume,
                lag(close) OVER (
                    PARTITION BY symbol ORDER BY dt
                ) AS prev_close,
                avg(close) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN 19 PRECEDING AND CURRENT ROW
                ) AS sma20,
                avg(volume) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING
                ) AS avg_daily_volume,
                row_number() OVER (
                    PARTITION BY symbol ORDER BY dt DESC
                ) AS rn_desc,
                count(*) OVER (PARTITION BY symbol) AS bar_count
            FROM daily
        ),
        with_tr AS (
            SELECT
                *,
                greatest(
                    high - low,
                    abs(high - COALESCE(prev_close, close)),
                    abs(low - COALESCE(prev_close, close))
                ) AS tr
            FROM with_prev
        ),
        with_atr AS (
            SELECT
                *,
                avg(tr) OVER (
                    PARTITION BY symbol ORDER BY dt
                    ROWS BETWEEN 13 PRECEDING AND CURRENT ROW
                ) AS atr14
            FROM with_tr
        ),
        latest AS (
            SELECT
                symbol,
                dt::VARCHAR AS last_date,
                round(open, 2) AS last_open,
                round(close, 2) AS last_close,
                round(prev_close, 2) AS prev_close,
                round(
                    ((close - prev_close) / NULLIF(prev_close, 0)) * 100.0,
                    2
                ) AS day_change_pct,
                round(
                    ((open - prev_close) / NULLIF(prev_close, 0)) * 100.0,
                    2
                ) AS gap_pct,
                round(avg_daily_volume)::BIGINT AS avg_daily_volume,
                round(volume)::BIGINT AS latest_volume,
                round(volume / NULLIF(avg_daily_volume, 0), 2) AS volume_ratio,
                CASE WHEN bar_count >= 16 THEN round(atr14, 2) END AS atr14,
                CASE WHEN bar_count >= 16
                    THEN round((atr14 / NULLIF(close, 0)) * 100.0, 2)
                END AS atr_pct,
                round(pace_volume / NULLIF(avg_pace_volume, 0), 2) AS pace_ratio,
                CASE WHEN avg_pace_volume > 0 THEN 'same-minutes-avg' END AS pace_method,
                (close > sma20) AS above_sma20,
                greatest(
                    abs(
                        ((close - prev_close) / NULLIF(prev_close, 0)) * 100.0
                    ),
                    COALESCE(volume / NULLIF(avg_daily_volume, 0), 0) * 2.5,
                    abs(
                        ((open - prev_close) / NULLIF(prev_close, 0)) * 100.0
                    ) * 1.5
                ) AS rank_score
            FROM with_atr
            WHERE rn_desc = 1
              AND prev_close > 0{list_filters}
        ),
        max_day AS (
            SELECT max(last_date) AS data_max_date FROM latest
        ),
        stats AS (
            SELECT
                count(*)::INTEGER AS evaluated_symbols,
                sum(
                    CASE WHEN day_change_pct > 0 THEN 1 ELSE 0 END
                )::INTEGER AS advances,
                sum(
                    CASE WHEN day_change_pct < 0 THEN 1 ELSE 0 END
                )::INTEGER AS declines,
                sum(
                    CASE WHEN above_sma20 THEN 1 ELSE 0 END
                )::INTEGER AS above_sma20_count,
                sum(
                    CASE WHEN last_date < (SELECT data_max_date FROM max_day)
                    THEN 1 ELSE 0 END
                )::INTEGER AS lagging_symbols_count
            FROM latest
        )
        SELECT
            l.*,
            m.data_max_date,
            s.evaluated_symbols,
            s.advances,
            s.declines,
            s.above_sma20_count,
            s.lagging_symbols_count
        FROM latest l
        CROSS JOIN max_day m
        CROSS JOIN stats s
        ORDER BY {order}, l.symbol ASC
        {cap}
        """

        cur = svc.execute(
            sql,
            limit=store.LAKE_ROW_CAP,
            require_complete=True,
            include_fingerprint=False,
        )
        cols = cur.columns
        raw_rows = cur.rows

        data_max_date: str | None = None
        evaluated_symbols = 0
        advances = 0
        declines = 0
        above_sma20_count = 0
        lagging_symbols_count = 0
        rows: list[dict[str, Any]] = []
        for row in raw_rows:
            rec = {col: store.json_safe(val) for col, val in zip(cols, row)}
            data_max_date = rec.pop("data_max_date", None)
            evaluated_symbols = int(rec.pop("evaluated_symbols", 0) or 0)
            advances = int(rec.pop("advances", 0) or 0)
            declines = int(rec.pop("declines", 0) or 0)
            above_sma20_count = int(rec.pop("above_sma20_count", 0) or 0)
            lagging_symbols_count = int(rec.pop("lagging_symbols_count", 0) or 0)
            rec.pop("rank_score", None)
            rec.pop("above_sma20", None)
            rows.append(rec)

        shortlisted_syms = [str(r["symbol"]) for r in rows if r.get("symbol")]
        # An empty list would read the whole lake.
        yr_files = (
            store.recent_parquet_files(months_back=13, symbols=shortlisted_syms)[0]
            if shortlisted_syms
            else []
        )
        hl_map: dict[str, tuple[float, float]] = {}
        if yr_files:
            hl_cat, hl_svc = store.service_for_files(yr_files)
            with hl_cat:
                hl_rows = hl_svc.execute(
                    """
                    SELECT symbol, round(max(high), 2) AS high_52w,
                           round(min(low), 2) AS low_52w
                    FROM ohlcv_raw
                    WHERE timestamp >= CAST(? AS DATE) - INTERVAL 1 YEAR
                    GROUP BY symbol
                    """,
                    [data_max_date],
                    limit=store.LAKE_ROW_CAP,
                    require_complete=True,
                    include_fingerprint=False,
                ).rows
            for sym, hi, lo in hl_rows:
                if sym and hi is not None and lo is not None:
                    hl_map[str(sym)] = (float(hi), float(lo))

        for rec in rows:
            sym = str(rec.get("symbol", ""))
            px = float(rec.get("last_close", 0) or 0)
            hi, lo = hl_map.get(sym, (px, px))
            rec["high_52w"] = hi
            rec["low_52w"] = lo
            rec["near_52w_extreme"] = bool(
                (hi > 0 and ((hi - px) / hi) <= 0.03)
                or (lo > 0 and ((px - lo) / lo) <= 0.03)
            )

        expected_date_str, has_gap = store.gap_metadata(data_max_date)
        return {
            "ok": True,
            "source": "datalake",
            "universe_count": universe_count,
            "evaluated_symbols": evaluated_symbols,
            "advances": advances,
            "declines": declines,
            "above_sma20_count": above_sma20_count,
            "pct_above_sma20": round(
                (above_sma20_count / evaluated_symbols) * 100.0, 2
            )
            if evaluated_symbols > 0
            else 0.0,
            "lagging_symbols_count": lagging_symbols_count,
            "data_max_date": data_max_date,
            "expected_last_closed_date": expected_date_str,
            "has_gap": has_gap,
            "rows": rows,
        }
    except QueryTimeoutError as exc:
        return {"ok": False, "error": "query_timeout", "detail": str(exc)}
    finally:
        cat.close()


#: How long a screener answer may wait for the brokers' official closes.
OFFICIAL_CHANGE_TIMEOUT_S = 3.0


def with_official_change(
    rows: list[dict[str, Any]], quotes: dict[str, dict[str, Any]], today: date
) -> list[dict[str, Any]]:
    """Copies of ``rows``, today's measured from the exchange's previous close.

    The last stored bar of the day before is not the official close, which is
    what quotes use. ``rows`` is cached, so it is never edited.
    """
    out: list[dict[str, Any]] = []
    for row in rows:
        quote = quotes.get(f"NSE:{row['symbol']}") or {}
        prev = quote.get("prev_close")
        if row.get("last_date") != today.isoformat() or not prev or prev <= 0:
            out.append({**row, "change_basis": "last_bar"})
            continue
        out.append({
            **row,
            "prev_close": round(prev, 2),
            "day_change_pct": round((row["last_close"] - prev) / prev * 100.0, 2),
            "gap_pct": round((row["last_open"] - prev) / prev * 100.0, 2),
            "change_basis": "official",
        })
    return out


def apply_official_change(
    rows: list[dict[str, Any]], service: Any
) -> list[dict[str, Any]]:
    from tradex_domain.market_calendar import IST

    today = store.now(IST).date()
    # Only today's rows can change, so a closed market costs no broker call.
    ids = [f"NSE:{r['symbol']}" for r in rows if r.get("last_date") == today.isoformat()]
    quotes: dict[str, dict[str, Any]] = {}
    if ids:
        try:
            # The snapshot's age clock stops while the machine sleeps, so
            # check the quote's own day: yesterday's has the wrong prev_close.
            quotes = {
                key: quote
                for key, quote in service.quotes(ids, max_age_seconds=900)["quotes"].items()
                if quote.get("ts") is not None
                and datetime.fromtimestamp(quote["ts"] / 1000, IST).date() == today
            }
        except Exception:  # an absent service lands here too
            logger.warning("official close unavailable", exc_info=True)
    return with_official_change(rows, quotes, today)


#: What the intraday day floor is under C02 (blueprint:295). A day is admitted by
#: ``max(25, universe_count // 4)``, so the screened list is a separately named
#: unqualified subset rather than the counted universe. Removing the floor and
#: deriving ``as_of_date`` from a dated membership source is the deferred half of
#: this finding; until then the label ships with the numbers.
LAKE_COVERAGE_POLICY = "exploratory_named_subset"


def lake_day_coverage(
    svc: Any,
    members: list[str],
    selected_date: str | None,
    scan_time: str,
    date_source: str,
) -> dict[str, Any]:
    """Say what ``selected_date`` actually holds over the counted partitions.

    The presence test mirrors the gate's own aggregation (``raw_bars`` at
    ``:604`` plus ``scan_agg`` at ``:639``): a member holds the day when it has a
    recorded bar at or after 09:15 IST and at or before the scan minute. Nothing
    is imputed — a member with no bar that day is named in ``without_data``.

    ``CoverageReport`` (``research.py:628-666``) carries the counts so the same
    T06 contract guards them: one disposition per member, ``evaluated_members``
    never above ``expected_members``, ``UNQUALIFIED`` for a subset. Its interval
    and exclusion fields stay empty because this route measures a day's presence,
    not session intervals, and knows no documented suspension.
    ``calendar_version`` names the holiday set this same response's
    ``expected_last_closed_date`` is computed against (``_gap_metadata``); the
    count itself consults no calendar.
    """
    from tradex_domain.market_calendar import IST, MARKET_OPEN_STR
    from tradex_domain.research import CoverageReport, QualificationLevel

    day: date | None = None
    if selected_date:
        try:
            day = date.fromisoformat(selected_date)
        except ValueError:
            day = None  # a date string the contract cannot speak about

    holding: set[str] = set()
    if day is not None:
        cur = svc.execute(
            """
            SELECT DISTINCT symbol
            FROM ohlcv_raw
            WHERE timestamp::DATE = CAST(? AS DATE)
              AND timestamp::TIME >= CAST(? AS TIME)
              AND timestamp::TIME <= CAST(? AS TIME)
            """,
            [day.isoformat(), MARKET_OPEN_STR, f"{scan_time}:00"],
            limit=store.LAKE_ROW_CAP,
            require_complete=True,
            include_fingerprint=False,
        )
        holding = {str(r[0]) for r in cur.rows} & set(members)

    without_data = [s for s in members if s not in holding]
    if day is None:
        # No dateable day: disclose the empty holding rather than invent a window
        # for ``CoverageReport`` to certify.
        return {
            "instruments": len(members),
            "with_data": 0,
            "without_data": without_data,
            "selected_date": selected_date,
            "date_source": date_source,
            "policy": LAKE_COVERAGE_POLICY,
        }

    report = CoverageReport(
        universe_snapshot_id=f"lake:ohlcv:{len(members)}",
        required_window=(
            datetime.strptime(
                f"{day.isoformat()} {MARKET_OPEN_STR}", "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=IST),
            datetime.strptime(
                f"{day.isoformat()} {scan_time}:00", "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=IST),
        ),
        calendar_version="nse_holidays_2026_2027",
        expected_members=len(members),
        evaluated_members=len(members) - len(without_data),
        per_member_status={
            s: "with_data" if s in holding else "without_data" for s in members
        },
        missing_intervals=(),
        excluded_members_with_reason={},
        qualification=QualificationLevel.UNQUALIFIED,
    )
    return {
        "instruments": report.expected_members,
        "with_data": report.evaluated_members,
        "without_data": without_data,
        "selected_date": day.isoformat(),
        "date_source": date_source,
        "policy": LAKE_COVERAGE_POLICY,
    }


def run_intraday_screener_run(args: dict[str, Any]) -> dict[str, Any]:
    scan_time = parse_hhmm(args.get("scan_time"), "09:45")
    vol_lookback = max(3, min(60, int(args.get("vol_lookback_days", 14) or 14)))
    above_sma_days = (
        int(args["above_sma_days"])
        if args.get("above_sma_days") is not None
        else None
    )
    direction = (
        "short" if str(args.get("direction", "long")).lower() == "short" else "long"
    )
    rank_by = str(args.get("rank_by", "rel_vol")).lower()
    if (bad := invalid_rank_by(rank_by)) is not None:
        return bad
    max_picks = max(1, min(50, int(args.get("max_picks", 15) or 15)))
    min_price = max(1.0, float(args.get("min_price", 50) or 50))
    max_price = (
        float(args["max_price"]) if args.get("max_price") is not None else None
    )
    as_of_date = str(args.get("as_of_date", "") or "").strip() or None

    months_needed = max(
        2, min(8, int(((above_sma_days or 20) + vol_lookback) * 1.7 / 28) + 2)
    )
    recent_files, universe_count = store.recent_parquet_files(
        months_back=months_needed
    )
    # The same listing ``universe_count`` was counted from, kept as names so the
    # coverage statement can enumerate who is missing, not only how many.
    universe_members = store.lake_universe_symbols()
    expected_date_str, _ = store.gap_metadata(None)
    if not recent_files:
        return {
            "ok": False,
            "error": "empty_datalake",
            "universe_count": universe_count,
            "rows": [],
        }

    ctes = build_intraday_screener_ctes(
        scan_time=scan_time,
        vol_lookback_days=vol_lookback,
        above_sma_days=above_sma_days,
        gap_min_pct=(
            float(args["gap_min_pct"])
            if args.get("gap_min_pct") is not None
            else None
        ),
        gap_max_pct=(
            float(args["gap_max_pct"])
            if args.get("gap_max_pct") is not None
            else None
        ),
        pre_ret_min_pct=(
            float(args["pre_ret_min_pct"])
            if args.get("pre_ret_min_pct") is not None
            else None
        ),
        pre_ret_max_pct=(
            float(args["pre_ret_max_pct"])
            if args.get("pre_ret_max_pct") is not None
            else None
        ),
        rel_vol_min=(
            float(args["rel_vol_min"])
            if args.get("rel_vol_min") is not None
            else None
        ),
        rel_vol_max=(
            float(args["rel_vol_max"])
            if args.get("rel_vol_max") is not None
            else None
        ),
        close_pos_min=(
            float(args["close_pos_min"])
            if args.get("close_pos_min") is not None
            else None
        ),
        min_price=min_price,
        max_price=max_price,
        direction=direction,
        rank_by=rank_by,
    )

    cat, svc = store.service_for_files(recent_files)
    from duck_analytics.query import QueryTimeoutError

    try:
        if not (as_of_date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of_date)):
            day_filter = (
                "dt = (SELECT dt FROM (SELECT dt, count(*) AS cnt FROM scan_agg "
                "GROUP BY dt "
                f"HAVING cnt >= {max(25, universe_count // 4)} "
                "ORDER BY dt DESC LIMIT 1))"
            )
        else:
            day_filter = f"dt = DATE '{as_of_date}'"

        sql = f"""
        {ctes},
        target_day AS (
            SELECT
                (SELECT max(dt)::VARCHAR FROM scan_agg) AS data_max_date,
                (
                    SELECT dt::VARCHAR FROM scan_agg GROUP BY dt
                    HAVING count(*) >= {max(25, universe_count // 4)}
                    ORDER BY dt DESC LIMIT 1
                ) AS full_coverage_date
        )
        SELECT
            f.symbol,
            f.dt::VARCHAR AS date,
            f.open_px,
            f.scan_px,
            f.prev_close,
            f.prev_sma,
            f.gap_pct,
            f.pre_ret_pct,
            f.rel_vol,
            f.close_pos,
            f.scan_volume,
            f.avg_scan_volume,
            f.day_rank,
            t.data_max_date,
            t.full_coverage_date
        FROM filtered f
        CROSS JOIN target_day t
        WHERE f.{day_filter}
        ORDER BY f.day_rank ASC
        LIMIT {max_picks}
        """
        cur = svc.execute(
            sql,
            limit=store.LAKE_ROW_CAP,
            require_complete=True,
            include_fingerprint=False,
        )
        cols = cur.columns
        raw_rows = cur.rows
        data_max_date = None
        full_cov_date = None
        rows: list[dict[str, Any]] = []
        for r in raw_rows:
            rec = {c: store.json_safe(v) for c, v in zip(cols, r)}
            data_max_date = rec.pop("data_max_date", None)
            full_cov_date = rec.pop("full_coverage_date", None)
            rows.append(rec)

        if data_max_date is None:
            meta = svc.execute(
                "SELECT max(timestamp)::DATE::VARCHAR FROM ohlcv_raw",
                include_fingerprint=False,
            ).rows
            row0 = meta[0] if meta else None
            if row0 and row0[0]:
                data_max_date = str(row0[0])

        _, has_gap = store.gap_metadata(full_cov_date or data_max_date)
        # ``as_of_date`` semantics are unchanged; ``coverage`` only states what
        # that same date holds. Which of the three sources named it is disclosed
        # so the desk can tell a requested day from one the floor admitted.
        reported_as_of_date = as_of_date or full_cov_date or data_max_date
        date_source = (
            "requested"
            if as_of_date
            else "gate_selected"
            if full_cov_date
            else "lake_latest"
        )
        coverage = lake_day_coverage(
            svc,
            universe_members,
            reported_as_of_date,
            scan_time,
            date_source,
        )
        return {
            "ok": True,
            "source": "datalake",
            "as_of_date": reported_as_of_date,
            "scan_time": scan_time,
            "direction": direction,
            "universe_count": universe_count,
            "data_max_date": data_max_date,
            "expected_last_closed_date": expected_date_str,
            "has_gap": has_gap,
            "coverage": coverage,
            "rows": rows,
        }
    except QueryTimeoutError as exc:
        return {"ok": False, "error": "query_timeout", "detail": str(exc)}
    finally:
        cat.close()
