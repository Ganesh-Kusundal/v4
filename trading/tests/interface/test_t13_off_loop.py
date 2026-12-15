"""Task 13 (A): sync lake/broker work must not run on the event loop.

Behavioural heartbeat proofs mirroring
``interfaces/tests/test_chart_backtest_off_loop.py``: a fake parquet/broker
call parks on a ``threading.Event`` that only a heartbeat task on the *same*
loop can release. If the handler runs the sync call inline, the loop is
wedged, the heartbeat never ticks, the fake times out on its own thread
clock, and the recorded tick delta is zero. If the handler offloads with
``asyncio.to_thread`` the heartbeat ticks while the fake is parked.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")
httpx = pytest.importorskip("httpx")

from tradex_interfaces.fastapi_app import create_app  # noqa: E402
from tradex_interfaces.routes import stream_indicators as si  # noqa: E402

_BUDGET = 5.0


@pytest.fixture(autouse=True)
def _hermetic_workspace_db(monkeypatch, tmp_path):
    monkeypatch.setenv("TRADEX_WORKSPACE_DB", str(tmp_path / "workspace.sqlite"))


class _Heartbeat:
    def __init__(self) -> None:
        self.ticks = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self.observed: list[int] = []

    async def run(self) -> None:
        while not self.entered.is_set():
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.ticks += 1
        self.release.set()

    def park(self) -> None:
        before = self.ticks
        self.entered.set()
        self.release.wait(_BUDGET)
        self.observed.append(self.ticks - before)


async def _get(app, path: str, **kwargs):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.get(path, **kwargs)




def test_broker_account_call_leaves_event_loop_free() -> None:
    beat = _Heartbeat()

    class _FakeBroker:
        def get_account(self):
            beat.park()
            money = SimpleNamespace(amount=100, currency="INR")
            return SimpleNamespace(balance=money, margin=money, equity=money)

    session = SimpleNamespace(broker=_FakeBroker())

    async def scenario():
        task = asyncio.create_task(beat.run())
        try:
            return await _get(create_app(session=session), "/api/portfolio")
        finally:
            await task

    response = asyncio.run(scenario())

    assert beat.observed, "broker.get_account was never called"
    assert beat.observed[0] > 0, (
        "GET /api/portfolio ran the sync broker REST call on the event loop"
    )
    assert response.status_code == 200, response.text


def test_ensure_loaded_does_not_wait_for_slow_lake_read(monkeypatch) -> None:
    """The push path must not join the tail-load thread on the loop."""
    def _slow_load(*_a):
        time.sleep(0.4)
        return [
            {"time": 1, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0}
        ]

    monkeypatch.setattr(si, "_load_datalake_tail", _slow_load)
    tails = si.IndicatorTailCache()
    started = time.monotonic()
    tail = tails.ensure_loaded(("NSE:T13", "1m"), 1788267000)
    elapsed = time.monotonic() - started
    assert elapsed < 0.2, f"ensure_loaded blocked the caller for {elapsed:.2f}s"
    assert tail.bars == [], "cold load must degrade to empty tail, not block"
    # The abandoned load still publishes asynchronously for the next push.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and tails.stats()["loads"] < 1:
        time.sleep(0.01)
    assert tails.stats()["loads"] == 1
