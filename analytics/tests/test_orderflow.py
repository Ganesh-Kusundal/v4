"""The order flow book on hand-made quotes and depth."""

from __future__ import annotations

from decimal import Decimal

import pytest
from tradex_analytics.orderflow import OrderFlowBook

BIDS = [(100.0, 10), (99.95, 20)]
ASKS = [(100.05, 10), (100.1, 20)]


@pytest.fixture
def book() -> OrderFlowBook:
    return OrderFlowBook(0.05)


def trades(book: OrderFlowBook, now: float = 100) -> list[tuple]:
    return [(t["price"], t["size"], t["side"]) for t in book.snapshot(now)["trades"]]


def test_volume_growth_is_a_trade_and_a_reset_is_not(book):
    for i, volume in enumerate([5000, 5000, 5030, None, 0, 5040, 100, 107]):
        book.on_quote(i, Decimal("100"), volume=volume)
    assert [size for _, size, _ in trades(book)] == [30, 10, 7]


def test_side_comes_from_the_book_before_the_quote_then_from_the_tick(book):
    book.on_quote(1, 100.0, 100.0, 100.05, 1000)
    book.on_quote(2, 100.05, 100.05, 100.1, 1010)  # lifted the old ask, now the bid
    book.on_quote(3, 100.05, 100.0, 100.2, 1020)  # hit the bid
    book.on_quote(4, 100.1, 100.0, 100.2, 1030)  # inside, up
    book.on_quote(5, 100.1, 100.0, 100.2, 1040)  # inside, unchanged
    book.on_quote(6, 100.05, 100.0, 100.2, 1050)  # inside, down
    assert [side for *_, side in trades(book)] == ["buy", "sell", "buy", "buy", "sell"]


def test_depth_sets_the_best_prices_too(book):
    book.on_quote(1, 100.0, volume=1000)
    book.on_depth(1, BIDS, ASKS)
    book.on_quote(2, 100.05, volume=1010)
    book.on_quote(3, 100.0, volume=1020)
    assert [side for *_, side in trades(book)] == ["buy", "sell"]


def test_vwap_cvd_profile_and_poc(book):
    book.on_quote(1, Decimal("100"), 100.0, 101.0, 1000)
    book.on_quote(2, Decimal("101"), 100.0, 101.0, 1030)
    book.on_quote(2.5, Decimal("100"), 100.0, 101.0, 1040)
    book.on_quote(3, Decimal("100.0"), 100.0, 101.0, 1045)
    picture = book.snapshot(3)
    columns = picture["columns"]
    assert [c["vol"] for c in columns] == [0, 40, 5]
    assert [c["cvd"] for c in columns] == [0, 20, 15]
    assert columns[0]["vwap"] is None
    assert columns[-1]["vwap"] == pytest.approx((101 * 30 + 100 * 15) / 45, abs=1e-4)
    assert picture["profile"] == [[100.0, 0, 15], [101.0, 30, 0]]
    assert picture["poc"] == 101.0


def test_quiet_seconds_carry_the_last_book_forward(book):
    book.on_quote(10, 100.0, volume=1000)
    book.on_depth(10.2, BIDS, ASKS)
    book.on_quote(13.5, 100.05, volume=1010)
    columns = book.snapshot(15)["columns"]
    assert [c["t"] for c in columns] == [10, 11, 12, 13, 14, 15]
    assert all(c["bids"] == BIDS and c["asks"] == ASKS for c in columns)
    assert [c["last"] for c in columns] == [100, 100, 100, 100.05, 100.05, 100.05]
    assert [c["vol"] for c in columns] == [0, 0, 0, 10, 0, 0]


def test_a_column_keeps_the_book_of_the_end_of_its_second(book):
    book.on_depth(1.1, BIDS, ASKS)
    book.on_depth(1.9, [(100.0, 7)], [])
    book.on_depth(2.0, [(100.0, 8), (0, 0)], [])
    first, second = book.snapshot(2)["columns"]
    assert first["bids"] == [(100.0, 7)] and second["bids"] == [(100.0, 8)]
    assert first["asks"] == second["asks"] == ASKS  # an empty side is not news


def test_the_window_is_trimmed_even_after_a_long_gap():
    book = OrderFlowBook(0.05, window_s=5)
    for t in range(1, 9):
        book.on_quote(t, 100.0)
    assert [c["t"] for c in book.snapshot(8)["columns"]] == [4, 5, 6, 7, 8]
    assert [c["t"] for c in book.snapshot(10_000)["columns"]] == list(range(9996, 10_001))


def test_a_wall_is_large_and_has_rested(book):
    def depth(t, big):
        book.on_depth(t, [(100.0, 10), (99.95, big)], [(100.05, 10), (100.1, 12)])

    depth(1, 100)
    depth(5, 90)
    assert book.snapshot(10)["walls"] == []
    assert book.snapshot(12)["walls"] == [
        {"price": 99.95, "side": "bid", "size": 90.0, "age_s": 11}
    ]
    depth(13, 10)
    depth(14, 100)
    assert book.snapshot(20)["walls"] == []


def test_stats_cover_the_last_minute_and_cursors_cut(book):
    book.on_quote(1, 100.0, 99.95, 100.0, 1000)
    book.on_quote(10, 100.0, 99.95, 100.0, 1500)
    book.on_quote(100, 100.0, 99.95, 100.0, 1530)
    book.on_quote(101, 99.95, 99.95, 100.0, 1540)
    picture = book.snapshot(102, since_t=101, since_trade=2)
    assert picture["stats"] == {
        "trades_per_s": 2 / 60, "avg_trade": 20, "buy_60s": 30, "sell_60s": 10, "delta_60s": 20
    }
    assert [c["t"] for c in picture["columns"]] == [101, 102]
    assert [t["seq"] for t in picture["trades"]] == [3]
