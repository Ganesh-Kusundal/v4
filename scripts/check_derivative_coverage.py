#!/usr/bin/env python
"""W6A T1 — what a broker actually serves, historically, for derivatives.

Read-only: this script asks for a one-day window per contract class and prints
whether bars came back. It writes nothing, so it is safe to run against a live
account. Its purpose is to replace an assumption ("the broker must have option
history") with a measurement before anyone designs a lake around it.

Run:

    python scripts/check_derivative_coverage.py --broker dhan
    python scripts/check_derivative_coverage.py --broker upstox --day 2026-12-11

**Contract ids come from the broker's own master, never from a constructed
expiry and strike.** The first version of this script minted contracts from
``--day + 7 days``; every one came back ``InstrumentNotFoundError`` because a
guessed contract is not in the master, which reads exactly like "the venue has
no history". The listing below is ``InstrumentRegistry.instruments()`` plus a
nearest-expiry choice among the contracts the master really carries.

A contract the master does not carry prints ``not in master`` — that is a
coverage finding about the master, not an empty series.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from statistics import median

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))


def _nearest_expiry(ids: list, day: date) -> date | None:
    expiries = sorted({iid.expiry for iid in ids if iid.expiry is not None and iid.expiry >= day})
    return expiries[0] if expiries else None


def _futures(ids: list, underlying: str, day: date) -> list:
    return [
        iid
        for iid in ids
        if iid.underlying == underlying
        and iid.asset_class.value == "FUTURE"
        and iid.expiry is not None
        and iid.expiry >= day
    ]


def _options(ids: list, underlying: str, day: date) -> list:
    return [
        iid
        for iid in ids
        if iid.underlying == underlying
        and iid.asset_class.value == "OPTION"
        and iid.right == "CE"
        and iid.strike is not None
        and iid.expiry is not None
        and iid.expiry >= day
    ]


def _atm_ce(ids: list, day: date):  # noqa: ANN202 — an InstrumentId or None
    """The call at the median listed strike of the nearest expiry.

    The median of the strikes the master lists is itself a listed strike, so
    the contract is real. It approximates the money without a quote request,
    which this read-only probe does not make.
    """
    expiry = _nearest_expiry(ids, day)
    if expiry is None:
        return None
    same = [iid for iid in ids if iid.expiry == expiry]
    target = median([iid.strike for iid in same])
    return min(same, key=lambda iid: (abs(iid.strike - target), str(iid)))


#: How far ahead of ``--day`` a listed expiry may sit and still count as a
#: contract that was alive on that day. The master is live-only: an expired
#: contract is not in it, so a day older than the earliest listed expiry minus
#: this horizon cannot be probed at all, and a ``0 bars`` answer for it would be
#: a statement about the master rather than about the venue's history.
CONTRACT_HORIZON_DAYS = 100


def _contracts(broker, day: date) -> list[tuple[str, object]]:  # noqa: ANN001
    """Contracts to probe, each taken from the loaded master."""
    from tradex_brokers.common.instruments import instrument_from_id

    ids = [iid for iid in broker.registry.instruments() if iid.exchange == "NFO"]
    expiries = sorted({iid.expiry for iid in ids if iid.expiry is not None})
    print(
        f"master carries {len(ids)} NFO contracts, expiries "
        f"{expiries[0] if expiries else '-'} .. {expiries[-1] if expiries else '-'}"
    )
    if not expiries or day < expiries[0] - timedelta(days=CONTRACT_HORIZON_DAYS):
        earliest = expiries[0] if expiries else None
        print(
            f"no contract in the master covers {day}: the earliest listed NFO expiry is "
            f"{earliest}, so this day cannot be probed from a live master. Pick a day "
            f"within the listed horizon."
        )
        return []

    out: list[tuple[str, object]] = []
    for label, underlying, picker in (
        ("index future (NFO)", "NIFTY", _futures),
        ("index option CE (NFO)", "NIFTY", _options),
        ("stock future (NFO)", "RELIANCE", _futures),
        ("stock option CE (NFO)", "RELIANCE", _options),
    ):
        candidates = picker(ids, underlying, day)
        if not candidates:
            out.append((label, f"not in master: no {underlying} contract at or after {day}"))
            continue
        chosen = _nearest_expiry(candidates, day)
        if label.endswith("future (NFO)"):
            chosen_id = min(
                (iid for iid in candidates if iid.expiry == chosen), key=str
            )
        else:
            chosen_id = _atm_ce(candidates, day)
        out.append((label, instrument_from_id(chosen_id)))
    return out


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
    ap.add_argument(
        "--day",
        default=(date.today() - timedelta(days=1)).isoformat(),
        help="trading day to probe (YYYY-MM-DD); must sit inside the master's contract horizon",
    )
    ap.add_argument("--env", default=".env.local")
    args = ap.parse_args()

    from tradex_config.env import load_env_file

    load_env_file(args.env)

    from tradex_runtime.live import build_broker_from_env

    day = date.fromisoformat(args.day)
    broker = build_broker_from_env(args.broker)
    broker.connect()
    try:
        for label, instrument in _contracts(broker, day):
            if isinstance(instrument, str):
                print(f"{label:<24} {instrument}")
                continue
            print(f"{label:<24} {instrument}  ->  {_measure(broker, instrument, day)}")
    finally:
        broker.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
