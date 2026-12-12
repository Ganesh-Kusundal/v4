"""Derivative bars in the lake (W6A T2, wave 6).

The lake was equity-only because that is all anything asked of it. A derivative
contract is not a harder case for the store — it is the same ten columns — but
it is a different *key*: two contracts on RELIANCE expire on different days and
one option strike is not another, so a bar filed under ``RELIANCE`` would mix
them. The partition symbol is therefore the full ``InstrumentId`` string
(``NSE:RELIANCE:2026-01-29:2500:CE``), which is unique per contract, is already
path-safe by construction (``validate_path_symbol`` runs in
``InstrumentId.__post_init__``), and still reads back by an exact symbol.

Two invariants carry over unchanged, because they are the lake's, not this
module's:

* writes go through ``LakeWriter.upsert`` — the one write path, under the lake
  lock, with ``CONFLICT_REJECT``;
* timestamps are IST, tz-naive, session-filtered by the same mask the equity
  path uses. NSE F&O trades the same 09:15–15:30 session, so no new mask is
  invented here.

**Expired contracts are the point, not an edge case.** A backtest over an option
chain needs the contracts that expired inside its window, and they are gone from
every live master the day after expiry. Nothing in this module filters by
expiry: an expired contract is written exactly like a live one, and
``read_derivatives`` reads it back. What is *not* claimed is that any broker
serves that history — that is T1's read-only check, and its finding is recorded
in the sub-plan rather than assumed here.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pandas as pd
from tradex_domain.enums import AssetClass, Timeframe
from tradex_domain.value_objects import InstrumentId

from tradex_market_data.lake_writer import LakeWriter

#: Lake ``kind`` per asset class. Equity stays ``equity`` (the existing rows);
#: a derivative that is neither future nor option has no kind and is refused,
#: rather than being filed under a guess.
_KIND_BY_ASSET_CLASS = {
    AssetClass.FUTURE: "future",
    AssetClass.OPTION: "option",
}

_COLUMNS = [
    "symbol",
    "exchange",
    "kind",
    "timeframe",
    "timestamp",
    "open",
    "high",
    "low",
    "close",
    "volume",
]


def contract_kind(instrument_id: InstrumentId) -> str:
    """The lake ``kind`` for *instrument_id*, or ``ValueError`` if it is not one."""
    kind = _KIND_BY_ASSET_CLASS.get(instrument_id.asset_class)
    if kind is None:
        raise ValueError(
            f"{instrument_id} is {instrument_id.asset_class.value}, not a derivative: "
            "the equity path writes it"
        )
    return kind


def contract_symbol(instrument_id: InstrumentId) -> str:
    """The partition symbol for one contract: the full instrument key."""
    contract_kind(instrument_id)  # refuses a non-derivative here, not at write time
    return str(instrument_id)


def derivative_frame(
    instrument_id: InstrumentId,
    candles: Any,
    *,
    timeframe: Timeframe = Timeframe.M1,
) -> pd.DataFrame:
    """The lake frame for one contract's bars.

    *candles* is any iterable of ``Candle``. A candle whose timeframe disagrees
    with *timeframe* is an error: one file holds one timeframe, and mixing them
    would make the read path return a series that never traded.
    """
    rows = []
    for candle in candles:
        if candle.timeframe is not timeframe:
            raise ValueError(
                f"{instrument_id}: candle is {candle.timeframe}, not {timeframe}"
            )
        stamp = candle.timestamp
        rows.append(
            {
                "symbol": contract_symbol(instrument_id),
                "exchange": instrument_id.exchange,
                "kind": contract_kind(instrument_id),
                "timeframe": timeframe.value,
                "timestamp": stamp,
                "open": float(candle.ohlc.open.value),
                "high": float(candle.ohlc.high.value),
                "low": float(candle.ohlc.low.value),
                "close": float(candle.ohlc.close.value),
                "volume": float(candle.volume.value),
            }
        )
    return pd.DataFrame(rows, columns=_COLUMNS)


def write_derivatives(
    writer: LakeWriter,
    instrument_id: InstrumentId,
    candles: Any,
    *,
    timeframe: Timeframe = Timeframe.M1,
) -> int:
    """Write one contract's bars through the lake's single write path."""
    frame = derivative_frame(instrument_id, candles, timeframe=timeframe)
    if frame.empty:
        return 0
    return writer.upsert(frame)


def read_derivatives(
    store: Any,
    instrument_id: InstrumentId,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> pd.DataFrame:
    """Read one contract's stored bars, expired or live."""
    return store.read(symbols=[contract_symbol(instrument_id)], start=start, end=end)


__all__ = [
    "contract_kind",
    "contract_symbol",
    "derivative_frame",
    "read_derivatives",
    "write_derivatives",
]
