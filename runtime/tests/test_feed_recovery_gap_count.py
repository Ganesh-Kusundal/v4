"""Recovery gap count: session minutes only, and per instrument.

Wave 2 / W2-runtime. Two defects, each pinned here:

1. ``_missing_between`` counted wall-clock buckets, so a window crossing an
   overnight gap or a weekend always read as hundreds of missing bars.
2. The per-instrument counts were summed against one ``max_missing_bars``
   allowance, which shrank with universe size.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.value_objects import Price, Quantity
from tradex_market_data.feed.readiness import FeedSupervisor
from tradex_market_data.feed.recovery import FeedRecoveryCoordinator


def _candle(inst: Equity, wall: datetime) -> Candle:
    p = Price(value=Decimal("100"))
    return Candle(
        instrument=inst,
        timeframe=Timeframe.M1,
        ohlc=OHLC(open=p, high=p, low=p, close=p),
        volume=Quantity(value=Decimal("1")),
        timestamp=wall,  # naive IST, the lake shape
    )


class _Feed:
    def __init__(self, instruments) -> None:
        self.supervisor = FeedSupervisor()
        self._instruments = tuple(instruments)
        self.supervisor.connected()
        self.supervisor.recovery_started()

    def snapshot_instruments(self):
        return self._instruments


class _Provider:
    def __init__(self, by_instrument) -> None:
        self._by = by_instrument

    def fetch_bars(self, instrument, timeframe, start, end):  # noqa: ANN001
        return self._by[instrument.instrument_id]


def _recover(by_wall, now):
    insts = [Equity.of("NSE", s) for s in by_wall]
    feed = _Feed(insts)
    bars = {
        i.instrument_id: [_candle(i, w) for w in walls]
        for i, walls in zip(insts, by_wall.values())
    }
    coordinator = FeedRecoveryCoordinator(
        feed,
        supervisor=feed.supervisor,
        history_provider=_Provider(bars),
        clock=lambda: now,
    )
    return coordinator.recover()


def _minutes(start: datetime, n: int) -> list[datetime]:
    return [start + timedelta(minutes=i) for i in range(n)]


def test_overnight_and_weekend_gap_is_not_missing_bars() -> None:
    # Fri 2026-09-25 close tail, then Mon 09-28 open: no session minute is absent.
    walls = [datetime(2026, 9, 25, 15, 28), datetime(2026, 9, 25, 15, 29)] + _minutes(
        datetime(2026, 9, 28, 9, 15), 5
    )
    # 09:20 IST Monday expressed in the clock's tz-naive-as-IST... the clock
    # is a real instant: 09:20 IST == 03:50 UTC.
    from datetime import UTC

    now = datetime(2026, 9, 28, 3, 50, tzinfo=UTC)
    outcome = _recover({"RELIANCE": walls}, now)
    assert outcome.ok is True, outcome.error
    assert outcome.missing_bars == 0


def test_allowance_is_per_instrument_not_summed() -> None:
    from datetime import UTC

    # Each symbol misses 10 session bars (09:16..09:25): 30 total > 20.
    gapped = [datetime(2026, 9, 28, 9, 15), datetime(2026, 9, 28, 9, 26)]
    now = datetime(2026, 9, 28, 3, 57, tzinfo=UTC)  # 09:27 IST
    outcome = _recover({"AAA": gapped, "BBB": gapped, "CCC": gapped}, now)
    assert outcome.ok is True, outcome.error


def test_one_instrument_over_the_allowance_still_refuses() -> None:
    from datetime import UTC

    ok = [datetime(2026, 9, 28, 9, 15), datetime(2026, 9, 28, 9, 26)]
    bad = [datetime(2026, 9, 28, 9, 15), datetime(2026, 9, 28, 9, 37)]  # 21 missing
    now = datetime(2026, 9, 28, 4, 8, tzinfo=UTC)  # 09:38 IST
    outcome = _recover({"AAA": ok, "BBB": bad}, now)
    assert outcome.ok is False


def test_a_2027_exchange_holiday_is_not_missing_bars() -> None:
    from datetime import UTC

    # Tue 2027-03-09 close tail, Wed 03-10 shut (Id-Ul-Fitr), then Thu 03-11 open.
    walls = [datetime(2027, 3, 9, 15, 28), datetime(2027, 3, 9, 15, 29)] + _minutes(
        datetime(2027, 3, 11, 9, 15), 5
    )
    now = datetime(2027, 3, 11, 3, 50, tzinfo=UTC)  # 09:20 IST
    outcome = _recover({"RELIANCE": walls}, now)
    assert outcome.ok is True, outcome.error
    assert outcome.missing_bars == 0
