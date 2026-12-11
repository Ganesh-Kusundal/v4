from __future__ import annotations

from tradex_market_data.feed.snapshots import QuoteSnapshots


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds

def _payload(ltp: float = 100.0) -> dict:
    return {"instrument": "IDX:NIFTY", "ltp": ltp}


def test_fresh_inside_ttl_then_gone() -> None:
    clock = FakeClock(10.0)
    snapshots = QuoteSnapshots(ttl=2.0, max_stale=30.0, clock=clock)
    stored = snapshots.put(_payload(), source="stream")
    assert stored == {"instrument": "IDX:NIFTY", "ltp": 100.0, "source": "stream", "stale": False}
    assert snapshots.fresh("IDX:NIFTY") is stored
    clock.advance(2.0)
    assert snapshots.fresh("IDX:NIFTY") is stored
    clock.advance(0.1)
    assert snapshots.fresh("IDX:NIFTY") is None


def test_stale_is_stamped_with_its_age() -> None:
    clock = FakeClock(10.0)
    snapshots = QuoteSnapshots(ttl=1.0, max_stale=30.0, clock=clock)
    snapshots.put(_payload(), source="rest")
    clock.advance(12.5)
    assert snapshots.fresh("IDX:NIFTY") is None
    assert snapshots.stale("IDX:NIFTY") == {
        "instrument": "IDX:NIFTY",
        "ltp": 100.0,
        "source": "rest",
        "stale": True,
        "age_seconds": 12.5,
    }
    clock.advance(18.0)
    assert snapshots.stale("IDX:NIFTY") is None


def test_zero_budget_disables_both_reads() -> None:
    snapshots = QuoteSnapshots(ttl=0.0, max_stale=0.0)
    snapshots.put(_payload(), source="rest")
    assert snapshots.fresh("IDX:NIFTY") is None
    assert snapshots.stale("IDX:NIFTY") is None


def test_newest_wins_and_unknown_is_none() -> None:
    snapshots = QuoteSnapshots(ttl=60.0, max_stale=60.0)
    snapshots.put(_payload(100.0), source="rest")
    snapshots.put(_payload(101.0), source="stream")
    assert snapshots.fresh("IDX:NIFTY")["ltp"] == 101.0
    assert snapshots.fresh("NSE:RELIANCE") is None
