"""How far each stock moved between two times of one session, from stored 1-minute bars.

Pure: bars in, JSON out. A price "at" a time is the close of the last bar at
or before it, so a minute with no trade does not blank the row; the bar used
is named beside the price. A stock with no bar by the start time is listed
as missing, never estimated.
"""

from __future__ import annotations

import re
from typing import Any

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def build_window_moves(
    bars_by_symbol: dict[str, list[dict[str, Any]]],
    start_time: str,
    end_time: str,
    *,
    session_date: str | None = None,
) -> dict[str, Any]:
    """Rank symbols by % change between ``start_time`` and ``end_time`` (HH:MM, IST)."""
    for label, value in (("start_time", start_time), ("end_time", end_time)):
        if not _HHMM.match(value):
            raise ValueError(f"invalid {label}: {value!r} (use HH:MM)")
    if start_time >= end_time:
        raise ValueError("invalid window: start_time must be before end_time")

    stamps = {
        s: [(str(b["timestamp"])[:16].replace(" ", "T"), b) for b in bars]
        for s, bars in bars_by_symbol.items()
    }
    days = sorted({t[:10] for rows in stamps.values() for t, _ in rows})
    day = session_date or (days[-1] if days else None)
    head = {"view": "window_moves", "date": day, "start_time": start_time, "end_time": end_time}
    if day not in days:
        return {
            **head,
            "ok": False,
            "error": "no_session_bars",
            "detail": "no stored 1-minute bars" + (f" on {day}" if day else ""),
            "last_session": days[-1] if days else None,
        }

    rows: list[dict[str, Any]] = []
    missing: list[dict[str, str]] = []
    for symbol, pairs in stamps.items():
        session = sorted(((t[11:], b) for t, b in pairs if t[:10] == day), key=lambda p: p[0])
        first = [p for p in session if p[0] <= start_time]
        inside = [p for p in session if start_time < p[0] <= end_time]
        if not first:
            missing.append({"symbol": symbol, "reason": f"no bar at or before {start_time}"})
            continue
        start_at, start_bar = first[-1]
        end_at, end_bar = inside[-1] if inside else first[-1]
        start_px, end_px = float(start_bar["close"]), float(end_bar["close"])
        rows.append(
            {
                "symbol": symbol,
                "start_px": start_px,
                "end_px": end_px,
                "pct_change": round((end_px - start_px) / start_px * 100, 2) if start_px else None,
                "high": max((float(b["high"]) for _, b in inside), default=start_px),
                "low": min((float(b["low"]) for _, b in inside), default=start_px),
                "volume": sum(float(b["volume"]) for _, b in inside),
                "start_bar": start_at,
                "end_bar": end_at,
            }
        )
    rows.sort(key=lambda r: (r["pct_change"] is None, -(r["pct_change"] or 0.0)))
    return {**head, "ok": True, "source": "datalake", "missing": missing, "rows": rows}
