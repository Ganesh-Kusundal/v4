"""Support and resistance from the bars themselves: where price turned, and how often.

Pure: bars in, JSON out. A turn is a bar whose high (or low) is the extreme of
the ``SWING`` bars on each side. Turns closer together than one average bar
range are one level, and ``touches`` counts them. A level above the last close
is resistance, one below it is support. Nothing is projected or fitted.
"""

from __future__ import annotations

from typing import Any

SWING = 3  # bars on each side that a turn must beat
PER_SIDE = 3  # levels kept above and below the last close


def _turns(values: list[float], *, top: bool) -> list[int]:
    pick = max if top else min
    out = []
    for i in range(SWING, len(values) - SWING):
        window = values[i - SWING : i + SWING + 1]
        # The first bar at the extreme is the turn, so a flat top counts once.
        if values[i] == pick(window) and window.index(values[i]) == SWING:
            out.append(i)
    return out


def build_price_levels(
    symbol: str,
    bars: list[dict[str, Any]],
    *,
    exchange: str = "NSE",
    interval: str = "5m",
    prev_session: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Levels for ``bars`` (oldest first). ``prev_session`` adds its high, low and close."""
    head = {"view": "price_levels", "symbol": symbol, "exchange": exchange, "interval": interval}
    if len(bars) < 2 * SWING + 1:
        return {
            **head,
            "ok": False,
            "error": "not_enough_bars",
            "detail": f"{len(bars)} stored bars; {2 * SWING + 1} are needed to find a turn",
        }
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]
    stamps = [str(b["timestamp"]) for b in bars]
    last = float(bars[-1]["close"])
    tolerance = sum(h - lo for h, lo in zip(highs, lows, strict=True)) / len(bars)

    top, bottom = highs.index(max(highs)), lows.index(min(lows))
    points = sorted(
        {(highs[i], stamps[i]) for i in [*_turns(highs, top=True), top]}
        | {(lows[i], stamps[i]) for i in [*_turns(lows, top=False), bottom]}
    )
    groups: list[list[tuple[float, str]]] = []
    for point in points:
        if groups and point[0] - groups[-1][0][0] <= tolerance:
            groups[-1].append(point)
        else:
            groups.append([point])

    levels = []
    for group in groups:
        value = round(sum(p for p, _ in group) / len(group), 2)
        levels.append(
            {
                "label": "",
                "value": value,
                "kind": "resistance" if value > last else "support",
                "touches": len(group),
                "last_touch": max(t for _, t in group),
                "distance_pct": round((value - last) / last * 100, 2) if last else None,
            }
        )

    kept = []
    for kind, prefix in (("resistance", "R"), ("support", "S")):
        # The nearest ones: on a trending day the most-tested levels are far behind price.
        side = sorted(
            (lv for lv in levels if lv["kind"] == kind), key=lambda lv: abs(lv["value"] - last)
        )[:PER_SIDE]
        for n, lv in enumerate(side, 1):
            lv["label"] = f"{prefix}{n}"
        kept.extend(side)

    for name, key in (("Prev high", "high"), ("Prev low", "low"), ("Prev close", "close")):
        value = (prev_session or {}).get(key)
        if value:
            kept.append(
                {
                    "label": name,
                    "value": round(float(value), 2),
                    "kind": "resistance" if value > last else "support",
                    "touches": None,
                    "last_touch": None,
                    "distance_pct": round((value - last) / last * 100, 2) if last else None,
                }
            )
    kept.sort(key=lambda lv: -lv["value"])
    return {
        **head,
        "ok": True,
        "source": "datalake",
        "first_bar": stamps[0],
        "last_bar": stamps[-1],
        "last": last,
        "method": (
            f"turning points: a high or low that beats the {SWING} bars on each side; "
            f"turns within {tolerance:.2f} (one average bar range) are one level"
        ),
        "levels": kept,
        "count": len(bars),
        "bars": bars,
    }
