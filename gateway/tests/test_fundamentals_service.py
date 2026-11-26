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


def _service(providers, store, *, clock=None, quotes=None, **cfg_over) -> FundamentalsService:
    broker = FakeBroker("upstox")
    directory = InstrumentDirectory({broker.name: BrokerRuntime(broker.name, broker)})
    kwargs = {} if clock is None else {"clock": clock}
    if quotes is not None:
        kwargs["quotes"] = quotes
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
    out = svc.fundamentals(["NSE:RELIANCE"], derive=lambda iid: (Decimal("1234.50"), 24))[0]
    # Task 8: the block is real now — an injected derive still lands both keys,
    # whether or not a QuoteService is wired.
    assert out["derived"]["market_cap"]["value"] == str(
        (Decimal(6_770_988_900) * Decimal("1234.50")).quantize(Decimal("0.01"))
    )
    assert out["derived"]["free_float_pct"] == round(6_637_879_195 / 6_770_988_900 * 100, 2)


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


@pytest.mark.parametrize("source", [None, "auto", "bogus"])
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


def test_source_auto_merges_every_provider(tmp_path):
    """``source=auto`` is the merge case, not a provider name (design §5).

    It has to reach all enabled providers and report the merged source, or the
    default query fetches nothing on a cold store instead of a full row.
    """
    store = _store(tmp_path)  # cold, so only a provider fill can answer
    yahoo = FakeProvider(
        "yahoo",
        snaps=[
            _snap(
                source="yahoo",
                float_shares=None,
                shares_outstanding=None,
                face_value=None,
                isin=None,
            )
        ],
    )
    nse = FakeProvider(
        "nse",
        snaps=[_snap(source="nse", sector=None, industry=None)],
    )
    out = _service([yahoo, nse], store).fundamentals(["NSE:RELIANCE"], source="auto")
    assert yahoo.calls == 1
    assert nse.calls == 1
    assert out[0]["source"] == "yahoo+nse"  # the merged row, not one provider's label
    assert out[0]["fields"]["sector"] == "Energy"  # Yahoo's half of the merge
    assert out[0]["fields"]["float_shares"] == 6_637_879_195  # NSE's half
    assert out[0]["coverage"]["complete"] is True
    assert out[0]["degraded"] is False
    assert store.read(InstrumentId.equity("NSE", "RELIANCE")) is not None


def test_fields_subset_coverage(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap(sector=None, isin=None)])
    out = _service([FakeProvider()], store).fundamentals(["NSE:RELIANCE"], fields=["float_shares"])
    assert set(out[0]["fields"]) == {"float_shares"}
    assert out[0]["coverage"]["requested"] == ["float_shares"]
    assert out[0]["coverage"]["returned"] == ["float_shares"]
    # ``complete`` judges the request, not the row: the holes are in fields nobody
    # asked for, so this answer is complete and not degraded.
    assert out[0]["coverage"]["complete"] is True
    assert out[0]["degraded"] is False
    whole = _service([FakeProvider()], store).fundamentals(["NSE:RELIANCE"])[0]
    assert whole["coverage"]["complete"] is False
    assert whole["degraded"] is True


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


def test_resolve_fields_is_public_and_validates_once(tmp_path):
    """F3: the route needs the field-set check without looping over instruments.

    It is a request-level property, so it is exposed as a single-call predicate that
    raises once; a batch must be able to reject ``?fields=eps`` before its first read.
    """
    svc = _service([FakeProvider()], _store(tmp_path))
    assert svc.resolve_fields(None) == tuple(PHASE1_FIELDS)
    assert svc.resolve_fields([]) == tuple(PHASE1_FIELDS)
    assert svc.resolve_fields(["sector", "isin"]) == ("sector", "isin")
    with pytest.raises(UnsupportedField, match="unsupported field"):
        svc.resolve_fields(["sector", "eps"])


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
    """The default request asks for all six fields, so a hole is an unmet request."""
    store = _store(tmp_path)
    store.upsert([_snap(sector=None, shares_outstanding=None)])
    provider = FakeProvider(raise_on_fetch=OSError("down"))
    out = _service([provider], store).fundamentals(["NSE:RELIANCE"])[0]
    assert provider.calls == 0  # a fresh row is answered without the network
    assert out["coverage"]["returned"] == [
        "float_shares",
        "face_value",
        "industry",
        "isin",
    ]
    assert out["degraded"] is True
    assert out["coverage"]["complete"] is False


def test_provider_failure_degrades_and_falls_back_to_the_stale_row(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap(as_of=_Y_STALE)])
    provider = FakeProvider(raise_on_fetch=OSError("connection reset"))
    out = _service([provider], store).fundamentals(["NSE:RELIANCE"])
    assert provider.calls == 1
    assert out[0]["cached"] is False
    assert out[0]["as_of"] == _Y_STALE.isoformat()
    assert out[0]["degraded"] is True  # the fill the caller asked for failed
    # The aged row does carry every requested field, so ``complete`` stays true: the
    # flag answers "did you get what you asked for", and design §5's
    # degraded-with-incomplete-coverage pairing is pinned on a row that has a hole
    # (``test_degraded_fill_fallback_is_not_cached``), not on a whole one.
    assert out[0]["coverage"]["complete"] is True


def test_degraded_fill_fallback_is_not_cached(tmp_path):
    """A stale fallback must not pin the answer for the whole TTL (design §5).

    The row it reports is the one the sync script is about to replace, so replaying
    it from cache would hide a backfill until the TTL expired.
    """
    store = _store(tmp_path)
    store.upsert([_snap(as_of=_Y_STALE, sector=None)])  # aged *and* gapped
    provider = FakeProvider(raise_on_fetch=OSError("connection reset"))
    svc = _service([provider], store)
    first = svc.fundamentals(["NSE:RELIANCE"])[0]
    assert provider.calls == 1
    assert first["cached"] is False
    assert first["degraded"] is True
    assert first["coverage"]["complete"] is False  # the §5 pair, on one answer

    store.upsert([_snap()])  # a backfill lands a complete, fresh row
    second = svc.fundamentals(["NSE:RELIANCE"])[0]  # no refresh
    assert provider.calls == 1  # answered from the store, not the network
    assert second["cached"] is True
    assert second["as_of"] == _Y_FRESH.isoformat()
    assert second["fields"]["sector"] == "Energy"
    assert second["coverage"]["complete"] is True
    assert second["degraded"] is False


def test_partial_fill_coalesces_with_the_stored_row(tmp_path):
    """F2: a one-provider fill must not delete the fields the other source supplied.

    The store keeps one latest row per instrument, so persisting the Yahoo-only merge
    overwrote NSE's ``shares_outstanding``/``face_value``/``isin`` with nothing. The
    answer still reports the provider outage (``degraded``) and the fresh capture date.
    """
    store = _store(tmp_path)
    store.upsert([_snap(as_of=_Y_STALE, source="nse")])  # complete, but aged → fill runs
    yahoo = FakeProvider(
        "yahoo",
        snaps=[
            _snap(
                source="yahoo",
                as_of=_Y_FRESH,
                float_shares=6_500_000_000,
                shares_outstanding=None,
                face_value=None,
                isin=None,
            )
        ],
    )
    nse = FakeProvider("nse", raise_on_fetch=OSError("connection reset"))
    out = _service([yahoo, nse], store).fundamentals(["NSE:RELIANCE"])[0]
    assert nse.calls == 1 and yahoo.calls == 1
    assert out["fields"]["shares_outstanding"] == 6_770_988_900
    assert out["fields"]["face_value"] == "10.00"
    assert out["fields"]["isin"] == "INE002A01018"
    assert out["fields"]["float_shares"] == 6_500_000_000  # Yahoo's value, not the stored one
    assert out["coverage"]["complete"] is True
    assert out["degraded"] is True  # the coalesce does not hide the failed provider
    assert out["as_of"] == _Y_FRESH.isoformat()
    assert out["source"] == "yahoo"

    reopened = FundamentalsStore(tmp_path)  # what actually landed on disk
    row = reopened.read(InstrumentId.equity("NSE", "RELIANCE"))
    assert row.shares_outstanding == 6_770_988_900
    assert row.face_value == Decimal("10.00")
    assert row.isin == "INE002A01018"
    assert row.industry == "Integrated Oil & Gas"
    assert row.as_of == _Y_FRESH


def test_failed_fill_still_falls_back_without_coalescing_a_new_row(tmp_path):
    """``coalesce`` never manufactures a snapshot: the aged-row fallback stays as-is."""
    store = _store(tmp_path)
    store.upsert([_snap(as_of=_Y_STALE, source="nse")])
    provider = FakeProvider(raise_on_fetch=OSError("down"))
    out = _service([provider], store).fundamentals(["NSE:RELIANCE"])[0]
    assert out["as_of"] == _Y_STALE.isoformat()
    assert out["degraded"] is True
    assert out["cached"] is False


# ------------------------------------------------------------------ Task 8: LTP derivation


class FakeQuotes:
    """Stands in for :class:`~tradex_gateway.market.QuoteService`.

    Mirrors the real envelope (market.py:158-190): ``quotes`` keyed by
    ``str(instrument_id)``, each payload carrying at least ``ltp`` and ``ts``
    (epoch-ms), plus a per-id ``errors`` map.
    """

    def __init__(self, ltp, ts=1795600749000):
        self._ltp = ltp
        self._ts = ts
        self.calls = 0

    def quotes(self, ids, broker=None):
        self.calls += 1
        return {
            "quotes": {str(i): {"ltp": self._ltp, "ts": self._ts} for i in ids},
            "errors": {},
        }


class RaisingQuotes:
    """A quote source that blows up — price fetch must not 500 the read (W3)."""

    def __init__(self, exc):
        self._exc = exc

    def quotes(self, ids, broker=None):
        raise self._exc


def _service_with_quotes(tmp_path, ltp=1303.0):
    store = _store(tmp_path)
    store.upsert([_snap()])
    return _service([FakeProvider(snaps=[_snap()])], store, quotes=FakeQuotes(ltp))


def test_derives_market_cap_and_free_float(tmp_path):
    svc = _service_with_quotes(tmp_path)
    out = svc.fundamentals(["NSE:RELIANCE"], derive=svc._derive_ltp)[0]
    assert svc._quotes.calls == 1  # the numbers below came from a live quote, not a stub
    mc = out["derived"]["market_cap"]
    assert Decimal(mc["value"]) == Decimal(str(6_770_988_900 * 1303))
    assert mc["currency"] == "INR"
    assert mc["as_of_price_ts"] == 1795600749000
    assert Decimal(mc["ltp"]) == Decimal("1303")
    assert out["derived"]["free_float_pct"] == round(6_637_879_195 / 6_770_988_900 * 100, 2)


def test_market_cap_null_without_shares(tmp_path):
    svc = _service_with_quotes(tmp_path)
    svc._store.upsert([_snap(shares_outstanding=None, float_shares=500)])
    out = svc.fundamentals(["NSE:RELIANCE"], derive=svc._derive_ltp)[0]
    assert out["derived"]["market_cap"] is None
    assert out["derived"]["free_float_pct"] is None
    # A hand-upserted row can carry *zero* counts; they are placeholders, not data,
    # so free-float stays None even though market_cap computes.
    svc._store.upsert([_snap(float_shares=0)])
    out = svc.fundamentals(["NSE:RELIANCE"], derive=svc._derive_ltp)[0]
    assert out["derived"]["free_float_pct"] is None
    assert out["derived"]["market_cap"] is not None


@pytest.mark.parametrize("ltp", [0.0, float("nan")], ids=["ltp-zero", "ltp-nan"])
def test_non_positive_or_non_finite_ltp_is_treated_as_absent(tmp_path, ltp):
    """The pre-open feed answers ``ltp=0`` / NaN, which is *no price*, not a price.

    Without the guard in ``_derive_ltp``, ``_compute_derived`` multiplies it into the
    share count and confidently renders ``market_cap`` of ``"0.00"`` (or ``"NaN"``,
    which ``quantize`` passes straight through) before the market has printed a single
    trade. Nulls instead, and the fundamentals read itself still answers — the same
    degradation shape as a failed quote fetch.
    """
    svc = _service_with_quotes(tmp_path, ltp=ltp)
    out = svc.fundamentals(["NSE:RELIANCE"], derive=svc._derive_ltp)[0]
    assert svc._quotes.calls == 1  # the null is the guard's doing, not an unqueried feed
    assert out["derived"] == {"market_cap": None, "free_float_pct": None}
    assert out["fields"]["sector"] == "Energy"


def test_quote_failure_degrades_derived_not_the_read(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap()])
    # RuntimeError is a caller bug in the fundamentals path, but a price feed that
    # throws must still not take the reference-data read down with it; GatewayError
    # (here InstrumentNotFound) is QuoteService's own failure family (market.py:164).
    for exc in (RuntimeError("boom"), InstrumentNotFound("no quote")):
        svc = _service([FakeProvider()], store, quotes=RaisingQuotes(exc))
        out = svc.fundamentals(["NSE:RELIANCE"], derive=svc._derive_ltp)[0]
        assert out["derived"] == {"market_cap": None, "free_float_pct": None}
        assert out["fields"]["sector"] == "Energy"  # the fundamentals answer is intact
    # an unwired quote source takes the same null path, not an AttributeError
    bare = _service([FakeProvider()], store)
    out = bare.fundamentals(["NSE:RELIANCE"], derive=bare._derive_ltp)[0]
    assert out["derived"] == {"market_cap": None, "free_float_pct": None}


def test_cached_base_payload_keeps_derived_fresh(tmp_path):
    """W6: market_cap must not be pinned behind the TTL entry.

    The base payload follows the store-first/cache rules as before, but the
    derivation rides on the live quote per request, so a moved LTP shows up even
    on an answer the earlier request already served.
    """
    svc = _service_with_quotes(tmp_path)
    first = svc.fundamentals(["NSE:RELIANCE"], derive=svc._derive_ltp)[0]
    assert Decimal(first["derived"]["market_cap"]["value"]) == Decimal(str(6_770_988_900 * 1303))
    svc._quotes._ltp = 1400.0
    second = svc.fundamentals(["NSE:RELIANCE"], derive=svc._derive_ltp)[0]
    assert second["cached"] is True  # the base answer is still the cached/store one
    assert second["fields"] == first["fields"]
    assert Decimal(second["derived"]["market_cap"]["value"]) == Decimal(str(6_770_988_900 * 1400))
    assert second["derived"]["market_cap"]["as_of_price_ts"] == 1795600749000
    # a plain read next to it never sees a derived block
    assert "derived" not in svc.fundamentals(["NSE:RELIANCE"])[0]
