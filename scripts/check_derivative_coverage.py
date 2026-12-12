#!/usr/bin/env python
"""W6A T1 — what a broker actually serves, historically, for derivatives.

Read-only: this script asks for a one-day window per contract class and prints
whether bars came back. It writes nothing, so it is safe to run against a live
account. Its purpose is to replace an assumption ("the broker must have option
history") with a measurement before anyone designs a lake around it.

Run:

    python scripts/check_derivative_coverage.py --broker dhan
    python scripts/check_derivative_coverage.py --broker upstox --day 2026-06-25

A contract that the broker cannot resolve (wrong or absent security id) prints
``unresolved`` — that is a resolution finding, not an empty series, and the two
are the mistake that cost weeks on the equity side.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))


def _contracts(day: date) -> list[tuple[str, object]]:
    from tradex_domain.enums import ExchangeId
    from tradex_domain.instruments import Future, Option

    expiry = day + timedelta(days=7)
    return [
        ("index future (NFO)", Future.of(ExchangeId.NFO.value, "NIFTY", expiry)),
        (
            "index option 25000 CE (NFO)",
            Option.of(ExchangeId.NFO.value, "NIFTY", expiry, 25000, "CE"),
        ),
        (
            "stock future (NFO)",
            Future.of(ExchangeId.NFO.value, "RELIANCE", expiry),
        ),
        (
            "stock option 1400 CE (NFO)",
            Option.of(ExchangeId.NFO.value, "RELIANCE", expiry, 1400, "CE"),
        ),
    ]


def _measure(broker, instrument, day: date) -> str:  # noqa: ANN001
    from tradex_domain import Timeframe

    start = datetime.combine(day, time(9, 15))
    end = datetime.combine(day, time(15, 30))
    try:
        series = broker.history(instrument, Timeframe.M1, start, end)
    except Exception as exc:  # noqa: BLE001 — the finding is the message
        return f"error: {type(exc).__name__}: {exc}"
    candles = getattr(series, "candles", None)
    if candles is None:
        return "no series"
    return f"{len(candles)} bars"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--broker", default="dhan", choices=["dhan", "upstox"])
    ap.add_argument("--day", default="2026-06-25", help="trading day to probe (YYYY-MM-DD)")
    ap.add_argument("--env", default=".env.local")
    args = ap.parse_args()

    from tradex_config.env import load_env_file

    load_env_file(args.env)

    from tradex_runtime.live import build_broker_from_env

    day = date.fromisoformat(args.day)
    broker = build_broker_from_env(args.broker)
    broker.connect()
    try:
        for label, instrument in _contracts(day):
            print(f"{label:<28} {instrument}  ->  {_measure(broker, instrument, day)}")
    finally:
        broker.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
