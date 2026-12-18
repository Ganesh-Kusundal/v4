"""Test doubles for the gateway suite."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from tradex_domain.capabilities import BrokerCapabilities
from tradex_domain.enums import AssetClass, Timeframe
from tradex_domain.instruments import Equity, Index, Instrument, Option
from tradex_domain.market import OHLC, Candle, Depth, HistoricalSeries, Quote
from tradex_domain.options import Expiry, OptionChain, OptionPair
from tradex_domain.value_objects import InstrumentId, Price, Quantity
from tradex_market_data.config import GatewayConfig
from tradex_market_data.window_loader import MarketSource, MarketWindow


class LiveTransportBlocked(BaseException):
    """A test tried to reach the real Yahoo transport, so the transport refused.

    Deliberately a :class:`BaseException`, not an ``Exception``: ``router.call``
    isolates broker failures with a blanket ``except Exception`` and turns them into
    a 503 plus a cooldown, so an ordinary exception raised at the transport would be
    swallowed and the suite would stay green while a real socket sat one refactor
    away. Escaping that catch-all is the point: a leaked network call has to fail the
    test that made it. See the autouse guard in ``conftest.py``.
    """


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeRegistry:
    def __init__(
        self,
        mapping: dict[str, InstrumentId] | None = None,
        lot_sizes: dict[str, object] | None = None,
    ) -> None:
        self.mapping = mapping or {}
        self.lot_sizes = lot_sizes or {}
        self.tick_sizes: dict[str, object] = {}
        self.known: set[str] = set()

    def resolve(self, name: str) -> InstrumentId | None:
        if name in self.mapping:
            return self.mapping[name]
        try:
            return InstrumentId.parse(name)
        except ValueError:
            return None

    def meta(self, instrument_id: InstrumentId) -> dict[str, object]:
        key = str(instrument_id)
        if key in self.tick_sizes:
            return {"known": True, "tick_size": self.tick_sizes[key]}
        if key not in self.known and key not in self.lot_sizes:
            return {}
        meta: dict[str, object] = {"known": True}
        value = self.lot_sizes.get(key)
        if value is not None:
            meta["lot_size"] = value
        return meta


def equity(symbol: str = "RELIANCE") -> Equity:
    return Equity.of("NSE", symbol)


def index(symbol: str = "NIFTY") -> Index:
    return Index.of("IDX", symbol)


def option(
    strike: float = 25000,
    right: str = "CE",
    expiry: date | None = None,
) -> Option:
    return Option.of("NFO", "NIFTY", expiry or date.today() + timedelta(days=7), strike, right)


def make_candle(
    instrument: Instrument,
    moment: datetime,
    price: float = 100.0,
    volume: float = 10.0,
    timeframe: Timeframe = Timeframe.M1,
) -> Candle:
    level = Price(Decimal(str(price)))
    return Candle(
        instrument=instrument,
        timeframe=timeframe,
        ohlc=OHLC(open=level, high=level, low=level, close=level),
        volume=Quantity(Decimal(str(volume))),
        timestamp=moment,
    )


def make_quote(
    instrument: Instrument,
    moment: datetime | None = None,
    ltp: float = 100.0,
) -> Quote:
    level = Price(Decimal(str(ltp)))
    return Quote(
        instrument=instrument,
        ltp=level,
        bid=level,
        ask=Price(Decimal(str(ltp + 0.05))),
        volume=Quantity(Decimal("1000")),
        open_interest=Quantity(Decimal("500")),
        timestamp=moment or datetime.now(UTC),
    )


def make_depth(instrument: Instrument, levels: int = 5) -> Depth:
    bids = tuple(
        (Price(Decimal(str(100 - step))), Quantity(Decimal(str(10 + step))))
        for step in range(levels)
    )
    asks = tuple(
        (Price(Decimal(str(101 + step))), Quantity(Decimal(str(10 + step))))
        for step in range(levels)
    )
    return Depth(instrument=instrument, bids=bids, asks=asks, timestamp=datetime.now(UTC))


def make_chain(underlying: Instrument, expiry: date | None = None) -> OptionChain:
    expiry_date = expiry or date.today() + timedelta(days=7)
    call = Option.of("NFO", "NIFTY", expiry_date, 25000, "CE")
    put = Option.of("NFO", "NIFTY", expiry_date, 25000, "PE")
    pair = OptionPair(call=call, put=put, strike=Price(Decimal("25000")))
    expiry_obj = Expiry(
        underlying=underlying,
        expiry_date=expiry_date,
        pairs=(pair,),
        reference_price=Price(Decimal("25000")),
    )
    return OptionChain(underlying=underlying, _expiries=(expiry_obj,))


class FakeBroker:
    def __init__(
        self,
        name: str = "dhan",
        *,
        depth_levels: int | None = None,
        supports_batch: bool = True,
        universe: list[Instrument] | None = None,
    ) -> None:
        self.name = name
        self.registry = FakeRegistry()
        self.capabilities = BrokerCapabilities(
            supports_batch_market_data=supports_batch,
            supports_option_chain=True,
            supports_future_chain=True,
            depth_levels=(
                depth_levels if depth_levels is not None else (20 if name == "dhan" else 30)
            ),
            max_stream_instruments=1000 if name == "dhan" else 500,
            supported_asset_classes=(
                AssetClass.EQUITY,
                AssetClass.INDEX,
                AssetClass.FUTURE,
                AssetClass.OPTION,
            ),
        )
        self.calls: list[tuple] = []
        self.history_impl = None
        self.quote_value: Quote | None = None
        self.chain_value: OptionChain | None = None
        self.futures: list[Instrument] = []
        self.quote_handlers: list = []
        self.depth_handlers: list = []
        self.quote_sub_calls = 0
        self.depth_sub_calls = 0
        self.depth30_sub_calls = 0
        self.fail_subscribe = False
        self.unsubscribed: list = []
        self.unsubscribe_instruments_subs: list = []
        self._sub_instruments: dict = {}
        self.universe = (
            universe if universe is not None else [equity(), index(), option(), option(right="PE")]
        )
        self.registry.known = {str(item.instrument_id) for item in self.universe}

    def _universe(self):
        return list(self.universe)

    def search(self, query: str):
        needle = query.strip().upper()
        return [item for item in self.universe if needle in item.symbol.upper()]

    def history(self, instrument, timeframe=None, start=None, end=None, **kwargs):
        self.calls.append(("history", str(instrument.instrument_id), str(timeframe)))
        if self.history_impl is not None:
            return self.history_impl(instrument, timeframe, start, end)
        return HistoricalSeries(
            instrument=instrument,
            timeframe=timeframe,
            candles=[],
            start=start,
            end=end,
        )

    def get_quote(self, instrument):
        self.calls.append(("get_quote", str(instrument.instrument_id)))
        return self.quote_value or make_quote(instrument)

    def quote_batch(self, instruments):
        self.calls.append(("quote_batch", [str(item.instrument_id) for item in instruments]))
        return {item.instrument_id: (self.quote_value or make_quote(item)) for item in instruments}

    def depth(self, instrument):
        self.calls.append(("depth", str(instrument.instrument_id)))
        return make_depth(instrument)

    def get_option_chain(self, underlying, expiry=None, **_kw):
        self.calls.append(("option_chain", str(underlying.instrument_id), expiry))
        return self.chain_value or make_chain(underlying, expiry)

    def future_chain(self, underlying):
        self.calls.append(("future_chain", str(underlying.instrument_id)))
        return self.futures

    def subscribe_quotes(self, instruments, handler):
        if self.fail_subscribe:
            raise RuntimeError("websocket unavailable")
        self.quote_sub_calls += 1
        self.quote_handlers.append(handler)
        sub = f"{self.name}-quotes-{self.quote_sub_calls}"
        self._sub_instruments.setdefault(sub, []).extend(str(i.instrument_id) for i in instruments)
        return sub

    def subscribe_depth(self, instruments, handler):
        self.depth_sub_calls += 1
        self.depth_handlers.append(handler)
        return f"{self.name}-depth-{self.depth_sub_calls}"

    def subscribe_depth_30(self, instruments, handler):
        self.depth30_sub_calls += 1
        self.depth_handlers.append(handler)
        return f"{self.name}-depth30-{self.depth30_sub_calls}"

    def unsubscribe_instruments(self, instruments, subscription=None):
        self.unsubscribe_instruments_subs.append(subscription)
        self.unsubscribed.extend(str(item.instrument_id) for item in instruments)

    def unsubscribe(self, subscription):
        self.calls.append(("unsubscribe", subscription))
        # Real adapters release a subscription's holds here.
        for iid in self._sub_instruments.pop(subscription, []):
            if iid not in self.unsubscribed:
                self.unsubscribed.append(iid)

    def close(self):
        self.calls.append(("close",))


class FakeSession:
    """TradingSession double: exposes the standard broker interface."""

    def __init__(self, broker):
        self.broker = broker
        self.stopped = False

    def stop(self):
        self.stopped = True


class FakeWindowLoader:
    def __init__(
        self,
        candles: tuple[Candle, ...] = (),
        source: MarketSource = MarketSource.DATALAKE,
    ) -> None:
        self.candles = candles
        self.source = source
        self.calls = 0

    def load(self, instrument, timeframe, start, end, *, allow_broker=False):
        self.calls += 1
        return MarketWindow(
            instrument=instrument,
            timeframe=timeframe,
            start=start,
            end=end,
            candles=self.candles,
            source=self.source,
        )


def gateway_config(**overrides) -> GatewayConfig:
    values = {
        "api_key": None,
        "allow_anon": True,
        "brokers": ("dhan", "upstox"),
        "primary_live": "dhan",
        "primary_quotes": "upstox",
        "primary_history": "upstox",
        "primary_depth": "dhan",
        "primary_chain": "dhan",
        "stale_after_seconds": 3600.0,
        "halt_after_seconds": 7200.0,
        "rest_rate_per_second": 1000.0,
        "rest_burst": 1000,
        "max_subscriptions": 100,
    }
    values.update(overrides)
    return GatewayConfig(**values).validate()


def compat_app(runtimes=None, config=None, *, yahoo_config=None, yahoo_transport=None, **overrides):
    """Core app wired with the production compat state for *runtimes*.

    Replaces the deleted standalone ``create_compat_app``: builds the core
    ``create_app(session=None)`` and runs the same ``wire_compat_state``
    production wiring (``fastapi_app._wire_compat``) against the test's
    runtimes/config, so ``app.state`` services (quotes/history/news/...) and
    the kept ``/v1/health|brokers|news`` routes behave exactly as in
    production. Compat counters land on ``app.state.compat_metrics`` (the
    production split); core ``/metrics`` keeps the observability registry.
    """
    from concurrent.futures import ThreadPoolExecutor
    from functools import partial

    from tradex_interfaces.fastapi_app import create_app
    from tradex_interfaces.routes._compat_v1 import _run, _run_history, wire_compat_state

    cfg = config if config is not None else gateway_config(**overrides)
    app = create_app(session=None)
    app.state.config = cfg
    app.state.runtimes = dict(runtimes or {})
    core_metrics = getattr(app.state, "metrics", None)
    app.state.metrics = None
    app.state.executor = ThreadPoolExecutor(
        max_workers=cfg.broker_workers, thread_name_prefix="compat-broker"
    )
    app.state.batch_executor = ThreadPoolExecutor(
        max_workers=cfg.broker_workers, thread_name_prefix="compat-batch"
    )
    app.state.history_executor = ThreadPoolExecutor(
        max_workers=max(2, cfg.broker_workers // 2), thread_name_prefix="compat-history"
    )
    app.state.run = partial(_run, app.state)
    app.state.run_history = partial(_run_history, app.state)
    if yahoo_config is not None:
        app.state.yahoo_config = yahoo_config
    if yahoo_transport is not None:
        app.state.yahoo_transport = yahoo_transport
    wire_compat_state(app)
    # Test-only services: no route or assistant tool reads these, so the
    # production wiring does not build them.
    from tradex_market_data.expired import ExpiredService
    from tradex_market_data.history import HistoryService
    from tradex_market_data.quotes import DepthService

    directory, router = app.state.directory, app.state.router
    app.state.history = HistoryService(
        directory, router,
        executor=app.state.batch_executor, timeout=cfg.request_timeout * 0.9,
    )
    app.state.depth = DepthService(directory, router)
    app.state.expired = ExpiredService(directory, router)
    app.state.compat_metrics = app.state.metrics
    if core_metrics is not None:
        app.state.metrics = core_metrics
    return app
