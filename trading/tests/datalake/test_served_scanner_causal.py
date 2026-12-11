"""The served scanner read goes through the causal door (R16).

Runs on the recorded ITC December capture (pinned file, nothing invented).
The scanner's provider read must equal ``history_as_of`` for the same window
and decision instant: no bar whose availability time is after the decision.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity
from tradex_market_data.market_provider import BulkPrefetchMarketProvider
from tradex_market_data.parquet_storage import ParquetStorage
from tradex_market_data.window_loader import MarketWindowLoader
from tradex_strategy.core.scanner import ScannerEngine

FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "recorded" / "ohlcv_ITC_2026_12_1m.parquet"
)
DECISION = datetime(2026, 12, 1, 9, 47)
WINDOW_DAYS = 5


def _engine(tmp_path, decision=DECISION):
    store = ParquetStorage(tmp_path)
    store.upsert(pd.read_parquet(FIXTURE))
    start = decision - timedelta(days=WINDOW_DAYS)
    bulk = BulkPrefetchMarketProvider(["ITC"], start, decision, store=store)
    engine = ScannerEngine(bulk, window_days=WINDOW_DAYS, as_of=decision, min_call_interval=0.0)
    return engine, bulk, start


def _served(engine, tf):
    inst = Equity.of("NSE", "ITC")
    return inst, engine._history(inst, tf, required_bars=10_000)


def test_served_read_equals_history_as_of(tmp_path):
    engine, bulk, start = _engine(tmp_path)
    for tf in (Timeframe.M1, Timeframe.M5):
        inst, served = _served(engine, tf)
        causal = MarketWindowLoader(provider=bulk).history_as_of(
            inst, tf, start, DECISION, "snap"
        )
        assert causal.candles
        # The engine keeps the newest ``_buffer_cap`` bars (same count as the
        # streamed path); that tail is exactly the causal window's tail.
        assert tuple(served.candles) == causal.candles[-engine._buffer_cap :], tf


def test_forming_bar_is_not_served(tmp_path):
    engine, _, _ = _engine(tmp_path)
    _, m1 = _served(engine, Timeframe.M1)
    # The 09:47 minute closes at 09:48: not available to a 09:47 decision.
    assert max(c.timestamp for c in m1.candles) == datetime(2026, 12, 1, 9, 46)
    _, m5 = _served(engine, Timeframe.M5)
    # The 09:45 bucket is still forming at 09:47.
    assert max(c.timestamp for c in m5.candles) == datetime(2026, 12, 1, 9, 40)


def test_scanner_never_sees_forming_bar(tmp_path):
    """T7 (named): neither the causal door (market_data side) nor the served
    scanner path may include the bar still forming at the decision instant."""
    engine, bulk, start = _engine(tmp_path)
    inst = Equity.of("NSE", "ITC")
    # Market-data side: the causal door clips to closed bars only.
    causal = MarketWindowLoader(provider=bulk).history_as_of(
        inst, Timeframe.M1, start, DECISION, "snap"
    )
    assert causal.candles
    assert max(c.timestamp for c in causal.candles) < DECISION
    # Served scanner path agrees (09:47 minute closes 09:48 — excluded).
    _, m1 = _served(engine, Timeframe.M1)
    assert max(c.timestamp for c in m1.candles) < DECISION
    _, m5 = _served(engine, Timeframe.M5)
    assert max(c.timestamp for c in m5.candles) < DECISION - timedelta(minutes=2)


def test_streamed_and_provider_paths_agree_on_an_indicator(tmp_path):
    """Same scan, same instant: the warm buffer and the provider path agree."""
    from tradex_domain import ScannerDefinition
    from tradex_domain.strategy import Condition

    inst = Equity.of("NSE", "ITC")
    definition = ScannerDefinition(
        universe=[inst],
        conditions=[Condition(name="rsi", params={"period": 14}, operator=">", threshold=-1)],
        timeframe=Timeframe.M5,
    )
    late = datetime(2026, 12, 8, 12, 0)
    provider_engine, _, _ = _engine(tmp_path, late)
    provider_value = provider_engine.run(definition)[0].indicator_values["rsi"]

    streamed = ScannerEngine(
        provider_engine._market, window_days=WINDOW_DAYS, as_of=late, min_call_interval=0.0
    )
    # The stream delivers every closed bar the provider path read.
    for candle in provider_engine._history(inst, Timeframe.M5).candles:
        streamed.consume(candle)
    streamed_value = streamed.run(definition)[0].indicator_values["rsi"]
    assert streamed_value == provider_value
