"""09:45 selection optimized for large post-lock |moves| (either direction).

Ported from the v2 selection script onto TradeX's duck_analytics layer:
``OhlcvDuckDB`` -> ``LakeQuery`` over ``DuckDBCatalog`` + ``QueryService``
(the guarded read-only path), ``trade_date`` -> ``ts::DATE``, and the
nifty200/500 loaders -> ``tradex_domain.universe.load_universe``.

Rule from ``artifacts/analysis/momentum_abs_winner.json`` when present,
else ``abs_morn_x_or`` — scored against actual 09:50-15:15 high/low
excursion: max(lock->aft_high %, lock->aft_low %).
"""
from __future__ import annotations

import argparse
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from tradex_domain.market_calendar import is_trading_day
from tradex_domain.universe import load_universe

from duck_analytics.catalog import DuckDBCatalog
from duck_analytics.config import AnalyticsConfig, months_between
from duck_analytics.query import QueryService

LAKE_ROOT = Path("/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tmp/momentum_abs/ohlcv")  # symlink -> <repo>/data/ohlcv

LOCK_DEFAULT = "09:45"
RULE_TOP_OR = "top_or"
RULE_TOP_ABS_MORN = "top_abs_morn"
RULE_TOP_RVOL = "top_rvol"
RULE_OR_X_RVOL = "or_x_rvol"
RULE_ABS_MORN_X_OR = "abs_morn_x_or"
RULE_WIDE_OR_TOP_RVOL = "wide_or_top_rvol"
RULE_SQRT_OR_X_ABS = "sqrt_or_x_abs"
RULE_OR_SQ_X_ABS = "or_sq_x_abs_morn"
KNOWN_RULES = (
    RULE_TOP_OR,
    RULE_TOP_ABS_MORN,
    RULE_TOP_RVOL,
    RULE_OR_X_RVOL,
    RULE_ABS_MORN_X_OR,
    RULE_WIDE_OR_TOP_RVOL,
    RULE_SQRT_OR_X_ABS,
    RULE_OR_SQ_X_ABS,
)
_FALLBACK_RULE = RULE_ABS_MORN_X_OR


def previous_trading_date(day: date) -> date:
    prev = day - timedelta(days=1)
    while not is_trading_day(prev):
        prev -= timedelta(days=1)
    return prev


def _universe_symbols(universe: str) -> set[str]:
    key = (universe or "nifty500").strip().lower()
    name = "nifty200" if key in {"nifty200", "nifty_200"} else "nifty500"
    return {e.symbol.strip().upper() for e in load_universe(name)}


def _lock_sql_time(locked_time: str) -> str:
    return locked_time if len(locked_time) == 8 else f"{locked_time}:00"


class LakeQuery:
    """``OhlcvDuckDB.query(sql, params) -> DataFrame`` over our guarded layer."""

    def __init__(self, cfg: AnalyticsConfig) -> None:
        self._catalog = DuckDBCatalog(cfg)
        self._svc = QueryService(self._catalog, cfg)

    def query(self, sql: str, params: list[object] | None = None) -> pd.DataFrame:
        res = self._svc.execute(sql, params, limit=50_000, require_complete=True)
        return pd.DataFrame(res.rows, columns=res.columns)

    def close(self) -> None:
        self._catalog.close()


def _scoped_db(trade_date: str) -> LakeQuery:
    """Catalog scoped to the trade month and the previous trading day's month."""
    day = datetime.strptime(trade_date, "%Y-%m-%d").date()
    months = set(months_between(day.replace(day=1), day))
    months |= set(months_between(previous_trading_date(day).replace(day=1), day))
    cfg = AnalyticsConfig(base_path=LAKE_ROOT, months=tuple(sorted(months)))
    return LakeQuery(cfg)


def lock_feature_frame(
    trade_date: str,
    *,
    locked_time: str = LOCK_DEFAULT,
    universe: str = "nifty500",
    db: LakeQuery | None = None,
) -> pd.DataFrame:
    """One row per symbol with features known at ``locked_time``."""
    lock = _lock_sql_time(locked_time)
    own = db is None
    db = db or _scoped_db(trade_date)
    try:
        today = db.query(
            f"""
            SELECT
                symbol,
                arg_min(open, ts) FILTER (
                    WHERE CAST(ts AS TIME) >= TIME '09:15:00'
                      AND CAST(ts AS TIME) <= TIME '09:20:00'
                ) AS session_open,
                arg_max(close, ts) FILTER (
                    WHERE CAST(ts AS TIME) < TIME '{lock}'
                ) AS lock_close,
                max(high) FILTER (WHERE CAST(ts AS TIME) < TIME '{lock}') AS or_high,
                min(low) FILTER (WHERE CAST(ts AS TIME) < TIME '{lock}') AS or_low,
                sum(volume) FILTER (WHERE CAST(ts AS TIME) < TIME '{lock}') AS vol_morn,
                count(*) FILTER (WHERE CAST(ts AS TIME) < TIME '{lock}') AS bars_morn
            FROM ohlcv
            WHERE ts::DATE = CAST(? AS DATE)
            GROUP BY 1
            HAVING session_open IS NOT NULL AND lock_close IS NOT NULL
               AND session_open > 0 AND bars_morn >= 20
            """,
            [trade_date],
        )
        day = datetime.strptime(trade_date, "%Y-%m-%d").date()
        prev = previous_trading_date(day).isoformat()
        prior = db.query(
            f"""
            SELECT
                symbol,
                sum(volume) FILTER (WHERE CAST(ts AS TIME) < TIME '{lock}') AS vol_morn_prev
            FROM ohlcv
            WHERE ts::DATE = CAST(? AS DATE)
            GROUP BY 1
            """,
            [prev],
        )
    finally:
        if own:
            db.close()

    if today is None or today.empty:
        return pd.DataFrame(
            columns=["symbol", "morning_ret", "or_width", "rvol_morn", "vol_morn", "bars_morn"]
        )

    allowed = _universe_symbols(universe)
    out = today[today["symbol"].astype(str).str.upper().isin(allowed)].copy()
    out["symbol"] = out["symbol"].astype(str).str.upper()
    if prior is not None and not prior.empty:
        prior = prior.copy()
        prior["symbol"] = prior["symbol"].astype(str).str.upper()
        out = out.merge(prior[["symbol", "vol_morn_prev"]], on="symbol", how="left")
    else:
        out["vol_morn_prev"] = np.nan

    for col in ("session_open", "lock_close", "or_high", "or_low", "vol_morn", "vol_morn_prev"):
        out[col] = pd.to_numeric(out[col], errors="coerce")

    out["morning_ret"] = (out["lock_close"] / out["session_open"] - 1.0) * 100.0
    out["or_width"] = (out["or_high"] - out["or_low"]) / out["session_open"] * 100.0
    prev_vol = out["vol_morn_prev"].replace(0, np.nan)
    out["rvol_morn"] = (out["vol_morn"] / prev_vol).replace([np.inf, -np.inf], np.nan).fillna(1.0)
    return out.reset_index(drop=True)


def _rank_picks(feats: pd.DataFrame, rule: str, top_k: int) -> pd.DataFrame:
    rvol = feats["rvol_morn"].replace([np.inf, -np.inf], np.nan).fillna(1.0)
    if rule == RULE_TOP_OR:
        return feats.nlargest(top_k, "or_width")
    if rule == RULE_TOP_ABS_MORN:
        return feats.assign(_s=feats["morning_ret"].abs()).nlargest(top_k, "_s")
    if rule == RULE_TOP_RVOL:
        return feats.assign(_s=rvol).nlargest(top_k, "_s")
    if rule == RULE_OR_X_RVOL:
        return feats.assign(_s=feats["or_width"] * rvol).nlargest(top_k, "_s")
    if rule == RULE_ABS_MORN_X_OR:
        return feats.assign(_s=feats["morning_ret"].abs() * feats["or_width"]).nlargest(top_k, "_s")
    if rule == RULE_SQRT_OR_X_ABS:
        return feats.assign(
            _s=np.sqrt(feats["or_width"].clip(lower=0.0)) * feats["morning_ret"].abs()
        ).nlargest(top_k, "_s")
    if rule == RULE_OR_SQ_X_ABS:
        return feats.assign(
            _s=(feats["or_width"] ** 2) * feats["morning_ret"].abs()
        ).nlargest(top_k, "_s")
    if rule == RULE_WIDE_OR_TOP_RVOL:
        thr = float(feats["or_width"].quantile(0.70))
        pool = feats.loc[feats["or_width"] >= thr]
        if pool.empty:
            pool = feats
        return pool.assign(_s=pool["rvol_morn"]).nlargest(top_k, "_s")
    raise ValueError(f"unknown momentum_abs rule {rule!r}; expected one of {KNOWN_RULES}")


def select_momentum_abs_for_date(
    trade_date: str,
    *,
    top_k: int = 3,
    rule: str | None = None,
    locked_time: str = LOCK_DEFAULT,
    universe: str = "nifty500",
    db: LakeQuery | None = None,
) -> list[str]:
    """Return NSE symbols ranked for expected large |post-lock| move."""
    if top_k < 1:
        return []
    key = (rule or _FALLBACK_RULE).strip().lower()
    if key not in KNOWN_RULES:
        raise ValueError(f"unknown momentum_abs rule {rule!r}; expected one of {KNOWN_RULES}")

    feats = lock_feature_frame(
        trade_date, locked_time=locked_time, universe=universe, db=db,
    )
    if feats.empty:
        return []
    picks = _rank_picks(feats, key, top_k)
    return picks["symbol"].tolist()


def latest_lake_date() -> str:
    cfg = AnalyticsConfig(base_path=LAKE_ROOT)
    cat = DuckDBCatalog(cfg)
    try:
        row = cat.connection.execute(
            "SELECT max(ts::DATE) FROM ohlcv WHERE symbol='RELIANCE'"
        ).fetchone()
    finally:
        cat.close()
    return row[0].isoformat() if row and row[0] else ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="YYYY-MM-DD (default: latest in lake)")
    ap.add_argument("--rule", default=_FALLBACK_RULE, choices=KNOWN_RULES)
    ap.add_argument("--top-k", type=int, default=3)
    ap.add_argument("--lock", default=LOCK_DEFAULT)
    ap.add_argument("--universe", default="nifty500")
    ap.add_argument("--features-out", default=None)
    args = ap.parse_args()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?", args.lock):
        ap.error("--lock must be HH:MM[:SS]")

    trade_date = args.date or latest_lake_date()
    print(f"trade_date={trade_date} rule={args.rule} lock={args.lock} universe={args.universe}")

    db = _scoped_db(trade_date)
    try:
        feats = lock_feature_frame(
            trade_date,
            locked_time=args.lock,
            universe=args.universe,
            db=db,
        )
    finally:
        db.close()
    print(f"feature rows: {len(feats)}")
    if feats.empty:
        return

    picks = _rank_picks(feats, args.rule, args.top_k)
    cols = [c for c in ("symbol", "morning_ret", "or_width", "rvol_morn", "vol_morn", "bars_morn") if c in picks.columns]
    print(picks[cols].to_string(index=False))

    if args.features_out:
        feats.to_csv(args.features_out, index=False)
        print(f"features -> {args.features_out}")

    # Actual post-lock excursion for the picks (lock+5m open -> day high/low).
    lock_t = _lock_sql_time(args.lock)
    aft_open_t = (datetime.strptime(lock_t, "%H:%M:%S") + timedelta(minutes=5)).strftime("%H:%M:%S")
    syms = picks["symbol"].tolist()
    in_list = ", ".join(f"'{s}'" for s in syms)
    db = _scoped_db(trade_date)
    try:
        aft = db.query(
            f"""
            SELECT symbol,
                   arg_min(open, ts) FILTER (WHERE CAST(ts AS TIME) >= TIME '{aft_open_t}') AS aft_open,
                   max(high) FILTER (WHERE CAST(ts AS TIME) >= TIME '{aft_open_t}'
                                     AND CAST(ts AS TIME) <= TIME '15:15:00') AS aft_high,
                   min(low) FILTER (WHERE CAST(ts AS TIME) >= TIME '{aft_open_t}'
                                    AND CAST(ts AS TIME) <= TIME '15:15:00') AS aft_low
            FROM ohlcv
            WHERE ts::DATE = CAST(? AS DATE) AND symbol IN ({in_list})
            GROUP BY 1
            """,
            [trade_date],
        )
    finally:
        db.close()
    merged = picks.merge(aft, on="symbol", how="left")
    for col in ("aft_open", "aft_high", "aft_low"):
        merged[col] = pd.to_numeric(merged[col], errors="coerce")
    merged["up_exc_pct"] = (merged["aft_high"] / merged["aft_open"] - 1.0) * 100.0
    merged["dn_exc_pct"] = (1.0 - merged["aft_low"] / merged["aft_open"]) * 100.0
    merged["max_abs_exc_pct"] = merged[["up_exc_pct", "dn_exc_pct"]].max(axis=1).abs()
    print("\nactual post-lock excursion:")
    print(merged[["symbol", "aft_open", "up_exc_pct", "dn_exc_pct", "max_abs_exc_pct"]].to_string(index=False))


if __name__ == "__main__":
    main()
