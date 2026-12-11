from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from gateway_support import FakeBroker, equity, index, option
from tradex_domain.instruments import Index
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.directory import InstrumentDirectory, parse_canonical
from tradex_market_data.errors import BadRequest, InstrumentNotFound


def _directory(*brokers: FakeBroker) -> InstrumentDirectory:
    return InstrumentDirectory(
        {broker.name: BrokerRuntime(broker.name, broker) for broker in brokers}
    )


def test_index_id_resolves_to_index_not_equity():
    directory = _directory(FakeBroker("dhan"))
    resolved = directory.resolve("IDX:NIFTY")
    assert isinstance(resolved.instrument, Index)
    assert str(resolved.instrument_id) == "IDX:NIFTY"
    assert resolved.brokers == ("dhan",)


def test_resolve_accepts_asset_class_hint():
    directory = _directory(FakeBroker("dhan"))
    resolved = directory.resolve("NSE:NIFTY", asset_class="index")
    assert isinstance(resolved.instrument, Index)
    assert str(resolved.instrument_id) == "IDX:NIFTY"


def test_resolve_only_reports_brokers_that_know_the_instrument():
    dhan = FakeBroker("dhan", universe=[equity("RELIANCE")])
    upstox = FakeBroker("upstox", universe=[])
    directory = _directory(dhan, upstox)
    resolved = directory.resolve("NSE:RELIANCE")
    assert resolved.brokers == ("dhan",)


def test_search_dedupes_and_lists_brokers():
    workspace = [equity("RELIANCE"), option()]
    directory = _directory(
        FakeBroker("dhan", universe=workspace),
        FakeBroker("upstox", universe=workspace),
    )
    rows = directory.search("REL")
    assert len(rows) == 1
    assert rows[0]["instrument_id"] == "NSE:RELIANCE"
    assert rows[0]["brokers"] == ["dhan", "upstox"]


def test_nearest_expiry_uses_master():
    expiry = date.today() + timedelta(days=10)
    directory = _directory(FakeBroker("dhan", universe=[index(), option(expiry=expiry)]))
    assert directory.nearest_expiry(index()) == expiry


def test_expiries_returns_sorted_non_expired_expiries():
    today = date.today()
    past = today - timedelta(days=2)
    near = today + timedelta(days=3)
    far = today + timedelta(days=10)
    directory = _directory(
        FakeBroker(
            "dhan",
            universe=[
                index(),
                option(expiry=past),
                option(strike=25100, expiry=far),
                option(strike=25000, expiry=near),
                option(strike=25200, expiry=near),
            ],
        )
    )
    assert directory.expiries(index()) == [near, far]
    assert directory.nearest_expiry(index()) == near


def test_nearest_expiry_skips_an_exclusive_runtime():
    """An external source is skipped by this loop, not by an adapter's failure.

    The source here is available *and* answers symbol lookups with a nearer expiry of
    the same underlying — the shape a future ``YahooBroker.search`` would have. Left to
    ``BrokerRuntime.search`` swallowing an ``AttributeError``, the guard would be an
    accident of the double's adapter, and a source that cannot serve a chain would be
    choosing which chain a broker serves.
    """
    broker_expiry = date.today() + timedelta(days=30)
    source_expiry = date.today() + timedelta(days=7)

    class _ExclusiveSource(BrokerRuntime):
        exclusive = True

        def search(self, query: str) -> list:
            return [option(expiry=source_expiry)]

    directory = InstrumentDirectory(
        {
            "dhan": BrokerRuntime(
                "dhan", FakeBroker("dhan", universe=[index(), option(expiry=broker_expiry)])
            ),
            "yahoo": _ExclusiveSource("yahoo", FakeBroker("yahoo")),
        }
    )
    assert directory.nearest_expiry(index()) == broker_expiry
    # And the skip is not an unavailable-runtime accident: the source is booted,
    # known to the directory, and offers the nearer date.
    source = directory._runtimes["yahoo"]
    assert source.available and source.exclusive
    assert source.search("NIFTY") == [option(expiry=source_expiry)]


def test_lot_size_accepts_dhan_float_strings():
    directory = _directory(FakeBroker("dhan", universe=[equity("RELIANCE")]))
    directory._runtimes["dhan"].broker.registry.lot_sizes = {"NSE:RELIANCE": "500.0"}
    assert directory.lot_size("NSE:RELIANCE") == 500


def test_search_and_resolve_include_lot_size():
    workspace = [equity("RELIANCE"), option()]
    dhan = FakeBroker("dhan", universe=workspace)
    upstox = FakeBroker("upstox", universe=workspace)
    dhan.registry.lot_sizes = {"NSE:RELIANCE": 250}
    upstox.registry.lot_sizes = {"NSE:RELIANCE": 250}
    directory = _directory(dhan, upstox)

    row = directory.search("REL")[0]
    assert row["lot_size"] == 250
    assert row["lot_size_by_broker"] == {"dhan": 250, "upstox": 250}

    resolved = directory.resolve("NSE:RELIANCE")
    assert resolved.lot_sizes == {"dhan": 250, "upstox": 250}
    meta = InstrumentDirectory.instrument_meta(
        resolved.instrument, resolved.brokers, resolved.lot_sizes
    )
    assert meta["lot_size"] == 250


def test_numeric_underlying_is_rejected_as_non_canonical():
    with pytest.raises(BadRequest):
        parse_canonical("NSE:14219")


def test_provider_key_and_isin_inputs_are_rejected():
    with pytest.raises(BadRequest):
        parse_canonical("NSE_EQ|INE121A01024")
    with pytest.raises(BadRequest):
        parse_canonical("INE121A01024")


def test_malformed_derivative_id_message_is_canonical():
    directory = InstrumentDirectory({})
    with pytest.raises(InstrumentNotFound) as excinfo:
        directory.resolve("NFO:NIFTY:20261109:CE")
    assert "no strike" not in excinfo.value.message


def test_nearest_expiry_uses_ist_date(monkeypatch):
    # 2026-11-17 20:00 UTC is 2026-11-18 01:30 IST: an expiry on the 17th is past.
    class _Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 17, 20, 0, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr("tradex_market_data.directory.datetime", _Now)
    directory = _directory(
        FakeBroker("dhan", universe=[index(), option(expiry=date(2026, 11, 17))])
    )
    assert directory.nearest_expiry(index()) is None
