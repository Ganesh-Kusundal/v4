#!/usr/bin/env python
"""Percent of the session each instrument spent at each order book depth.

    python scripts/depth_presence.py TAPE.ndjson.gz --day YYYY-MM-DD ID [ID ...]

A tick's level count is the longer side of its book; a tick without ``depth``
counts as 0 levels, because the app had no book at that moment. That book is
credited until the same instrument's next tick, at most 10 s, inside 09:15-15:30
IST only. Ticks outside the session and time after the last tick are not counted.
The percentages are of the credited time, not of the session, so read them with
the credited figure printed beside each id: a feed that stops still shows 100%.
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from collections.abc import Collection, Iterable, Iterator
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
CAP_MS = 10_000
SESSION_S = 22_500  # 09:15 to 15:30


def presence(
    lines: Iterable[bytes], ids: Collection[str], day: date
) -> dict[str, dict[int, float]]:
    """Return ``{instrument: {levels: percent of its credited time}}``."""
    return {i: _shares(spent_at) for i, spent_at in _credit(lines, ids, day).items()}


def _shares(spent_at: dict[int, int]) -> dict[int, float]:
    return {levels: 100 * ms / sum(spent_at.values()) for levels, ms in spent_at.items()}


def _credit(lines: Iterable[bytes], ids: Collection[str], day: date) -> dict[str, dict[int, int]]:
    """Return ``{instrument: {levels: credited milliseconds}}``."""
    open_ms, close_ms = (
        int(datetime.combine(day, t, IST).timestamp() * 1000) for t in (time(9, 15), time(15, 30))
    )
    wanted = [f'"instrumentId":"{i}"'.encode() for i in ids]
    credited: dict[str, dict[int, int]] = {i: {} for i in ids}
    last: dict[str, tuple[int, int]] = {}
    for line in lines:
        # Bytes check first: parsing every line of a full-day tape is too slow.
        if b'"k":"tick"' not in line or not any(w in line for w in wanted):
            continue
        record = json.loads(line)
        tick, now = record["tick"], record["t"]
        instrument = tick["instrumentId"]
        if instrument in last:
            since, levels = last.pop(instrument)
            spent = max(0, min(now, since + CAP_MS, close_ms) - since)
            if spent:
                credited[instrument][levels] = credited[instrument].get(levels, 0) + spent
        if open_ms <= now < close_ms:
            book = tick.get("depth") or {}
            last[instrument] = (now, max(len(book.get("buy", ())), len(book.get("sell", ()))))
    return credited


def _lines(tape: Path) -> Iterator[bytes]:
    """Complete lines of a gzip tape, which ends early while it is still being recorded."""
    with gzip.open(tape, "rb") as f:
        try:
            for line in f:
                if line.endswith(b"\n"):
                    yield line
        except EOFError:
            print(f"{tape.name}: gzip ends early, using what was read", file=sys.stderr)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tape", type=Path)
    parser.add_argument("--day", type=date.fromisoformat, required=True)
    parser.add_argument("ids", nargs="+", metavar="ID")
    args = parser.parse_args(argv)
    for instrument, spent_at in _credit(_lines(args.tape), args.ids, args.day).items():
        seconds = sum(spent_at.values()) / 1000
        print(
            f"{instrument}  credited {seconds:.0f} s of {SESSION_S} s "
            f"({100 * seconds / SESSION_S:.1f}%)"
        )
        for levels, percent in sorted(_shares(spent_at).items(), reverse=True):
            print(f"  {levels:>3} levels  {percent:5.1f}%")


if __name__ == "__main__":
    main()
