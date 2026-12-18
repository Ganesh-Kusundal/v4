"""T11: a volume-capped order is ONE logical order across partial and zero-fill bars.

The evidence is recorded: SIGNATURE on 2026-09-01 is thin enough that a 100-share
order meets partial bars and zero-volume minutes (the lake holds no synthetic
bars). The test asserts it really enters those branches, so it cannot pass by
never exercising the chase. Skipped where the gitignored lake is absent.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from tradex_domain.enums import OrderSide, ProductType, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.strategy import Signal
from tradex_domain.value_objects import Price, Quantity
from tradex_replay.backtest import BacktestEngine

_LAKE = (
    Path(__file__).resolve().parents[2]
    / "data/ohlcv/symbol=SIGNATURE/year=2026/month=09/data.parquet"
)
_FRACTION = Decimal("0.25")
_ORDER_QTY = 100


class _BuyOnce:
    """Records one BUY of ``_ORDER_QTY`` on the first bar it sees."""

    strategy_id = "lifecycle-test"
    version = "1.0.0"

    def __init__(self, instrument: Equity) -> None:
        self.instrument = instrument
        self.signals: list[Signal] = []

    def on_start(self, context: object) -> None: ...
    def on_stop(self) -> None: ...
    def on_quote(self, context: object, quote: object) -> None: ...
    def on_depth(self, context: object, depth: object) -> None: ...
    def on_fill(self, context: object, fill: object) -> None: ...
    def on_event(self, event: object) -> None: ...

    def on_bar(self, context: object, bar: Candle) -> None:
        if self.signals:
            return
        self.signals.append(
            Signal(
                instrument=self.instrument,
                direction=OrderSide.BUY,
                strength=1.0,
                reason="entry",
                quantity=Quantity(Decimal(_ORDER_QTY)),
                metadata={},
                timestamp=bar.timestamp,
            )
        )


def _recorded_bars() -> list[Candle]:
    pd = pytest.importorskip("pandas")
    if not _LAKE.exists():
        pytest.skip("recorded lake not present (data/ is gitignored)")
    df = pd.read_parquet(_LAKE)
    df["ts"] = pd.to_datetime(df["timestamp"])
    day = df[df["ts"].dt.date == datetime(2026, 9, 1).date()].sort_values("ts").iloc[9:60]
    inst = Equity.of("NSE", "SIGNATURE")
    return [
        Candle(
            instrument=inst,
            timeframe=Timeframe.M1,
            ohlc=OHLC(
                open=Price(Decimal(str(r.open))),
                high=Price(Decimal(str(r.high))),
                low=Price(Decimal(str(r.low))),
                close=Price(Decimal(str(r.close))),
            ),
            volume=Quantity(Decimal(str(r.volume))),
            timestamp=r.ts.to_pydatetime(),
        )
        for r in day.itertuples()
    ]


@pytest.fixture(scope="module")
def run():
    bars = _recorded_bars()
    result = BacktestEngine(partial_fills=True, max_fill_fraction=_FRACTION).run(
        _BuyOnce(bars[0].instrument), bars
    )
    return bars, result


def test_the_recorded_bars_really_enter_the_partial_and_zero_fill_branches(run) -> None:
    bars, result = run
    volumes = {b.timestamp: b.volume.value for b in bars}
    fills = result.fill_records
    assert any(v == 0 for v in volumes.values()), "no recorded zero-volume minute in the window"
    assert len(fills) >= 3, "the order never needed more than one fill"
    assert sum(f.quantity.value for f in fills) < _ORDER_QTY or len(fills) > 1


def test_cumulative_fill_never_exceeds_the_request_and_completes(run) -> None:
    _, result = run
    assert sum(f.quantity.value for f in result.fill_records) == _ORDER_QTY


def test_one_bar_never_fills_more_than_its_volume_cap(run) -> None:
    bars, result = run
    volumes = {b.timestamp: b.volume.value for b in bars}
    per_bar: dict[datetime, Decimal] = defaultdict(Decimal)
    for f in result.fill_records:
        per_bar[f.timestamp] += f.quantity.value
    for ts, qty in per_bar.items():
        assert qty <= volumes[ts] * _FRACTION, f"{ts}: filled {qty} of a {volumes[ts]}-volume bar"


def test_a_zero_volume_bar_fills_nothing(run) -> None:
    bars, result = run
    filled_at = {f.timestamp for f in result.fill_records}
    zero = {b.timestamp for b in bars if b.volume.value == 0}
    assert zero and not (zero & filled_at)


def test_every_chase_fill_keeps_the_original_identity_and_attributes(run) -> None:
    _, result = run
    fills = result.fill_records
    assert len({f.order_id for f in fills}) == 1, "the chase minted new orders"
    assert len({f.correlation_id for f in fills}) == 1, "the chase minted new identities"
    assert {f.product_type for f in fills} == {ProductType.INTRADAY}


def test_an_order_still_resting_when_the_data_ends_keeps_its_fills_and_is_counted() -> None:
    bars = _recorded_bars()[:5]  # ends while the order is still capped by thin bars
    result = BacktestEngine(partial_fills=True, max_fill_fraction=_FRACTION).run(
        _BuyOnce(bars[0].instrument), bars
    )
    filled = sum(f.quantity.value for f in result.fill_records)
    assert 0 < filled < _ORDER_QTY
    assert result.num_unfilled == 1
