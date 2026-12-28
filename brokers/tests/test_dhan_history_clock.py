"""Dhan's same-day history cap must compare IST-to-IST, not host-local (M5).

The sync/backfill path hands ``history`` naive IST wall-clock bounds. The
same-day cap used to take ``datetime.now()`` — the *host's* local clock — so a
UTC host clipped a 15:14 IST end down to 09:45, which Dhan then reads as IST
09:45 and the whole morning session is lost. The assertion in both tests: the
``toDate`` Dhan receives is the IST bound, never the host-local clip.
"""

from __future__ import annotations

from datetime import datetime

from support.fake_fetch import FakeFetch
from tradex_domain.instruments import Equity, Instrument
from tradex_domain.value_objects import InstrumentId
from tradex_domain.wire import InstrumentRegistry

from tradex_brokers.dhan.client import DhanApiClient


def _make_registry() -> InstrumentRegistry:
    """Same registry fixture as test_dhan_client.py (RELIANCE = 2885)."""
    reg = InstrumentRegistry()
    iid = InstrumentId.equity("NSE", "RELIANCE")
    reg.register(iid, {"key": "2885", "asset_class": "EQUITY"})
    reg.add_alias("2885", iid)
    reg.add_alias("RELIANCE", iid)
    return reg


def _make_client(responses: list[dict] | None = None) -> tuple[DhanApiClient, FakeFetch]:
    """Network-free client, mirroring test_dhan_client.py's FakeFetch seam."""
    fake = FakeFetch()
    response_list = responses or [{}]
    if len(response_list) == 1:
        fake.default(response_list[0])
    else:
        fake.ordered(response_list)
    client = DhanApiClient.from_fetch(
        fetch=fake, registry=_make_registry(), client_id="TEST123"
    )
    return client, fake


def _equity() -> Instrument:
    return Equity.of("NSE", "RELIANCE")


def test_naive_today_end_is_capped_at_ist_now(monkeypatch) -> None:
    """15:15 IST on a UTC host must stay 15:15 IST, not clip to 09:45 UTC."""
    from tradex_brokers.dhan import _marketdata

    class FrozenHostClock(datetime):
        """Host wall clock reads 09:45 local on a UTC host (the M5 scenario)."""

        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            if tz is not None:
                return datetime(2026, 7, 15, 9, 45, tzinfo=tz)
            return datetime(2026, 7, 15, 9, 45)

    monkeypatch.setattr(_marketdata, "datetime", FrozenHostClock)
    client, fake = _make_client([{"data": {}}])

    client.history(
        _equity(),
        "1m",
        datetime(2026, 7, 15, 9, 0),
        datetime(2026, 7, 15, 15, 14),
    )

    to_date = fake.last_payload("json")["toDate"]
    assert to_date >= "2026-07-15 15:14", to_date


def test_naive_future_end_still_clamps_to_ist_now(monkeypatch) -> None:
    """The cap survives the fix: an IST-future end clamps to IST now (15:15)."""
    from tradex_brokers.dhan import _marketdata

    class FrozenHostClock(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            if tz is not None:
                return datetime(2026, 7, 15, 9, 45, tzinfo=tz)
            return datetime(2026, 7, 15, 9, 45)

    monkeypatch.setattr(_marketdata, "datetime", FrozenHostClock)
    client, fake = _make_client([{"data": {}}])

    client.history(
        _equity(),
        "1m",
        datetime(2026, 7, 15, 9, 0),
        datetime(2026, 7, 15, 15, 30),
    )

    assert fake.last_payload("json")["toDate"] == "2026-07-15 15:15:00"
