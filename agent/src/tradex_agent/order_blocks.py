"""Order blocks: the last opposite candle before a move that broke a prior swing.

Pure: bars in, JSON out. A bullish block is the last down candle before price
closed above an earlier swing high; a bearish block is the last up candle
before price closed below an earlier swing low. The zone is that candle's
high and low. A zone price later closed through is dropped; one price has
traded back into is marked tested. Swings use the same rule as price_levels.
"""

from __future__ import annotations

from typing import Any

from tradex_agent.price_levels import SWING, _turns

PER_KIND = 3  # most recent zones kept on each side


def build_order_blocks(
    symbol: str, bars: list[dict[str, Any]], *, exchange: str = "NSE", interval: str = "5m"
) -> dict[str, Any]:
    """Unbroken order blocks in ``bars`` (oldest first), most recent first."""
    head = {"view": "order_blocks", "symbol": symbol, "exchange": exchange, "interval": interval}
    n = len(bars)
    if n < 2 * SWING + 2:
        return {
            **head,
            "ok": False,
            "error": "not_enough_bars",
            "detail": f"{n} stored bars; {2 * SWING + 2} are needed to find a swing and its break",
        }
    o = [float(b["open"]) for b in bars]
    h = [float(b["high"]) for b in bars]
    lo = [float(b["low"]) for b in bars]
    c = [float(b["close"]) for b in bars]
    stamps = [str(b["timestamp"]) for b in bars]
    last = c[-1]

    found: dict[tuple[str, int], dict[str, Any]] = {}
    for bullish, turns in ((True, _turns(h, top=True)), (False, _turns(lo, top=False))):
        kind = "bullish" if bullish else "bearish"
        for swing in turns:
            level = h[swing] if bullish else lo[swing]
            beyond = (i for i in range(swing + 1, n) if (c[i] > level if bullish else c[i] < level))
            brk = next(beyond, None)
            if brk is None:
                continue
            against = (
                j
                for j in range(brk - 1, swing - 1, -1)
                if (c[j] < o[j] if bullish else c[j] > o[j])
            )
            block = next(against, None)
            if block is None or (kind, block) in found:
                continue
            top, bottom = h[block], lo[block]
            after = range(brk + 1, n)
            if any(c[i] < bottom if bullish else c[i] > top for i in after):
                continue  # closed through: no longer a zone
            tested = any(lo[i] <= top if bullish else h[i] >= bottom for i in after)
            mid = (top + bottom) / 2
            found[(kind, block)] = {
                "label": "",
                "kind": kind,
                "top": top,
                "bottom": bottom,
                "formed": stamps[block],
                "confirmed": stamps[brk],
                "broke_level": level,
                "status": "tested" if tested else "untested",
                "distance_pct": round((mid - last) / last * 100, 2) if last else None,
            }

    zones: list[dict[str, Any]] = []
    for kind, name in (("bullish", "Bull OB"), ("bearish", "Bear OB")):
        recent = sorted(found.values(), key=lambda z: z["formed"], reverse=True)
        side = [z for z in recent if z["kind"] == kind][:PER_KIND]
        for number, zone in enumerate(side, 1):
            zone["label"] = f"{name} {number}"
        zones.extend(side)
    return {
        **head,
        "ok": True,
        "source": "datalake",
        "first_bar": stamps[0],
        "last_bar": stamps[-1],
        "last": last,
        "method": (
            "last opposite candle before a close beyond a prior swing "
            f"(a high or low that beats the {SWING} bars on each side); zones closed through are "
            "dropped; number 1 is the most recent"
        ),
        "zones": zones,
        "count": n,
        "bars": bars,
    }
