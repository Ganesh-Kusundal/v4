"""Volume at price for a set of bars: point of control and value area.

Pure: bars in, JSON out. The arithmetic is ``compute_volume_profile`` from the
analytics package (each bar's volume spread evenly over its range); this only
picks a bucket size and shapes the answer.
"""

from __future__ import annotations

from typing import Any

from tradex_analytics.profiles import compute_volume_profile

_STEPS = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 25, 50, 100)
BUCKETS = 40  # about this many price rows across the range
TOP = 8  # heaviest rows listed


def build_volume_profile(
    symbol: str, bars: list[dict[str, Any]], *, exchange: str = "NSE", interval: str = "5m"
) -> dict[str, Any]:
    """Profile of ``bars`` (oldest first)."""
    head = {"view": "volume_profile", "symbol": symbol, "exchange": exchange, "interval": interval}
    if not bars or not any(float(b["volume"]) for b in bars):
        return {**head, "ok": False, "error": "no_volume", "detail": "no stored volume to profile"}
    span = max(float(b["high"]) for b in bars) - min(float(b["low"]) for b in bars)
    step = next((s for s in _STEPS if s >= span / BUCKETS), _STEPS[-1])
    profile = compute_volume_profile(bars, step)
    total = profile["totalVolume"]
    last = float(bars[-1]["close"])
    heaviest = sorted(profile["buckets"], key=lambda b: -b["volume"])[:TOP]
    marks = (("VAH", "vah", "value_area"), ("POC", "poc", "poc"), ("VAL", "val", "value_area"))
    return {
        **head,
        "ok": True,
        "source": "datalake",
        "first_bar": str(bars[0]["timestamp"]),
        "last_bar": str(bars[-1]["timestamp"]),
        "last": last,
        "bucket_size": step,
        "total_volume": total,
        "poc": profile["poc"],
        "vah": profile["vah"],
        "val": profile["val"],
        "method": (
            "each bar's volume spread evenly over its high-low range; POC is the heaviest price "
            "row, the value area the rows around it holding 70% of volume"
        ),
        "levels": [
            {
                "label": label,
                "value": profile[key],
                "kind": kind,
                "distance_pct": round((profile[key] - last) / last * 100, 2) if last else None,
            }
            for label, key, kind in marks
        ],
        "heaviest_prices": [
            {
                "price": b["price"],
                "volume": round(b["volume"]),
                "share_pct": round(b["volume"] / total * 100, 2),
            }
            for b in heaviest
        ],
        "count": len(bars),
        "bars": bars,
    }
