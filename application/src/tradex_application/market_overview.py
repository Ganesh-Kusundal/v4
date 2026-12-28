"""Market overview + Indian sector heatmap (W4A T8, ported from Node).

Ports ``getMarketOverview`` and ``getIndianSectorHeatmap``
(``vibe-trading/backend/services/marketData.ts``) as pure functions over an
injected series loader: bars and quotes arrive as arguments (desk R7-style),
no IO lives here. The route binds a datalake loader; tests bind fakes.

Honesty rules carried over from the Node originals: unavailable/synthetic
sources are labelled, never dressed as measured data; missing volatility,
anchor or VIX data yields ``null`` (never a fabricated 0/"Balanced"); a
benchmark with no bars and no live quote is an explicit all-zero
``unavailable`` tile.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from tradex_application.desk._num import to_fixed
from tradex_application.desk.candidate import (
    CandidateQuote,
    day_baseline_pct,
    resolve_quote_session_day,
    session_day_from_bars,
)
from tradex_application.desk.indicators import Bar
from tradex_application.desk.workspace import HeatmapSector

#: ``(bars, source)`` per symbol, ``days`` of history requested.
SeriesLoader = Callable[[str, int], "tuple[list[Bar], str]"]

OVERVIEW_RANGES: dict[str, int] = {"1M": 22, "3M": 65, "6M": 130, "1Y": 252}

_UNAVAILABLE = "unavailable"
_SYNTHETIC = "local_sim"
_DEAD_SOURCES = {_UNAVAILABLE, _SYNTHETIC}


def _is_live(source: str) -> bool:
    return source not in _DEAD_SOURCES


def _r2(value: float) -> float:
    return float(to_fixed(value, 2))


@dataclass(frozen=True, slots=True)
class _Spec:
    symbol: str
    name: str
    category: str = ""
    unit: str = ""
    color: str = ""


_IN_BENCHMARKS = (
    _Spec("NIFTY", "Nifty 50", "NSE Benchmark", "pts", "#2563eb"),
    _Spec("BANKNIFTY", "Bank Nifty", "Banking Index", "pts", "#0f766e"),
    _Spec("SENSEX", "BSE Sensex", "BSE Benchmark", "pts", "#6366f1"),
    _Spec("NIFTY IT", "Nifty IT", "IT Services", "pts", "#0891b2"),
    _Spec("GOLDBEES", "Gold BeES (INR)", "Commodities", "INR", "#d97706"),
    _Spec("USDINR=X", "USD / INR", "FX Rate", "INR", "#64748b"),
    _Spec("INDIAVIX", "India VIX", "Volatility Index", "pts", "#ea580c"),
)
_IN_SECTORS = (
    _Spec("BANKNIFTY", "Nifty Bank"),
    _Spec("NIFTY IT", "Nifty IT"),
    _Spec("NIFTY AUTO", "Nifty Auto"),
    _Spec("NIFTY PHARMA", "Nifty Pharma"),
    _Spec("NIFTY FMCG", "Nifty FMCG"),
    _Spec("NIFTY METAL", "Nifty Metal"),
    _Spec("NIFTY ENERGY", "Nifty Energy"),
)
_GLOBAL_BENCHMARKS = (
    _Spec("^GSPC", "S&P 500", "US Benchmark", "pts", "#2563eb"),
    _Spec("^IXIC", "Nasdaq Composite", "US Tech", "pts", "#0f766e"),
    _Spec("^DJI", "Dow Jones 30", "US Blue Chip", "pts", "#6366f1"),
    _Spec("^FTSE", "FTSE 100", "UK Benchmark", "pts", "#0891b2"),
    _Spec("^N225", "Nikkei 225", "Japan Benchmark", "pts", "#14b8a6"),
    _Spec("GC=F", "Gold Futures", "Commodities", "USD", "#d97706"),
    _Spec("CL=F", "WTI Crude Oil", "Commodities", "USD", "#64748b"),
    _Spec("^VIX", "CBOE VIX", "Volatility Index", "pts", "#ea580c"),
)
_GLOBAL_SECTORS = (
    _Spec("XLK", "Technology (XLK)"),
    _Spec("XLF", "Financials (XLF)"),
    _Spec("XLV", "Healthcare (XLV)"),
    _Spec("XLE", "Energy (XLE)"),
    _Spec("XLY", "Cons. Disc (XLY)"),
    _Spec("XLI", "Industrials (XLI)"),
    _Spec("XLP", "Cons. Staples (XLP)"),
)


def _calc_annualized_vol(closes: list[float], window: int = 20) -> float:
    sliced = closes[-max(5, window + 1):]
    if len(sliced) < 3:
        return 0.0
    rets = [
        (sliced[i] - sliced[i - 1]) / max(1e-9, sliced[i - 1])
        for i in range(1, len(sliced))
    ]
    mean = sum(rets) / len(rets)
    variance = sum((r - mean) ** 2 for r in rets) / len(rets)
    return _r2(math.sqrt(variance * 252) * 100)


def _calc_rolling_vol(closes: list[float], window: int = 20) -> list[float | None]:
    out: list[float | None] = []
    for i in range(len(closes)):
        if i < window:
            out.append(None)
            continue
        window_closes = closes[i - window: i + 1]
        rets = [
            (window_closes[j] - window_closes[j - 1])
            / max(1e-9, window_closes[j - 1])
            for j in range(1, len(window_closes))
        ]
        mean = sum(rets) / len(rets) if rets else 0.0
        variance = sum((r - mean) ** 2 for r in rets) / len(rets) if rets else 0.0
        if variance < 1e-12:
            out.append(0.0)
        else:
            out.append(_r2(math.sqrt(variance * 252) * 100))
    return out


def _live_ltp(quote: CandidateQuote | None) -> float | None:
    if quote is None:
        return None
    ltp = quote.ltp
    return ltp if (ltp is not None and ltp > 0 and math.isfinite(ltp)) else None


def _gateway_tile(spec: _Spec, live_ltp: float, quote: CandidateQuote | None) -> dict[str, Any]:
    prev = quote.prev_close if quote else None
    if not (prev is not None and prev > 0 and math.isfinite(prev)):
        qopen = quote.open if quote else None
        prev = qopen if (qopen is not None and qopen > 0) else live_ltp
    chg = ((live_ltp - prev) / prev * 100) if prev > 0 else 0.0
    return {
        "symbol": spec.symbol,
        "name": spec.name,
        "category": spec.category,
        "unit": spec.unit,
        "color": spec.color,
        "last": _r2(live_ltp),
        "prev_close": _r2(prev),
        "change_1d_pct": _r2(chg),
        "change_period_pct": _r2(chg),
        "high": _r2(live_ltp),
        "low": _r2(live_ltp),
        "ann_vol_pct": 0.0,
        "source": "gateway",
        "sparkline": [],
    }


def get_market_overview(
    loader: SeriesLoader,
    *,
    range_input: str = "3M",
    market_input: str = "IN",
    quotes: Mapping[str, CandidateQuote] | None = None,
    stock_breadth: Callable[[], Mapping[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Port of ``getMarketOverview(range, market)`` over an injected loader.

    ``stock_breadth`` returns the latest session's advance/decline row for NSE
    stocks. Without one the breadth counts are zero: index tiles are not breadth.
    """
    range_name = range_input if range_input in OVERVIEW_RANGES else "3M"
    market = "GLOBAL" if market_input.strip().upper() == "GLOBAL" else "IN"
    target_days = OVERVIEW_RANGES[range_name]
    fetch_days = target_days + 25

    benchmarks = _GLOBAL_BENCHMARKS if market == "GLOBAL" else _IN_BENCHMARKS
    sector_specs = _GLOBAL_SECTORS if market == "GLOBAL" else _IN_SECTORS
    anchor_symbol = "^GSPC" if market == "GLOBAL" else "NIFTY"
    secondary_vol_symbol = "^IXIC" if market == "GLOBAL" else "BANKNIFTY"
    vix_symbol = "^VIX" if market == "GLOBAL" else "INDIAVIX"
    quote_map: Mapping[str, CandidateQuote] = quotes or {}

    loaded: dict[str, tuple[list[Bar], str]] = {}
    for symbol in dict.fromkeys(
        [b.symbol for b in benchmarks] + [s.symbol for s in sector_specs]
    ):
        loaded[symbol] = loader(symbol, fetch_days)

    anchor_full = loaded.get(anchor_symbol, ([], _UNAVAILABLE))[0]
    if not anchor_full:
        anchor_full = next(
            (
                loaded.get(b.symbol, ([], _UNAVAILABLE))[0]
                for b in benchmarks
                if loaded.get(b.symbol, ([], ""))[0]
            ),
            [],
        )
    ref_bars = anchor_full[-target_days:] if target_days else []
    dates = [b.time for b in ref_bars]
    as_of = dates[-1] if dates else ""

    performance_series: dict[str, Any] = {}
    indices: list[dict[str, Any]] = []
    for spec in benchmarks:
        full_bars, source = loaded.get(spec.symbol, ([], _UNAVAILABLE))
        quote = quote_map.get(spec.symbol)
        live_ltp = _live_ltp(quote)
        if not full_bars or not dates:
            if live_ltp is not None:
                indices.append(_gateway_tile(spec, live_ltp, quote))
            else:
                indices.append(
                    {
                        "symbol": spec.symbol,
                        "name": spec.name,
                        "category": spec.category,
                        "unit": spec.unit,
                        "color": spec.color,
                        "last": 0.0,
                        "prev_close": 0.0,
                        "change_1d_pct": 0.0,
                        "change_period_pct": 0.0,
                        "high": 0.0,
                        "low": 0.0,
                        "ann_vol_pct": 0.0,
                        "source": _UNAVAILABLE if not full_bars else source,
                        "sparkline": [],
                    }
                )
            continue

        window_bars = full_bars[-len(dates):]
        by_date = {b.time: b.close for b in full_bars}
        carry = window_bars[0].close if window_bars else 0.0
        aligned: list[float] = []
        for idx, day in enumerate(dates):
            if day in by_date:
                carry = by_date[day]
            elif idx < len(window_bars):
                carry = window_bars[idx].close
            aligned.append(carry)
        if live_ltp is not None and aligned:
            aligned[-1] = live_ltp

        first = max(1e-9, aligned[0]) if aligned else 1.0
        last = live_ltp if live_ltp is not None else (aligned[-1] if aligned else first)
        session_day = resolve_quote_session_day(full_bars, quote)
        baseline = day_baseline_pct(last, full_bars, quote, session_day)
        prev = aligned[-2] if len(aligned) >= 2 else last
        change_1d = (
            baseline
            if baseline is not None
            else ((last - prev) / max(1e-9, prev)) * 100
        )
        change_period = ((last - first) / first) * 100
        high = max([*aligned, last]) if aligned else last
        low = min([*aligned, last]) if aligned else last
        ann_vol = _calc_annualized_vol([b.close for b in full_bars], 20)

        performance_series[spec.symbol] = {
            "close": [_r2(c) for c in aligned],
            "return_pct": [_r2(((c - first) / first) * 100) for c in aligned],
            "rebased_100": [_r2((c / first) * 100) for c in aligned],
        }
        step = max(1, len(aligned) // 28)
        sparkline = [
            {"time": dates[i], "close": _r2(aligned[i])}
            for i in range(0, len(aligned), step)
        ]
        if sparkline and dates and sparkline[-1]["time"] != dates[-1]:
            sparkline.append({"time": dates[-1], "close": _r2(last)})

        indices.append(
            {
                "symbol": spec.symbol,
                "name": spec.name,
                "category": spec.category,
                "unit": spec.unit,
                "color": spec.color,
                "last": _r2(last),
                "prev_close": _r2(prev),
                "change_1d_pct": _r2(change_1d),
                "change_period_pct": _r2(change_period),
                "high": _r2(high),
                "low": _r2(low),
                "ann_vol_pct": ann_vol,
                "source": source,
                "sparkline": sparkline,
            }
        )

    sectors: list[dict[str, Any]] = []
    for spec in sector_specs:
        bars, source = loaded.get(spec.symbol, ([], _UNAVAILABLE))
        window = bars[-target_days:] if target_days else []
        quote = quote_map.get(spec.symbol)
        live_ltp = _live_ltp(quote)
        if not window:
            if live_ltp is not None:
                tile = _gateway_tile(spec, live_ltp, quote)
                sectors.append(
                    {
                        "symbol": spec.symbol,
                        "name": spec.name,
                        "last": tile["last"],
                        "return_period_pct": tile["change_period_pct"],
                        "return_5d_pct": tile["change_period_pct"],
                        "ann_vol_pct": 0.0,
                        "source": "gateway",
                    }
                )
            else:
                sectors.append(
                    {
                        "symbol": spec.symbol,
                        "name": spec.name,
                        "last": 0.0,
                        "return_period_pct": 0.0,
                        "return_5d_pct": 0.0,
                        "ann_vol_pct": 0.0,
                        "source": _UNAVAILABLE,
                    }
                )
            continue
        closes = [b.close for b in window]
        first = max(1e-9, closes[0]) if closes else 1.0
        last = live_ltp if live_ltp is not None else (closes[-1] if closes else first)
        prev5 = closes[max(0, len(closes) - 6)] if closes else first
        sectors.append(
            {
                "symbol": spec.symbol,
                "name": spec.name,
                "last": _r2(last),
                "return_period_pct": _r2(((last - first) / first) * 100),
                "return_5d_pct": _r2(((last - prev5) / max(1e-9, prev5)) * 100),
                "ann_vol_pct": _calc_annualized_vol([b.close for b in bars], 20),
                "source": "gateway"
                if (live_ltp is not None and source == _UNAVAILABLE)
                else source,
            }
        )
    sectors.sort(
        key=lambda s: (not _is_live(s["source"]), -s["return_period_pct"])
    )

    primary_vol_full = _calc_rolling_vol([b.close for b in anchor_full], 20)
    secondary_bars = loaded.get(secondary_vol_symbol, ([], _UNAVAILABLE))[0]
    secondary_vol_full = _calc_rolling_vol([b.close for b in secondary_bars], 20)
    primary_window = primary_vol_full[-len(dates):] if dates else []
    secondary_window = secondary_vol_full[-len(dates):] if dates else []
    valid_primary = sorted(v for v in primary_window if v is not None)
    median_vol = valid_primary[len(valid_primary) // 2] if valid_primary else None

    excluded = {vix_symbol, "USDINR=X"}
    live_indices = [
        x for x in indices if x["symbol"] not in excluded and _is_live(x["source"])
    ]
    stocks = (stock_breadth() if stock_breadth and market == "IN" else None) or {}
    avg_vol = (
        _r2(sum(x["ann_vol_pct"] for x in live_indices) / len(live_indices))
        if live_indices
        else None
    )
    anchor_item = next((x for x in indices if x["symbol"] == anchor_symbol), None)
    vix_item = next((x for x in indices if x["symbol"] == vix_symbol), None)
    has_anchor = anchor_item is not None and _is_live(anchor_item["source"])
    vix_level = (
        vix_item["last"]
        if (vix_item is not None and _is_live(vix_item["source"]) and vix_item["last"] > 0)
        else None
    )
    if not has_anchor or vix_level is None:
        regime = None
    elif (anchor_item["change_period_pct"] > 2 if anchor_item else False) and vix_level < 18:
        regime = "Risk-On"
    elif (anchor_item and anchor_item["change_period_pct"] < -2) or vix_level >= 21:
        regime = "Defensive"
    else:
        regime = "Balanced"

    by_perf = sorted(
        live_indices, key=lambda x: x["change_period_pct"], reverse=True
    )
    anchor_name = "S&P 500" if market == "GLOBAL" else "Nifty 50"

    return {
        "as_of": as_of,
        "range": range_name,
        "market": market,
        "currency": "USD" if market == "GLOBAL" else "INR",
        "indices": indices,
        "performance_series": {"dates": dates, "series": performance_series},
        "sectors": sectors,
        "volatility_series": {
            "dates": dates,
            "primary_label": "S&P 500 20D Vol" if market == "GLOBAL" else "Nifty 50 20D Vol",
            "secondary_label": "Nasdaq 20D Vol" if market == "GLOBAL" else "Bank Nifty 20D Vol",
            "nifty_vol_20d": primary_window,
            "banknifty_vol_20d": secondary_window,
            "median_vol": _r2(median_vol) if median_vol is not None else None,
        },
        "breadth": {
            "advancers": stocks.get("advances", 0),
            "decliners": stocks.get("declines", 0),
            "total": stocks.get("total_symbols", 0),
            "as_of": stocks.get("date"),
            "avg_vol_pct": avg_vol,
            "vix_level": vix_level,
            "regime": regime,
            "top_performer": {
                "symbol": by_perf[0]["symbol"] if by_perf else anchor_symbol,
                "name": by_perf[0]["name"] if by_perf else anchor_name,
                "return_pct": by_perf[0]["change_period_pct"] if by_perf else 0.0,
            },
            "laggard": {
                "symbol": by_perf[-1]["symbol"] if by_perf else "",
                "name": by_perf[-1]["name"] if by_perf else "Unavailable",
                "return_pct": by_perf[-1]["change_period_pct"] if by_perf else 0.0,
            },
        },
    }


# ---------------------------------------------------------------------------
# Indian sector heatmap (port of getIndianSectorHeatmap)
# ---------------------------------------------------------------------------

_HEATMAP_SECTORS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("Banking", "^NSEBANK", ("SBIN", "HDFCBANK", "ICICIBANK", "AXISBANK", "KOTAKBANK")),
    ("IT", "^CNXIT", ("INFY", "TCS", "WIPRO", "HCLTECH")),
    ("Pharma", "^CNXPHARMA", ("SUNPHARMA", "CIPLA", "DRREDDY")),
    ("Auto", "^CNXAUTO", ("TMPV", "MARUTI", "M&M")),
    ("FMCG", "^CNXFMCG", ("ITC", "HINDUNILVR")),
    ("Metals", "^CNXMETAL", ("TATASTEEL", "HINDALCO", "JSWSTEEL")),
    ("Energy", "^CNXENERGY", ("RELIANCE", "NTPC", "POWERGRID")),
    ("Realty", "^CNXREALTY", ("DLF", "GODREJPROP", "OBEROIRLTY")),
    ("Financial Services", "FINNIFTY", ("BAJFINANCE", "BAJAJFINSV", "SHRIRAMFIN")),
    ("PSU Banks", "NIFTY PSU BANK", ("SBIN", "BANKBARODA", "PNB", "CANBK")),
    ("Healthcare", "NIFTY HEALTHCARE", ("APOLLOHOSP", "MAXHEALTH", "FORTIS")),
    ("Oil & Gas", "NIFTY OIL AND GAS", ("ONGC", "BPCL", "IOC")),
    ("Consumer Durables", "NIFTY CONSR DURBL", ("TITAN", "HAVELLS", "DIXON")),
    ("Media", "NIFTY MEDIA", ("ZEEL", "SUNTV", "PVRINOX")),
    ("Infrastructure", "NIFTYINFRA", ("LT", "BHARTIARTL", "ULTRACEMCO")),
    ("Defence", "NIFTY IND DEFENCE", ("HAL", "BEL", "BDL")),
)


@dataclass(frozen=True, slots=True)
class IndianHeatmap:
    payload: dict[str, Any]
    sectors: tuple[HeatmapSector, ...]


def compute_indian_heatmap(
    loader: SeriesLoader,
    *,
    quotes: Mapping[str, CandidateQuote] | None = None,
) -> IndianHeatmap:
    """Sector tiles + benchmarks; ``sectors`` feed desk ``sync_heatmap``."""
    quote_map: Mapping[str, CandidateQuote] = quotes or {}
    # Node keys quotes by gateway id (^NSEI etc.); the Python loader keys by
    # the index symbol directly, and so do its quotes.
    symbols = ["^NSEI", "^BSESN"] + [spec[1] for spec in _HEATMAP_SECTORS]
    loaded: dict[str, tuple[list[Bar], str]] = {
        sym: loader(sym, 30) for sym in dict.fromkeys(symbols)
    }

    def entry(sym: str) -> tuple[list[Bar], str]:
        return loaded.get(sym, ([], _UNAVAILABLE))

    def level(sym: str) -> tuple[float, str]:
        bars, source = entry(sym)
        quote = quote_map.get(sym)
        ltp = _live_ltp(quote)
        if ltp is not None:
            return ltp, "gateway"
        return (bars[-1].close if bars else 0.0), source

    def change_pct(sym: str, last: float) -> float | None:
        bars, _src = entry(sym)
        quote = quote_map.get(sym)
        day = resolve_quote_session_day(bars, quote)
        return day_baseline_pct(last, bars, quote, day)

    def bench(sym: str, name: str) -> dict[str, Any]:
        last, source = level(sym)
        chg = change_pct(sym, last)
        return {
            "symbol": sym,
            "name": name,
            "last": _r2(last),
            "changePct": _r2(chg) if chg is not None else None,
            "source": source,
        }

    tiles: list[dict[str, Any]] = []
    desk_sectors: list[HeatmapSector] = []
    for sector_name, index_symbol, peers in _HEATMAP_SECTORS:
        bars, _src = entry(index_symbol)
        last, source = level(index_symbol)
        quote = quote_map.get(index_symbol)
        session_day = resolve_quote_session_day(bars, quote)
        chg = change_pct(index_symbol, last)
        prior = (
            [b for b in bars if b.time[:10] < session_day]
            if session_day
            else bars
        )
        prev5 = prior[max(0, len(prior) - 5)].close if prior else None
        change5d = (
            _r2(((last - prev5) / prev5) * 100)
            if (prev5 is not None and prev5 > 0)
            else None
        )
        status = (
            "Mixed"
            if chg is None
            else "Strong"
            if chg >= 0.65
            else "Weak"
            if chg <= -0.65
            else "Mixed"
        )
        tiles.append(
            {
                "sector": sector_name,
                "indexSymbol": index_symbol,
                "indexLevel": _r2(last),
                "changePct": _r2(chg) if chg is not None else None,
                "change5dPct": change5d,
                "status": status,
                "currency": "INR",
                "source": source,
                "liquidPeers": list(peers),
            }
        )
        desk_sectors.append(
            HeatmapSector(
                sector=sector_name,
                index_symbol=index_symbol,
                index_level=_r2(last),
                change_pct=_r2(chg) if chg is not None else None,
                status=status,
                source=source,
                liquid_peers=peers,
            )
        )

    nifty_bars = entry("^NSEI")[0]
    as_of = (
        session_day_from_bars(nifty_bars)
        or (nifty_bars[-1].time[:10] if nifty_bars else "")
    )
    payload = {
        "as_of": as_of,
        "market": "IN",
        "currency": "INR",
        "benchmarks": {
            "nifty50": bench("^NSEI", "Nifty 50"),
            "sensex": bench("^BSESN", "BSE Sensex"),
        },
        "sectors": tiles,
    }
    return IndianHeatmap(payload=payload, sectors=tuple(desk_sectors))


__all__ = [
    "OVERVIEW_RANGES",
    "IndianHeatmap",
    "SeriesLoader",
    "compute_indian_heatmap",
    "get_market_overview",
]
