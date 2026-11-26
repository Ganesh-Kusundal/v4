"""FundamentalsService: store-first read, provider fill, merge, degradation.

Rulings applied to the plan's draft tests: the service always returns
``list[dict]`` (one payload per input instrument, input order) — routes add the
envelope in Task 9; a provider being *down* is an OSError/timeout (R6), the only
family the service swallows.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from gateway_support import FakeBroker, FakeClock
from tradex_domain.fundamentals import PHASE1_FIELDS, FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId
from tradex_gateway.brokers import BrokerRuntime
from tradex_gateway.config import FundamentalsConfig
from tradex_gateway.directory import InstrumentDirectory
from tradex_gateway.errors import (
    BadRequest,
    FundamentalsUnavailable,
    InstrumentNotFound,
    UnsupportedField,
)
from tradex_gateway.fundamentals import FundamentalsService
from tradex_market_data.fundamentals.store import FundamentalsStore

_Y_FRESH = date.today() - timedelta(days=1)  # inside the default 7-day stale window
_Y_STALE = date.today() - timedelta(days=30)  # outside it, so the provider is asked


class FakeProvider:
    def __init__(self, name="yahoo", snaps=(), raise_on_fetch=None):
        self.name = name
        self._snaps = list(snaps)
        self._raise = raise_on_fetch
        self.calls = 0

    def supports(self, capability: str) -> bool:
        return True

    def fetch(self, ids):
        self.calls += 1
        if self._raise is not None:
            raise self._raise
        want = {str(i) for i in ids}
        return [s for s in self._snaps if str(s.instrument_id) in want]


def _store(tmp_path) -> FundamentalsStore:
    return FundamentalsStore(tmp_path)


def _service(providers, store, *, clock=None, **cfg_over) -> FundamentalsService:
    broker = FakeBroker("upstox")
    directory = InstrumentDirectory({broker.name: BrokerRuntime(broker.name, broker)})
    kwargs = {} if clock is None else {"clock": clock}
    return FundamentalsService(
        directory, store, providers, FundamentalsConfig(**cfg_over), **kwargs
    )


def _snap(symbol="RELIANCE", as_of=_Y_FRESH, source="yahoo+nse", **kw):
    d = dict(
        float_shares=6_637_879_195,
        shares_outstanding=6_770_988_900,
        face_value=Decimal("10.00"),
        sector="Energy",
        industry="Integrated Oil & Gas",
        isin="INE002A01018",
    )
    d.update(kw)
    return FundamentalsSnapshot(InstrumentId.equity("NSE", symbol), as_of, source, **d)


def test_store_first_hit_is_cached(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap()])
    provider = FakeProvider()
    svc = _service([provider], store)
    out = svc.fundamentals(["NSE:RELIANCE"])
    assert out[0]["fields"]["float_shares"] == 6_637_879_195
    assert out[0]["cached"] is True
    assert provider.calls == 0  # a fresh store row must not reach the network


def test_provider_fetch_on_miss_then_persisted(tmp_path):
    store = _store(tmp_path)
    provider = FakeProvider(snaps=[_snap()])
    svc = _service([provider], store)
    out = svc.fundamentals(["NSE:RELIANCE"])
    assert out[0]["cached"] is False
    assert out[0]["source"] == "yahoo+nse"
    assert provider.calls == 1
    assert store.read(InstrumentId.equity("NSE", "RELIANCE")) is not None
    # the fill was persisted, so the next call is answered without touching the provider
    assert svc.fundamentals(["NSE:RELIANCE"])[0]["cached"] is True
    assert provider.calls == 1


def test_returns_one_payload_per_instrument_in_input_order(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap(), _snap(symbol="TCS", sector="IT")])
    svc = _service([FakeProvider()], store)
    out = svc.fundamentals(["NSE:TCS", "NSE:RELIANCE"])
    assert isinstance(out, list)  # never a single dict, never an {"items": ...} envelope
    assert [payload["instrument"] for payload in out] == ["NSE:TCS", "NSE:RELIANCE"]
    assert all(isinstance(payload, dict) for payload in out)


def test_refresh_bypasses_cache_read_but_populates(tmp_path):
    store = _store(tmp_path)
    provider = FakeProvider(snaps=[_snap()])
    svc = _service([provider], store)
    assert svc.fundamentals(["NSE:RELIANCE"])[0]["cached"] is False
    assert svc.fundamentals(["NSE:RELIANCE"])[0]["cached"] is True
    assert provider.calls == 1
    assert svc.fundamentals(["NSE:RELIANCE"], refresh=True)[0]["cached"] is False
    assert provider.calls == 2
    # the refresh populated the cache the plain read uses
    assert svc.fundamentals(["NSE:RELIANCE"])[0]["cached"] is True
    assert provider.calls == 2


def test_cache_entry_expires_after_ttl(tmp_path):
    store = _store(tmp_path)
    provider = FakeProvider(snaps=[_snap()])
    clock = FakeClock(1000.0)
    svc = _service([provider], store, clock=clock, cache_ttl_seconds=60.0)
    assert svc.fundamentals(["NSE:RELIANCE"])[0]["cached"] is False
    assert svc.fundamentals(["NSE:RELIANCE"])[0]["cached"] is True
    store.upsert([_snap(sector="Information Technology")])  # a newer capture lands
    clock.advance(61.0)
    out = svc.fundamentals(["NSE:RELIANCE"])[0]
    assert out["cached"] is True  # the TTL expired, so this is a store read, not a fill
    assert out["fields"]["sector"] == "Information Technology"
    assert provider.calls == 1


def test_derived_key_only_when_derive_supplied(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap()])
    svc = _service([FakeProvider()], store)
    assert "derived" not in svc.fundamentals(["NSE:RELIANCE"])[0]
    out = svc.fundamentals(["NSE:RELIANCE"], derive=lambda iid: (Decimal("1234.50"), 24))
    assert out[0]["derived"] == {}  # Task 8 fills this in


def test_unknown_instrument_is_404(tmp_path):
    svc = _service([FakeProvider(snaps=[])], _store(tmp_path))
    with pytest.raises(InstrumentNotFound):
        svc.fundamentals(["NSE:NOSUCH"])


def test_malformed_instrument_is_bad_request(tmp_path):
    svc = _service([FakeProvider()], _store(tmp_path))
    with pytest.raises(BadRequest, match="invalid instrument: garbage"):
        svc.fundamentals(["garbage"])


def test_directory_not_found_keeps_the_requested_token(tmp_path):
    dead = BrokerRuntime("upstox", None, error="boot failed")
    directory = InstrumentDirectory({"upstox": dead})
    svc = FundamentalsService(directory, _store(tmp_path), [FakeProvider()], FundamentalsConfig())
    with pytest.raises(InstrumentNotFound, match="unknown instrument: NSE:TCS"):
        svc.fundamentals(["NSE:TCS"])


@pytest.mark.parametrize("source", [None, "bogus"])
def test_no_provider_data_and_no_store_entry_is_unavailable(tmp_path, source):
    svc = _service([], _store(tmp_path))
    with pytest.raises(FundamentalsUnavailable, match="no fundamentals provider enabled"):
        svc.fundamentals(["NSE:RELIANCE"], source=source)


def test_unknown_source_still_serves_a_fresh_store_entry(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap()])
    out = _service([FakeProvider(name="yahoo")], store).fundamentals(
        ["NSE:RELIANCE"], source="bogus"
    )
    assert out[0]["cached"] is True
    assert out[0]["fields"]["sector"] == "Energy"


def test_source_selects_only_that_provider(tmp_path):
    yahoo = FakeProvider("yahoo", snaps=[_snap(source="yahoo")])
    nse = FakeProvider("nse", snaps=[_snap(source="nse")])
    svc = _service([yahoo, nse], _store(tmp_path))
    out = svc.fundamentals(["NSE:RELIANCE"], source="nse")
    assert nse.calls == 1
    assert yahoo.calls == 0
    assert out[0]["source"] == "nse"


def test_fields_subset_coverage(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap()])
    out = _service([FakeProvider()], store).fundamentals(["NSE:RELIANCE"], fields=["float_shares"])
    assert set(out[0]["fields"]) == {"float_shares"}
    assert out[0]["coverage"]["requested"] == ["float_shares"]
    assert out[0]["coverage"]["returned"] == ["float_shares"]
    assert out[0]["coverage"]["complete"] is True


def test_full_read_requests_every_phase1_field(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap()])
    out = _service([FakeProvider()], store).fundamentals(["NSE:RELIANCE"])
    assert out[0]["coverage"]["requested"] == list(PHASE1_FIELDS)
    assert out[0]["degraded"] is False
    assert out[0]["coverage"]["complete"] is True


def test_unsupported_field_is_rejected(tmp_path):
    svc = _service([FakeProvider()], _store(tmp_path))
    with pytest.raises(UnsupportedField, match="unsupported field"):
        svc.fundamentals(["NSE:RELIANCE"], fields=["market_cap"])


@pytest.mark.parametrize(
    "instruments",
    [[], [f"NSE:S{index}" for index in range(101)]],
    ids=["empty", "over-batch-max"],
)
def test_bad_instrument_count_is_bad_request(tmp_path, instruments):
    svc = _service([FakeProvider()], _store(tmp_path))
    with pytest.raises(BadRequest):
        svc.fundamentals(instruments)


def test_degraded_when_store_row_has_gaps(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap(sector=None, shares_outstanding=None)])
    out = _service([FakeProvider(raise_on_fetch=OSError("down"))], store).fundamentals(
        ["NSE:RELIANCE"]
    )
    assert out[0]["degraded"] is True
    assert out[0]["coverage"]["complete"] is False


def test_provider_failure_degrades_and_falls_back_to_the_stale_row(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap(as_of=_Y_STALE)])
    provider = FakeProvider(raise_on_fetch=OSError("connection reset"))
    out = _service([provider], store).fundamentals(["NSE:RELIANCE"])
    assert provider.calls == 1
    assert out[0]["cached"] is False
    assert out[0]["as_of"] == _Y_STALE.isoformat()
    assert out[0]["coverage"]["complete"] is True  # every field came from the store
    assert out[0]["degraded"] is True  # ... but the fill the caller asked for failed
