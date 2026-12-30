"""Fixture-driven broker contract suite (W1D T3).

One suite parametrized over the three adapters, driven by recorded bodies in
``fixtures/recorded_cases.json`` replayed through the real clients
(``from_fetch`` + ``FakeFetch``) or the real stream backends. Cases:

* T1 — subscribing without a bound socket backend raises
  ``StreamBackendMissing`` (a ``BrokerUnavailableError``) on every adapter,
  paper included; it never returns a silent sentinel/``None``.
* T8 — ``BaseBroker.limits`` is per-broker shaped and own-valued.
* order lifecycle — recorded submit accepted on dhan/upstox; paper rests.
* rejection mapping — venue 400 and paper's margin gate both reject loudly.
* partial fill — recorded filled quantities survive the row mappers; paper
  partially fills against a seeded book and rests the remainder.
* token expiry + one replay — a 401 mints exactly once via the rejected-token
  path and the request replays (dhan recorded fixture).
* rate-limit response — a 429 surfaces as ``RateLimitError``.
* T6 — history failures trip only the historical breaker, never orders.
* T7 — market **and** depth sockets handle server disconnect frames by
  closing + scheduling reconnect; reconnect replays the live wire set.
  Dhan unsubscribe stays ledger-only: the repo carries no venue evidence of
  an unsubscribe RequestCode, so no frame is invented (BLOCKED, see report).

The fourth pre-existing suite, ``trading/tests/contracts/
test_adapter_protocol.py``, is INT-owned and folded by INT, not here.
"""

from __future__ import annotations

import json
import struct
from datetime import datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from support.fake_fetch import FakeFetch
from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
from tradex_domain.errors import (
    BrokerUnavailableError,
    RateLimitError,
)
from tradex_domain.execution import OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import InstrumentId, Price, Quantity
from tradex_domain.wire import InstrumentRegistry

from tradex_brokers.common.streaming import StreamBackendMissing
from tradex_brokers.dhan.adapter import DhanBroker
from tradex_brokers.dhan.ws_streams import DhanDepthStreamBackend, DhanMarketDataStreamBackend
from tradex_brokers.paper.adapter import PaperBroker
from tradex_brokers.upstox.adapter import UpstoxBroker
from tradex_brokers.upstox.ws_streams import UpstoxMarketDataStreamBackend

FIXTURES = Path(__file__).parent / "fixtures" / "recorded_cases.json"
CASES: dict[str, Any] = json.loads(FIXTURES.read_text(encoding="utf-8"))

INSTRUMENT = Equity.of("NSE", "RELIANCE")


def _registry() -> InstrumentRegistry:
    reg = InstrumentRegistry()
    iid = InstrumentId.equity("NSE", "RELIANCE")
    reg.register(iid, {"key": "NSE:2885", "asset_class": "EQUITY"})
    reg.add_alias("NSE:2885", iid)
    reg.add_alias("2885", iid)
    reg.add_alias("RELIANCE", iid)
    reg.register(iid, {"key": "NSE_EQ|INE002A01018", "asset_class": "EQUITY"})
    reg.add_alias("NSE_EQ|INE002A01018", iid)
    return reg


def _request(quantity: int = 10) -> OrderRequest:
    return OrderRequest(
        instrument=INSTRUMENT,
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal(quantity)),
        time_in_force=TimeInForce.DAY,
    )


def _recorded_broker(name: str, case: str, **extra: Any) -> Any:
    fake = FakeFetch()
    fake.ordered([dict(b) for b in CASES[case][name]["responses"]])
    cls = {"dhan": DhanBroker, "upstox": UpstoxBroker}[name]
    broker = cls.from_fetch(fetch=fake, registry=_registry(), **extra)
    broker.connect()
    return broker, fake


# ---------------------------------------------------------------------------
# T1 — missing backend raises, on every adapter
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "broker_cls", [DhanBroker, UpstoxBroker, PaperBroker], ids=["dhan", "upstox", "paper"]
)
def test_subscribe_without_backend_raises(broker_cls: type) -> None:
    broker = broker_cls()
    with pytest.raises(StreamBackendMissing):
        broker.subscribe_quotes([INSTRUMENT], lambda q: None)
    with pytest.raises(StreamBackendMissing):
        broker.subscribe_depth([INSTRUMENT], lambda d: None)
    # and it stays catchable as the type existing callers already pin
    with pytest.raises(BrokerUnavailableError):
        broker.subscribe_quotes([INSTRUMENT], lambda q: None)


def test_upstox_http_only_client_stream_backend_raises() -> None:
    """No WS transport wired ⇒ raise, never a null backend (T1 silent path)."""
    from tradex_brokers.common.client_shared import build_provider_client
    from tradex_brokers.upstox.client import UpstoxApiClient

    http, _ = build_provider_client(
        fetch=lambda *a, **k: {},
        base_url="https://api.upstox.com/v2",
        auth_headers=lambda token: {"Authorization": f"Bearer {token}"},
        provider="upstox",
    )
    client = UpstoxApiClient(http=http, registry=_registry(), access_token="tok")
    with pytest.raises(StreamBackendMissing):
        client.market_stream_backend()
    with pytest.raises(StreamBackendMissing):
        client.portfolio_stream_backend()


# ---------------------------------------------------------------------------
# T8 — per-broker limits
# ---------------------------------------------------------------------------


def test_limits_are_per_broker() -> None:
    dhan = DhanBroker().limits
    assert (dhan.max_intraday_days, dhan.last_1m) == (90, time(15, 14))
    upstox = UpstoxBroker().limits
    assert (upstox.max_intraday_days, upstox.last_1m) == (30, time(15, 29))
    paper = PaperBroker().limits
    # Paper has no venue cap and no history source — it must not borrow one.
    assert paper.max_intraday_days is None
    assert paper.last_1m is None
    # Named consumers (parallel fetcher / gap detector) read the named table.
    from tradex_config.broker_limits import LIMITS_BY_BROKER

    assert LIMITS_BY_BROKER["dhan"].max_intraday_days == 90
    assert LIMITS_BY_BROKER["upstox"].max_intraday_days == 30
    assert LIMITS_BY_BROKER["dhan"].last_1m == time(15, 14)


# ---------------------------------------------------------------------------
# Recorded order lifecycle / rejection / partial fill (dhan, upstox)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["dhan", "upstox"])
def test_recorded_order_submit_accepted(name: str) -> None:
    broker, _ = _recorded_broker(name, "order_submit")
    result = broker.submit_order(_request())
    assert result.value == CASES["order_submit"][name]["expect_order_id"]


@pytest.mark.parametrize("name", ["dhan", "upstox"])
def test_recorded_order_rejection_is_loud(name: str) -> None:
    # Characterization of the current client mapping: a venue 400 on submit
    # comes back as a body with no order id, which the client surfaces as
    # ValueError("... missing orderId") — loud, never an accepted id.
    # (submit_mutation does not run require_success; unchanged by W1D.)
    broker, _ = _recorded_broker(name, "order_rejection")
    with pytest.raises(ValueError, match="missing order"):
        broker.submit_order(_request())


@pytest.mark.parametrize("name", ["dhan", "upstox"])
def test_recorded_partial_fill(name: str) -> None:
    broker, _ = _recorded_broker(name, "partial_fill")
    from tradex_domain.value_objects import OrderId

    order = broker.get_order(OrderId(value="42"))
    case = CASES["partial_fill"][name]
    assert order.filled_quantity.value == Decimal(case["expect_filled"])
    assert order.quantity.value == Decimal(case["expect_quantity"])


@pytest.mark.parametrize("name", ["dhan", "upstox"])
def test_recorded_rate_limit_response(name: str) -> None:
    # The 429 contract lives at the pipeline seam: the recorded 429 body
    # comes back with its status, the bucket goes into cooldown, and the
    # next send fails fast as RateLimitError without touching the venue.
    # (Facade-level parsing of a 429 body is pre-existing per-method
    # behaviour — e.g. Dhan get_account zeroes missing fields — and is not
    # what this case pins.)
    from tradex_brokers.common.client_shared import build_provider_client

    fake = FakeFetch()
    fake.ordered([dict(b) for b in CASES["rate_limit"][name]["responses"]])
    http, _ = build_provider_client(
        fetch=fake,
        base_url="https://api.example.com",
        auth_headers=lambda token: {},
        provider=name,
    )
    first = http.get("/fundlimit")
    assert first["_http_status"] == 429
    calls = fake.request_count
    with pytest.raises(RateLimitError):
        http.get("/fundlimit")
    assert fake.request_count == calls


def test_token_expiry_replays_exactly_once() -> None:
    class _TokenManager:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def ensure_token(self, **kwargs: Any) -> str:
            self.calls.append(kwargs)
            return "fresh-token"

    manager = _TokenManager()
    fake = FakeFetch()
    fake.ordered([dict(b) for b in CASES["token_expiry_replay"]["dhan"]["responses"]])
    broker = DhanBroker.from_fetch(fetch=fake, registry=_registry(), token_manager=manager)  # type: ignore[arg-type]
    broker.connect()
    result = broker.profile()
    assert result == CASES["token_expiry_replay"]["dhan"]["expect"]
    rejected = [c for c in manager.calls if "rejected_token" in c]
    assert len(rejected) == 1


# ---------------------------------------------------------------------------
# Paper lifecycle / rejection / partial fill
# ---------------------------------------------------------------------------


def _session_clock() -> datetime:
    return datetime(2026, 7, 15, 10, 30)


def test_paper_order_rests_without_tape() -> None:
    broker = PaperBroker(clock=_session_clock)
    oid = broker.submit_order(_request())
    assert broker.get_order(oid).status is OrderStatus.ACK


def test_paper_margin_gate_refuses_fill() -> None:
    # Paper's margin gate refuses the fill (logged) and the order rests
    # unfilled — it never books an unaffordable fill.
    broker = PaperBroker(
        starting_cash=Decimal("100"), auto_fill=True, clock=_session_clock
    )
    broker.set_depth(
        INSTRUMENT,
        bids=[(Price(Decimal("99.90")), Quantity(Decimal("100")))],
        asks=[(Price(Decimal("100.10")), Quantity(Decimal("100")))],
    )
    oid = broker.submit_order(
        OrderRequest(
            instrument=INSTRUMENT,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Quantity(Decimal("10")),
            price=Price(Decimal("100.10")),
            time_in_force=TimeInForce.DAY,
        )
    )
    order = broker.get_order(oid)
    assert order.status is not OrderStatus.FILLED
    assert order.filled_quantity.value == Decimal("0")


def test_paper_partial_fill_rests_remainder() -> None:
    broker = PaperBroker(auto_fill=True, order_book=True, clock=_session_clock)
    broker.set_depth(
        INSTRUMENT,
        bids=[],
        asks=[(Price(Decimal("100.00")), Quantity(Decimal("20")))],
    )
    oid = broker.submit_order(
        OrderRequest(
            instrument=INSTRUMENT,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Quantity(Decimal("40")),
            price=Price(Decimal("100.00")),
            time_in_force=TimeInForce.DAY,
        )
    )
    order = broker.get_order(oid)
    assert order.filled_quantity.value == Decimal("20")
    assert order.status is OrderStatus.PARTIALLY_FILLED


# ---------------------------------------------------------------------------
# T6 — history failures do not open the order breaker
# ---------------------------------------------------------------------------


def test_history_failures_do_not_open_order_breaker() -> None:
    from tradex_brokers.common.client_shared import build_provider_client

    chart_calls = 0

    def fetch(method: str, url: str, **kwargs: Any) -> Any:
        nonlocal chart_calls
        if "/charts" in url:
            chart_calls += 1
            raise ConnectionError("history endpoint down")
        return {"data": {"ok": True}}

    http, _ = build_provider_client(
        fetch=fetch,
        base_url="https://api.dhan.co/v2",
        auth_headers=lambda token: {},
        provider="dhan",
    )
    for _ in range(5):  # default failure threshold
        with pytest.raises(BrokerUnavailableError):
            http.get("/charts/intraday")
    calls_at_trip = chart_calls
    # The historical breaker is OPEN: further history sends fail fast …
    with pytest.raises(BrokerUnavailableError):
        http.get("/charts/intraday")
    assert chart_calls == calls_at_trip
    # … while order mutations still reach the venue on their own breaker.
    assert http.post("/order", json={"x": 1}) == {"data": {"ok": True}}


# ---------------------------------------------------------------------------
# T7 — disconnect frames (market + depth) and resubscribe; unsubscribe BLOCKED
# ---------------------------------------------------------------------------


class _FakeSocket:
    def __init__(self) -> None:
        self.sent: list[Any] = []
        self.closed = False

    def send(self, data: Any) -> None:
        self.sent.append(data)

    def close(self) -> None:
        self.closed = True


class _Reg:
    def provider_key(self, iid: Any) -> str:
        return f"NSE:{iid.underlying}"

    def resolve(self, key: str) -> Any:
        return None


def _market_disconnect_frame() -> bytes:
    return struct.pack("<BHBIH", 50, 8, 1, 0, 805)


def _depth_disconnect_frame() -> bytes:
    # Depth packets carry a 12-byte header whose response code sits at byte 2
    # (see depth_parser); code 50 is Dhan's server-disconnect code there too.
    return bytes([0, 0, 50]) + b"\x00" * 9


def test_dhan_market_disconnect_frame_reconnects() -> None:
    backend = DhanMarketDataStreamBackend(
        token_provider=lambda: "t", client_id="c", registry=_Reg(), reconnect=False
    )
    ws = _FakeSocket()
    backend._ws = ws  # type: ignore[attr-defined]
    scheduled: list[int] = []
    backend._schedule_reconnect = lambda: scheduled.append(1)  # type: ignore[method-assign]
    backend.feed_raw(_market_disconnect_frame())
    assert ws.closed and backend._ws is None and scheduled == [1]


def test_dhan_depth_disconnect_frame_reconnects() -> None:
    backend = DhanDepthStreamBackend(
        token_provider=lambda: "t", client_id="c", registry=_Reg(), reconnect=False
    )
    ws = _FakeSocket()
    backend._ws = ws  # type: ignore[attr-defined]
    scheduled: list[int] = []
    backend._schedule_reconnect = lambda: scheduled.append(1)  # type: ignore[method-assign]
    seen: list[Any] = []
    backend._depth_handlers["h"] = seen.append  # type: ignore[attr-defined]
    backend.feed_raw(_depth_disconnect_frame())
    assert ws.closed and backend._ws is None and scheduled == [1]
    assert seen == []


@pytest.mark.parametrize(
    "make",
    [
        lambda: DhanMarketDataStreamBackend(
            token_provider=lambda: "t", client_id="c", registry=_registry(), reconnect=False
        ),
        lambda: DhanDepthStreamBackend(
            token_provider=lambda: "t", client_id="c", registry=_registry(), reconnect=False
        ),
    ],
    ids=["dhan-market", "dhan-depth"],
)
def test_dhan_reconnect_replays_live_wire_set(make: Any) -> None:
    backend = make()
    backend._ws = _FakeSocket()  # type: ignore[attr-defined]
    subscribe = (
        backend.subscribe_quotes
        if isinstance(backend, DhanMarketDataStreamBackend)
        else backend.subscribe_depth
    )
    subscribe([INSTRUMENT], lambda _x: None)
    fresh = _FakeSocket()
    backend._ws = fresh  # production replaces _ws before replaying (worker)
    backend._resubscribe(fresh)
    sent = [json.loads(s) for s in fresh.sent if isinstance(s, str)]
    assert sent and all(frame["InstrumentList"] for frame in sent)


def test_upstox_reconnect_replays_live_keys() -> None:
    backend = UpstoxMarketDataStreamBackend(
        authorize_url="http://x",
        ws_fetch=lambda *a, **k: (200, {}),
        token_provider=lambda **k: "t",
        registry=_registry(),
        reconnect=False,
    )
    backend._ws = _FakeSocket()  # type: ignore[attr-defined]
    backend.subscribe_quotes([INSTRUMENT], lambda _q: None)
    fresh = _FakeSocket()
    backend._resubscribe(fresh)
    sent = [json.loads(s) for s in fresh.sent]
    assert sent and sent[0]["method"] == "sub"


def test_dhan_unsubscribe_is_ledger_only_blocked_venue_frame() -> None:
    """BLOCKED (T7): no repo evidence Dhan accepts an unsubscribe frame.

    Characterization of the current terminal behaviour: unsubscribe prunes the
    ledger/wire set and sends nothing; a reconnect replays only live
    instruments. When a venue unsubscribe RequestCode is evidenced, this case
    becomes the frame assertion.
    """
    backend = DhanMarketDataStreamBackend(
        token_provider=lambda: "t", client_id="c", registry=_registry(), reconnect=False
    )
    ws = _FakeSocket()
    backend._ws = ws  # type: ignore[attr-defined]
    sub = backend.subscribe_quotes([INSTRUMENT], lambda _q: None)
    sent_after_subscribe = len(ws.sent)
    backend.unsubscribe_instruments([INSTRUMENT])
    assert backend._subscribed_instruments == []
    assert len(ws.sent) == sent_after_subscribe
    backend.unsubscribe(sub)
    assert len(ws.sent) == sent_after_subscribe
