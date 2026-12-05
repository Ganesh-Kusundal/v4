"""Task 20 item 13: one dirty master row must not abort the whole load.

The Dhan parser did not skip empty symbols (Upstox did), and
``build_instrument_from_row``'s equity fallback propagated
``ValueError`` through the unguarded list comprehensions in
``instrument_loader.load_instruments`` and ``BaseBroker.load_instruments``
— a single empty/traversal row aborted the entire instrument master.
Non-strict paths skip+log the row; strict paths raise.
"""

from __future__ import annotations

import pytest
from tradex_domain import SDKError
from tradex_domain.capabilities import BrokerCapabilities

import tradex_brokers.common.instrument_loader as loader_mod
from tradex_brokers.common.base import BaseBroker
from tradex_brokers.common.instrument_loader import (
    load_instruments,
    parse_dhan_master,
    parse_upstox_master,
)

CSV_HEADER = (
    "SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SERIES,SEM_TRADING_SYMBOL,"
    "SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME"
)
CSV_BODY = "\n".join(
    [
        CSV_HEADER,
        "NSE,E,EQ,RELIANCE,1333,EQUITY",
        "NSE,E,EQ,,9999,",  # empty trading symbol and instrument name
        "NSE,E,EQ,../EVIL,8888,EQUITY",  # traversal symbol
    ]
)


def _no_min_rows(monkeypatch) -> None:
    monkeypatch.setattr(loader_mod, "MIN_MASTER_ROWS", 0)


def test_dhan_parser_skips_dirty_rows_non_strict() -> None:
    rows = parse_dhan_master(CSV_BODY.encode(), strict=False)
    assert [r["symbol"] for r in rows] == ["RELIANCE"]


def test_dhan_parser_raises_on_dirty_row_strict(monkeypatch) -> None:
    _no_min_rows(monkeypatch)
    with pytest.raises(SDKError, match="invalid symbol"):
        parse_dhan_master(CSV_BODY.encode(), strict=True)


def _upstox_rows() -> bytes:
    import gzip
    import json

    rows = [
        {
            "segment": "NSE_EQ", "trading_symbol": "RELIANCE",
            "instrument_key": "NSE_EQ|INE002A01018", "exchange": "NSE",
        },
        {
            "segment": "NSE_EQ", "trading_symbol": "",
            "instrument_key": "NSE_EQ|X", "exchange": "NSE",
        },
        {
            "segment": "NSE_EQ", "trading_symbol": "../EVIL",
            "instrument_key": "NSE_EQ|Y", "exchange": "NSE",
        },
    ]
    return gzip.compress(json.dumps(rows).encode())


def test_upstox_parser_skips_dirty_rows_non_strict() -> None:
    rows = parse_upstox_master(_upstox_rows(), strict=False)
    assert [r["symbol"] for r in rows] == ["RELIANCE"]


def test_upstox_parser_raises_on_dirty_row_strict(monkeypatch) -> None:
    _no_min_rows(monkeypatch)
    with pytest.raises(SDKError, match="invalid symbol"):
        parse_upstox_master(_upstox_rows(), strict=True)


def test_load_instruments_skips_dirty_rows_non_strict() -> None:
    def fetch(method, url, **kwargs):
        return 200, CSV_BODY.encode()

    instruments = load_instruments(fetch, "dhan", strict=False)
    assert [i.symbol for i in instruments] == ["RELIANCE"]


def test_load_instruments_raises_on_dirty_row_strict(monkeypatch) -> None:
    _no_min_rows(monkeypatch)

    def fetch(method, url, **kwargs):
        return 200, CSV_BODY.encode()

    with pytest.raises((SDKError, ValueError)):
        load_instruments(fetch, "dhan", strict=True)


def test_base_broker_load_instruments_skips_dirty_rows() -> None:
    broker = BaseBroker(capabilities=BrokerCapabilities())
    broker.load_instruments(
        [
            {"exchange": "NSE", "symbol": "RELIANCE", "key": "NSE:1333", "asset_class": "EQUITY"},
            {"exchange": "NSE", "symbol": "", "key": "NSE:9999", "asset_class": "EQUITY"},
            {"exchange": "NSE", "symbol": "../EVIL", "key": "NSE:8888", "asset_class": "EQUITY"},
        ]
    )
    assert [i.symbol for i in broker._loaded_instruments] == ["RELIANCE"]  # noqa: SLF001
