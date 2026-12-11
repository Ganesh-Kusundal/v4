"""R13: atomic order/position subscribe, depth raise parity, shared receive loop."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from tradex_domain.errors import BrokerUnavailableError
from tradex_domain.instruments import Equity

from tradex_brokers.dhan.adapter import DhanBroker
from tradex_brokers.dhan.ws_streams import (
    DhanDepthStreamBackend,
    DhanMarketDataStreamBackend,
    DhanOrderStreamBackend,
)
from tradex_brokers.upstox.adapter import UpstoxBroker
from tradex_brokers.upstox.ws_streams import (
    UpstoxMarketDataStreamBackend,
    UpstoxPortfolioStreamBackend,
)


def _boom(_url: str):
    raise ConnectionError("open failed")


class _Reg:
    def provider_key(self, iid):
        return f"NSE:{iid.underlying}"

    def resolve(self, key):
        return None


def _dhan_order(factory=_boom):
    return DhanOrderStreamBackend(
        token_provider=lambda: "t", client_id="c", map_order=lambda r: r,
        ws_factory=factory, reconnect=False,
    )


def _upstox_portfolio(factory=_boom, fetch=None):
    return UpstoxPortfolioStreamBackend(
        authorize_url="http://x/auth",
        ws_fetch=fetch or (lambda *a, **k: (200, {"data": {"authorized_redirect_uri": "ws://x"}})),
        token_provider=lambda **k: "t",
        map_order=lambda r: r, map_position=lambda r: r,
        ws_factory=factory, reconnect=False,
    )


# -- (a) atomic registration ------------------------------------------------


def test_dhan_subscribe_orders_rolls_back_on_open_failure() -> None:
    b = _dhan_order()
    with pytest.raises(ConnectionError):
        b.subscribe_orders(lambda o: None)
    assert b._order_handlers == {}


def test_upstox_subscribe_orders_rolls_back_on_open_failure() -> None:
    b = _upstox_portfolio()
    with pytest.raises(ConnectionError):
        b.subscribe_orders(lambda o: None)
    assert b._order_handlers == {}


def test_upstox_subscribe_positions_rolls_back_on_open_failure() -> None:
    b = _upstox_portfolio()
    with pytest.raises(ConnectionError):
        b.subscribe_positions(lambda p: None)
    assert b._position_handlers == {}


# -- (b) depth raises like quotes ------------------------------------------


def test_dhan_subscribe_depth_without_transport_raises() -> None:
    with pytest.raises(BrokerUnavailableError):
        DhanBroker().subscribe_depth([Equity.of("NSE", "X")], lambda d: None)


def test_upstox_subscribe_depth_without_backend_raises() -> None:
    with pytest.raises(BrokerUnavailableError):
        UpstoxBroker().subscribe_depth([Equity.of("NSE", "X")], lambda d: None)


# -- (c) shared receive loop / close ----------------------------------------


class _DeadWs:
    def __init__(self) -> None:
        self.closed = False

    def recv(self):
        raise ConnectionError("dead")

    def close(self) -> None:
        self.closed = True


class _OneFrameWs(_DeadWs):
    def __init__(self) -> None:
        super().__init__()
        self.n = 0

    def recv(self):
        self.n += 1
        if self.n == 1:
            return b"frame"
        raise ConnectionError("dead")


def _backends():
    return [
        _dhan_order(),
        DhanMarketDataStreamBackend(
            token_provider=lambda: "t", client_id="c", registry=_Reg(), reconnect=False,
        ),
        DhanDepthStreamBackend(
            token_provider=lambda: "t", client_id="c", registry=_Reg(), reconnect=False,
        ),
        _upstox_portfolio(),
        UpstoxMarketDataStreamBackend(
            authorize_url="http://x", ws_fetch=lambda *a, **k: (200, {}),
            token_provider=lambda **k: "t", registry=_Reg(), reconnect=False,
        ),
    ]


@pytest.mark.parametrize("idx", range(5))
def test_receive_loop_dead_socket_clears_closes_and_schedules(idx: int) -> None:
    b = _backends()[idx]
    ws = _DeadWs()
    b._ws = ws
    b._schedule_reconnect = MagicMock()  # type: ignore[method-assign]
    b._receive_loop()
    assert b._ws is None and ws.closed
    b._schedule_reconnect.assert_called_once()


@pytest.mark.parametrize("idx", range(5))
def test_receive_loop_survives_dispatch_failure(idx: int) -> None:
    b = _backends()[idx]
    ws = _OneFrameWs()
    b._ws = ws
    b.feed_raw = MagicMock(side_effect=RuntimeError("bad frame"))  # type: ignore[method-assign]
    b._schedule_reconnect = MagicMock()  # type: ignore[method-assign]
    b._receive_loop()
    assert ws.n == 2  # loop read past the failing frame
    b._schedule_reconnect.assert_called_once()


@pytest.mark.parametrize("idx", range(5))
def test_close_closes_socket_and_blocks_reconnect(idx: int) -> None:
    b = _backends()[idx]
    ws = _DeadWs()
    b._ws = ws
    b.close()
    assert ws.closed and b._ws is None and b._closing


def test_upstox_portfolio_authorize_retries_rejected_token() -> None:
    calls: list[str] = []
    tokens: list[object] = []

    def fetch(method, url, headers=None):
        calls.append(headers["Authorization"])
        if len(calls) == 1:
            return 401, {}
        return 200, {"data": {"authorized_redirect_uri": "ws://ok"}}

    def provider(rejected_token=None):
        tokens.append(rejected_token)
        return "new" if rejected_token else "old"

    b = _upstox_portfolio(fetch=fetch)
    b._token_provider = provider
    assert b._authorize_ws_url() == "ws://ok"
    assert calls == ["Bearer old", "Bearer new"]
