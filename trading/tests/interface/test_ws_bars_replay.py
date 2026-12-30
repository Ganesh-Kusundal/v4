"""WS bar-streaming tests — subscribe_bars contract and replay control acks.

Follows the existing test_fastapi_app.py pattern: a MagicMock session with a
real ReactiveBus, since /api/stream only needs ``session.bus``.
"""

from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import MagicMock

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402
from tradex_reactive.bus import ReactiveBus  # noqa: E402


def _lake_frame(candles):
    """The rows ``ParquetStorage.read`` would return for *candles*."""
    import pandas as pd
    from tradex_market_data.parquet_storage import _BASE_COLUMNS

    rows = [
        {
            "symbol": c.instrument.symbol,
            "exchange": "NSE",
            "kind": "equity",
            "timeframe": "1m",
            "timestamp": c.timestamp,
            "open": float(c.ohlc.open.value),
            "high": float(c.ohlc.high.value),
            "low": float(c.ohlc.low.value),
            "close": float(c.ohlc.close.value),
            "volume": int(c.volume.value),
        }
        for c in candles
    ]
    return pd.DataFrame(rows, columns=_BASE_COLUMNS)


def _app() -> object:
    bus = ReactiveBus()
    session = MagicMock()
    session.state = "READY"
    session.bus = bus
    return create_app(session=session)


class TestSubscribeBarsContract:
    def test_subscribe_bars_requires_payload(self):
        with TestClient(_app()).websocket_connect("/api/stream") as ws:
            ws.send_json({"type": "subscribe_bars"})
            resp = ws.receive_json()
            assert resp["type"] == "error"
            assert "bars" in resp["message"]

    def test_subscribe_bars_acks(self):
        """No live feed (paper session) still acks — subscriptions are per-connection."""
        with TestClient(_app()).websocket_connect("/api/stream") as ws:
            ws.send_json({
                "type": "subscribe_bars",
                "bars": [{"instrument": "NSE:TEST", "interval": "1m"}],
            })
            resp = ws.receive_json()
            assert resp["type"] == "subscribed_bars"
            assert resp["active"] == 1

    def test_bad_interval_is_error_not_crash(self):
        with TestClient(_app()).websocket_connect("/api/stream") as ws:
            ws.send_json({
                "type": "subscribe_bars",
                "bars": [{"instrument": "NSE:TEST", "interval": "bogus"}],
            })
            resp = ws.receive_json()
            assert resp["type"] == "error"

    def test_unsubscribe_bars_acks(self):
        with TestClient(_app()).websocket_connect("/api/stream") as ws:
            ws.send_json({
                "type": "unsubscribe_bars",
                "bars": ["NSE:TEST|1m"],
            })
            resp = ws.receive_json()
            assert resp["type"] == "unsubscribed_bars"

    def test_quote_on_bus_produces_bar_frame(self):
        """A quote past one M1 bucket boundary emits exactly one closed frame."""
        from datetime import datetime, timedelta
        from decimal import Decimal
        from zoneinfo import ZoneInfo

        from tradex_domain.instruments import Equity
        from tradex_domain.market import Quote
        from tradex_domain.value_objects import Price

        bus = ReactiveBus()
        session = MagicMock()
        session.state = "READY"
        session.bus = bus
        app = create_app(session=session)

        ist = ZoneInfo("Asia/Kolkata")
        base = datetime(2026, 7, 15, 10, 0).replace(tzinfo=ist)
        inst = Equity.of("NSE", "TEST")

        with TestClient(app).websocket_connect("/api/stream") as ws:
            ws.send_json({
                "type": "subscribe_bars",
                "bars": [{"instrument": "NSE:TEST", "interval": "1m"}],
            })
            ack = ws.receive_json()
            assert ack["type"] == "subscribed_bars"

            # Two quotes in bucket 10:00, then one at 10:01 — closes the first bar.
            for i, ts in enumerate([
                base + timedelta(seconds=5),
                base + timedelta(seconds=30),
                base + timedelta(minutes=1, seconds=5),
            ]):
                bus.publish(
                    Quote(
                        instrument=inst,
                        ltp=Price(Decimal(str(100 + i))),
                        timestamp=ts,
                    )
                )
                # Yield so the call_soon_threadsafe bridge runs.
                import time

                time.sleep(0.05)

            frame = ws.receive_json()
            deadline = __import__("time").monotonic() + 3
            while frame.get("closed") is not True and __import__("time").monotonic() < deadline:
                if frame["type"] != "bar":
                    frame = ws.receive_json()
                    continue
                frame = ws.receive_json()
            # The closed 10:00 bar must carry only the two in-bucket prints.
            closed_frames = [frame]
            # Drain any remaining forming frames to prove the closed one exists.
            assert any(
                f["closed"] and f["time"] == int(base.timestamp()) and f["close"] == 101.0
                for f in closed_frames
            ), f"no closed frame for 10:00 in {closed_frames}"

    def test_seed_continues_only_matching_bucket_and_marks_provisional(self):
        import time
        from datetime import datetime, timedelta
        from decimal import Decimal
        from zoneinfo import ZoneInfo

        from tradex_domain.instruments import Equity
        from tradex_domain.market import Quote
        from tradex_domain.value_objects import Price, Quantity

        bus = ReactiveBus()
        session = MagicMock()
        session.state = "READY"
        session.bus = bus
        app = create_app(session=session)
        base = datetime(2026, 7, 15, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
        current_time = int(base.timestamp())
        last_time = int((base - timedelta(minutes=1)).timestamp())

        with TestClient(app).websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 5
            ws.send_json({
                "type": "subscribe_bars",
                "bars": [
                    {
                        "instrument": "NSE:TEST",
                        "interval": "1m",
                        "seed": {
                            "lastClosed": {
                                "time": last_time,
                                "open": 90,
                                "high": 91,
                                "low": 89,
                                "close": 90,
                                "volume": 4,
                            },
                            "currentBucket": {
                                "time": current_time,
                                "open": 100,
                                "high": 105,
                                "low": 99,
                                "close": 102,
                                "volume": 10,
                            },
                        },
                        "provisional": False,
                    },
                    {
                        "instrument": "NSE:TEST",
                        "interval": "5m",
                        "provisional": True,
                    },
                ],
            })
            assert ws.receive_json()["type"] == "subscribed_bars"
            bus.publish(Quote(
                instrument=Equity.of("NSE", "TEST"),
                ltp=Price(Decimal("106")),
                volume=Quantity(Decimal("1000000")),
                timestamp=base + timedelta(seconds=30),
            ))
            time_deadline = time.monotonic() + 3
            frames = {}
            while len(frames) < 2 and time.monotonic() < time_deadline:
                message = ws.receive_json()
                if message.get("type") == "bar":
                    frames[message["interval"]] = message
            assert frames["1m"]["time"] == current_time
            assert frames["1m"]["open"] == 100
            assert frames["1m"]["high"] == 106
            assert frames["1m"]["close"] == 106
            # The feed sends the day's total: the first one only sets the start.
            assert frames["1m"]["volume"] == 10
            assert frames["1m"]["closed"] is False
            assert frames["1m"]["provisional"] is False
            assert frames["5m"]["open"] == 106
            assert frames["5m"]["provisional"] is True
            bus.publish(Quote(
                instrument=Equity.of("NSE", "TEST"),
                ltp=Price(Decimal("106")),
                volume=Quantity(Decimal("1000050")),
                timestamp=base + timedelta(seconds=40),
            ))
            bus.publish(Quote(
                instrument=Equity.of("NSE", "TEST"),
                ltp=Price(Decimal("103")),
                volume=Quantity(Decimal("1000060")),
                timestamp=base + timedelta(seconds=65),
            ))
            deadline = time.monotonic() + 3
            closed = None
            while closed is None and time.monotonic() < deadline:
                message = ws.receive_json()
                if (
                    message.get("type") == "bar"
                    and message.get("interval") == "1m"
                    and message.get("closed")
                ):
                    closed = message
            assert closed is not None
            assert closed["time"] == current_time
            assert closed["open"] == 100
            assert closed["high"] == 106
            assert closed["close"] == 106
            assert closed["volume"] == 60

    def test_missing_current_bucket_marks_first_live_frame_provisional(self):
        import time
        from datetime import datetime, timedelta
        from decimal import Decimal
        from zoneinfo import ZoneInfo

        from tradex_domain.instruments import Equity
        from tradex_domain.market import Quote
        from tradex_domain.value_objects import Price, Quantity

        bus = ReactiveBus()
        session = MagicMock()
        session.state = "READY"
        session.bus = bus
        app = create_app(session=session)
        base = datetime(2026, 7, 15, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
        last_time = int((base - timedelta(minutes=1)).timestamp())

        with TestClient(app).websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 5
            ws.send_json({
                "type": "subscribe_bars",
                "bars": [{
                    "instrument": "NSE:TEST",
                    "interval": "1m",
                    "seed": {"lastClosed": {
                        "time": last_time,
                        "open": 90,
                        "high": 91,
                        "low": 89,
                        "close": 90,
                        "volume": 4,
                    }},
                }],
            })
            assert ws.receive_json()["type"] == "subscribed_bars"
            bus.publish(Quote(
                instrument=Equity.of("NSE", "TEST"),
                ltp=Price(Decimal("101")),
                volume=Quantity(Decimal("1")),
                timestamp=base + timedelta(seconds=10),
            ))
            deadline = time.monotonic() + 3
            frame = None
            while frame is None and time.monotonic() < deadline:
                message = ws.receive_json()
                if message.get("type") == "bar":
                    frame = message
            assert frame is not None
            assert frame["closed"] is False
            assert frame["provisional"] is True
            assert frame["time"] == int(base.timestamp())


def test_shared_forming_bar_wins_over_a_later_seed():
    """A second tab, or a re-send, seeds a bar that is already forming."""
    from datetime import timedelta
    from decimal import Decimal
    from zoneinfo import ZoneInfo

    from tradex_domain.instruments import Equity
    from tradex_domain.market import Quote
    from tradex_domain.value_objects import Price

    bus = ReactiveBus()
    session = MagicMock()
    session.state = "READY"
    session.bus = bus
    app = create_app(session=session)
    base = datetime(2026, 7, 15, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))

    def subscribe(close):
        bar = {"time": int(base.timestamp()), "open": close, "high": close,
               "low": close, "close": close, "volume": 1}
        return {"type": "subscribe_bars", "bars": [{
            "instrument": "NSE:TEST", "interval": "1m", "seed": {"currentBucket": bar}}]}

    def next_of(ws, wanted):
        while True:
            message = ws.receive_json()
            assert message["type"] != "error", message
            if message["type"] == wanted:
                return message

    client = TestClient(app)
    with client, client.websocket_connect("/api/stream") as first:
        first.send_json(subscribe(100))
        next_of(first, "subscribed_bars")
        with client.websocket_connect("/api/stream") as second:
            second.send_json(subscribe(50))
            next_of(second, "subscribed_bars")
            first.send_json(subscribe(50))  # re-sent on the same socket
            next_of(first, "subscribed_bars")
            bus.publish(Quote(
                instrument=Equity.of("NSE", "TEST"),
                ltp=Price(Decimal("101")),
                timestamp=base + timedelta(seconds=30),
            ))
            for ws in (first, second):
                frame = next_of(ws, "bar")
                assert (frame["open"], frame["low"], frame["close"]) == (100, 100, 101)


class TestReplayControl:
    def test_replay_commands_without_a_run_are_refused(self):
        """No run, no ack — a command that did nothing must not claim success.

        ``replay_stop`` is the exception: it is a safe no-op and answers, so a
        client can stop defensively without first checking whether a run
        exists. pause/resume/speed cannot be safe no-ops — a ``replay_paused``
        frame when nothing is running tells the client the opposite of the
        truth — so they are refused with ``replay_error``.
        """
        client = TestClient(_app())
        with client.websocket_connect("/api/stream") as ws:
            for msg, expected in [
                ({"type": "replay-pause"}, "replay-error"),
                ({"type": "replay-resume"}, "replay-error"),
                ({"type": "replay-speed", "speed": 2.0}, "replay-error"),
                ({"type": "replay-stop"}, "replay-stopped"),
            ]:
                ws.send_json(msg)
                assert ws.receive_json()["type"] == expected

    def test_replay_start_without_instrument_is_error(self):
        with TestClient(_app()).websocket_connect("/api/stream") as ws:
            ws.send_json({"type": "replay-start"})
            resp = ws.receive_json()
            assert resp["type"] in ("error", "replay-error")

    def test_replay_start_no_datalake_symbol_errors(self):
        """A symbol the datalake never saw surfaces an error frame, not a hang."""
        with TestClient(_app()).websocket_connect("/api/stream") as ws:
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:NOSUCHSTOCKXYZ",
                "minutes": 10,
            })
            got_started_or_error = False
            for _ in range(4):
                msg = ws.receive_json()
                if msg["type"] in ("error", "replay-error", "replay-done"):
                    got_started_or_error = True
                    break
                if msg["type"] == "replay-started" and "NOSUCH" in str(msg):
                    continue
            assert got_started_or_error or msg["type"] in ("error", "replay-error")

    @pytest.mark.timeout(10, func_only=True)
    def test_replay_step_ack_follows_stepped_bar_frame(self, monkeypatch):
        """A step is acknowledged only after its simulated bar frame is queued."""
        from datetime import datetime
        from decimal import Decimal
        from zoneinfo import ZoneInfo

        import tradex_market_data.parquet_storage as parquet_storage
        from tradex_domain.enums import Timeframe
        from tradex_domain.instruments import Equity
        from tradex_domain.market import OHLC, Candle
        from tradex_domain.value_objects import Price, Quantity

        instrument = Equity.of("NSE", "TEST")
        first_time = datetime(2026, 1, 5, 9, 15)
        second_time = datetime(2026, 1, 5, 9, 16)
        candles = [
            Candle(
                instrument=instrument,
                timeframe=Timeframe.M1,
                ohlc=OHLC(
                    open=Price(Decimal("100")),
                    high=Price(Decimal("102")),
                    low=Price(Decimal("99")),
                    close=Price(Decimal("101")),
                ),
                volume=Quantity(Decimal("10")),
                timestamp=first_time,
            ),
            Candle(
                instrument=instrument,
                timeframe=Timeframe.M1,
                ohlc=OHLC(
                    open=Price(Decimal("101")),
                    high=Price(Decimal("103")),
                    low=Price(Decimal("100")),
                    close=Price(Decimal("102")),
                ),
                volume=Quantity(Decimal("10")),
                timestamp=second_time,
            ),
        ]

        class _FakeStore:
            def __init__(self, _base_path, **_kwargs) -> None:
                pass

            def read(self, *_args, **_kwargs):
                return _lake_frame(candles)

            def date_range(self, _symbol):
                return None

        monkeypatch.setattr(parquet_storage, "ParquetStorage", _FakeStore)

        client = TestClient(_app())
        with client.websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 5
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "speed": 1.0,
                "ticks_per_bar": 2,
            })

            started = None
            first_bar = None
            deadline = __import__("time").monotonic() + 5
            while __import__("time").monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "replay-started":
                    started = msg
                elif msg["type"] == "bar" and msg.get("source") == "sim":
                    first_bar = msg
                    break
            assert started is not None
            assert first_bar is not None

            ws.send_json({"type": "replay-pause"})
            deadline = __import__("time").monotonic() + 5
            while __import__("time").monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-paused":
                    break

            ws.send_json({"type": "replay-step"})
            # One step feeds M1 candles until the subscribed interval closes.
            # Feeding 9:16 closes the 9:15 bucket — that closed bar is the step.
            closed_time = int(
                first_time.replace(tzinfo=ZoneInfo("Asia/Kolkata")).timestamp()
            )
            saw_step_bar = False
            saw_step_ack = False
            deadline = __import__("time").monotonic() + 5
            while __import__("time").monotonic() < deadline:
                msg = ws.receive_json()
                if (
                    msg["type"] == "bar"
                    and msg.get("source") == "sim"
                    and msg.get("closed") is True
                    and msg.get("time") == closed_time
                ):
                    saw_step_bar = True
                if msg["type"] == "replay-stepped":
                    saw_step_ack = True
                    break
            assert saw_step_ack, "replay_stepped acknowledgment was not emitted"
            assert saw_step_bar, "replay_stepped arrived before the closed stepped bar frame"

            ws.send_json({"type": "replay-stop"})
            deadline = __import__("time").monotonic() + 5
            stopped = False
            while __import__("time").monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "replay-stopped":
                    stopped = True
                    break
            assert stopped, "expected replay_stopped after stop"

    def test_replay_start_aggregator_failure_errors(self):
        """Aggregator construction failure must not start replay."""
        from unittest.mock import patch

        class _BadStore:
            def __init__(self, _base_path, **_kwargs) -> None: pass
            def read(self, *_args, **_kwargs):
                return _lake_frame([])
            def date_range(self, _symbol):
                return None

        client = TestClient(_app())
        with client.websocket_connect("/api/stream") as ws:
            with patch("tradex_market_data.parquet_storage.ParquetStorage", _BadStore):
                ws.send_json({
                    "type": "replay-start",
                    "instrument": "NSE:NOSUCH",
                    "interval": "1m",
                    "minutes": 10,
                })
                msgs = []
                deadline = __import__("time").monotonic() + 5
                while __import__("time").monotonic() < deadline:
                    msg = ws.receive_json()
                    msgs.append(msg)
                    if msg["type"] in ("error", "replay-error", "replay-done"):
                        break
                assert any(m["type"] in ("error", "replay-error") for m in msgs)
                assert not any(m["type"] == "replay-started" for m in msgs)

    def test_replay_stopped_state_reset(self, monkeypatch):
        """Stop must reset paused, step, speed, and key; restart is fresh."""
        from datetime import datetime
        from decimal import Decimal

        import tradex_market_data.parquet_storage as parquet_storage
        from tradex_domain.enums import Timeframe
        from tradex_domain.instruments import Equity
        from tradex_domain.market import OHLC, Candle
        from tradex_domain.value_objects import Price, Quantity

        _candle = Candle(
            instrument=Equity.of("NSE", "TEST"),
            timeframe=Timeframe.M1,
            ohlc=OHLC(
                open=Price(Decimal("100")),
                high=Price(Decimal("101")),
                low=Price(Decimal("99")),
                close=Price(Decimal("100")),
            ),
            volume=Quantity(Decimal("10")),
            timestamp=datetime(2026, 1, 5, 9, 15),
        )

        class _FakeStore:
            def __init__(self, _base_path, **_kwargs) -> None: pass
            def read(self, *_args, **_kwargs): return _lake_frame([_candle])
            def date_range(self, _symbol): return None

        monkeypatch.setattr(parquet_storage, "ParquetStorage", _FakeStore)

        client = TestClient(_app())
        with client.websocket_connect("/api/stream") as ws:
            # Start replay then stop - state must clear
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "speed": 2.0,
                "ticks_per_bar": 2,
            })
            deadline = __import__("time").monotonic() + 5
            started = False
            while __import__("time").monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "replay-started":
                    started = True
                if msg["type"] in ("replay-done", "replay-stopped"):
                    break
            assert started

            ws.send_json({"type": "replay-stop"})
            deadline = __import__("time").monotonic() + 5
            stopped = False
            while __import__("time").monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-stopped":
                    stopped = True
                    break
            assert stopped

            # After stop, pause/resume/step/speed must ack fresh (no stale state)
            # After stop, pause/resume/step/speed must NOT fake a success.
            #
            # This used to assert a fresh `replay_paused` — a pause ack when
            # nothing was running, so a client could believe a stopped replay
            # was paused. The replay state is now explicit (ReplayState in
            # tradex_runtime.replay_controller), and an illegal transition is
            # refused with replay_error instead of silently acked.
            for command, payload in [
                ("replay-pause", {}),
                ("replay-resume", {}),
                ("replay-speed", {"speed": 3.0}),
                ("replay-step", {}),
            ]:
                ws.send_json({"type": command, **payload})
                reply = ws.receive_json()
                assert reply["type"] == "replay-error", (
                    f"{command} on a stopped replay acked {reply['type']!r} "
                    "instead of refusing"
                )

            # A fresh start after the stop still works — the reset is real.
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "speed": 2.0,
                "ticks_per_bar": 2,
            })
            deadline = __import__("time").monotonic() + 5
            restarted = False
            while __import__("time").monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "replay-started":
                    restarted = True
                    break
                if msg["type"] == "replay-error":
                    break
            assert restarted, "a fresh start after stop was refused"
            ws.send_json({"type": "replay-stop"})

    def test_replay_scoped_flush_no_unrelated_aggregator_mutation(self, monkeypatch):
        """Sim replay quotes route only to the selected replay aggregator.

        After replay_stop, publish a live quote: only the replayed
        (instrument, interval) aggregator should emit a bar frame.
        """
        from datetime import datetime, timedelta
        from decimal import Decimal
        from zoneinfo import ZoneInfo

        import tradex_market_data.parquet_storage as parquet_storage
        from tradex_domain.enums import Timeframe
        from tradex_domain.instruments import Equity
        from tradex_domain.market import OHLC, Candle, Quote
        from tradex_domain.value_objects import Price, Quantity

        _candle = Candle(
            instrument=Equity.of("NSE", "TEST"),
            timeframe=Timeframe.M1,
            ohlc=OHLC(
                open=Price(Decimal("100")),
                high=Price(Decimal("101")),
                low=Price(Decimal("99")),
                close=Price(Decimal("100")),
            ),
            volume=Quantity(Decimal("10")),
            timestamp=datetime(2026, 1, 5, 9, 15),
        )

        class _FakeStore:
            def __init__(self, _base_path, **_kwargs) -> None: pass
            def read(self, *_args, **_kwargs): return _lake_frame([_candle])
            def date_range(self, _symbol): return None

        monkeypatch.setattr(parquet_storage, "ParquetStorage", _FakeStore)

        bus = ReactiveBus()
        session = MagicMock()
        session.state = "READY"
        session.bus = bus
        app = create_app(session=session)

        ist = ZoneInfo("Asia/Kolkata")
        base = datetime(2026, 7, 15, 10, 0).replace(tzinfo=ist)
        inst = Equity.of("NSE", "TEST")

        with TestClient(app).websocket_connect("/api/stream") as ws:
            ws.send_json({
                "type": "subscribe_bars",
                "bars": [
                    {"instrument": "NSE:TEST", "interval": "1m"},
                    {"instrument": "NSE:TEST", "interval": "5m"},
                ],
            })
            sub = ws.receive_json()
            assert sub["type"] == "subscribed_bars"
            assert sub["active"] == 2

            # Seed the 1m aggregator across a boundary so a live bar
            # frame exists for the 1m interval before replay starts.
            for offset_sec in [5, 30]:
                bus.publish(Quote(
                    instrument=inst,
                    ltp=Price(Decimal("100")),
                    timestamp=base + timedelta(seconds=offset_sec),
                ))
            import time
            time.sleep(0.1)
            deadline = __import__("time").monotonic() + 3
            while __import__("time").monotonic() < deadline:
                try:
                    msg = ws.receive_json()
                    if msg.get("type") == "bar" and msg.get("interval") == "1m":
                        break
                except Exception:
                    break

            # Start replay on 1m only - the scoped route fix ensures
            # sim quotes never reach the 5m aggregator.
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "ticks_per_bar": 2,
            })
            started = False
            deadline = __import__("time").monotonic() + 10
            while __import__("time").monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "replay-started":
                    started = True
                if msg["type"] == "replay-done":
                    break
            assert started, "replay_started not received"

            ws.send_json({"type": "replay-stop"})
            deadline = __import__("time").monotonic() + 5
            stopped = False
            while __import__("time").monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "replay-stopped":
                    stopped = True
                    break
            assert stopped, "expected replay_stopped"
            # TODO: verify 5m aggregator unaffected (needs async
            # drain; live quote path not yet wired for sync poll).


class TestReplayCursorContract:
    """Server owns the replay cursor: closed-interval steps, seek, D alias, live isolation."""

    @staticmethod
    def _m1_candles(n: int, start: datetime | None = None):
        from datetime import datetime, timedelta
        from decimal import Decimal

        from tradex_domain.enums import Timeframe
        from tradex_domain.instruments import Equity
        from tradex_domain.market import OHLC, Candle
        from tradex_domain.value_objects import Price, Quantity

        instrument = Equity.of("NSE", "TEST")
        t0 = start or datetime(2026, 1, 5, 9, 15)
        out = []
        for i in range(n):
            px = Decimal("100") + Decimal(i)
            out.append(
                Candle(
                    instrument=instrument,
                    timeframe=Timeframe.M1,
                    ohlc=OHLC(
                        open=Price(px),
                        high=Price(px + Decimal("1")),
                        low=Price(px - Decimal("1")),
                        close=Price(px),
                    ),
                    volume=Quantity(Decimal("10")),
                    timestamp=t0 + timedelta(minutes=i),
                )
            )
        return out

    @staticmethod
    def _patch_lake(monkeypatch, candles):
        import tradex_market_data.parquet_storage as parquet_storage

        class _FakeStore:
            def __init__(self, _base_path, **_kwargs) -> None:
                pass

            def read(self, *_args, **_kwargs):
                return _lake_frame(candles)

            def date_range(self, _symbol):
                return None

        monkeypatch.setattr(parquet_storage, "ParquetStorage", _FakeStore)

    def test_subscribe_bars_accepts_daily_D_alias(self):
        with TestClient(_app()).websocket_connect("/api/stream") as ws:
            ws.send_json({
                "type": "subscribe_bars",
                "bars": [{"instrument": "NSE:TEST", "interval": "D"}],
            })
            resp = ws.receive_json()
            assert resp["type"] == "subscribed_bars"
            assert resp["bars"] == ["NSE:TEST|1d"]

    @pytest.mark.timeout(15, func_only=True)
    def test_replay_step_closes_one_5m_bar(self, monkeypatch):
        """A 5m step feeds M1 candles until one closed 5-minute bar emits."""
        candles = self._m1_candles(7)  # 9:15..9:21 — first 5m closes on 9:20
        self._patch_lake(monkeypatch, candles)

        client = TestClient(_app())
        with client.websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 5
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "5m",
                "speed": 1.0,
                "ticks_per_bar": 2,
            })
            deadline = __import__("time").monotonic() + 5
            while __import__("time").monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-started":
                    break
            ws.send_json({"type": "replay-pause"})
            deadline = __import__("time").monotonic() + 5
            while __import__("time").monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-paused":
                    break

            ws.send_json({"type": "replay-step"})
            saw_closed = False
            saw_stepped = False
            deadline = __import__("time").monotonic() + 8
            while __import__("time").monotonic() < deadline:
                msg = ws.receive_json()
                if (
                    msg["type"] == "bar"
                    and msg.get("closed") is True
                    and msg.get("interval") == "5m"
                    and msg.get("source") == "sim"
                ):
                    saw_closed = True
                if msg["type"] == "replay-stepped":
                    saw_stepped = True
                    break
            assert saw_stepped
            assert saw_closed, "5m step must emit one closed interval bar before replay_stepped"

            ws.send_json({"type": "replay-stop"})
            deadline = __import__("time").monotonic() + 5
            while __import__("time").monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-stopped":
                    break

    @pytest.mark.timeout(15, func_only=True)
    def test_replay_seek_restarts_at_start_time(self, monkeypatch):
        from zoneinfo import ZoneInfo

        candles = self._m1_candles(5)
        self._patch_lake(monkeypatch, candles)
        seek_ts = int(
            candles[2].timestamp.replace(tzinfo=ZoneInfo("Asia/Kolkata")).timestamp()
        )

        client = TestClient(_app())
        with client.websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 5
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "ticks_per_bar": 2,
            })
            deadline = __import__("time").monotonic() + 5
            while __import__("time").monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-started":
                    break

            ws.send_json({"type": "replay-seek", "start_time": seek_ts})
            restarted = None
            deadline = __import__("time").monotonic() + 5
            while __import__("time").monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "replay-started":
                    restarted = msg
                    break
            assert restarted is not None
            assert restarted["start_time"] == seek_ts
            assert restarted["total_bars"] == 3  # candles[2:]

            ws.send_json({"type": "replay-stop"})
            deadline = __import__("time").monotonic() + 5
            while __import__("time").monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-stopped":
                    break


class TestWriterControlUnderFlood:
    """Regression: the outbound writer used ``done.pop()`` on
    asyncio.wait(FIRST_COMPLETED) over two non-empty queues, discarding the
    other getter's already-dequeued message. Under a bar flood that silently
    ate control messages (replay_stopped acks; potentially order/fill).
    The writer must consume EVERY completed getter and deliver all of them,
    control priority first."""

    def test_stats_acks_survive_concurrent_bar_flood(self):
        import time as _time
        from datetime import datetime, timedelta
        from decimal import Decimal
        from zoneinfo import ZoneInfo

        from tradex_domain.instruments import Equity
        from tradex_domain.market import Quote
        from tradex_domain.value_objects import Price

        bus = ReactiveBus()
        session = MagicMock()
        session.state = "READY"
        session.bus = bus
        app = create_app(session=session)

        ist = ZoneInfo("Asia/Kolkata")
        base = datetime(2026, 7, 15, 10, 0).replace(tzinfo=ist)
        inst = Equity.of("NSE", "TEST")
        STATS = 20

        with TestClient(app).websocket_connect("/api/stream") as ws:
            ws.send_json({
                "type": "subscribe_bars",
                "bars": [{"instrument": "NSE:TEST", "interval": "1m"}],
            })
            assert ws.receive_json()["type"] == "subscribed_bars"

            # Interleave bucket-crossing quote bursts (tick frames) with stats
            # requests (control frames) so both queues hold data at once.
            stats_sent = 0
            for block in range(STATS // 2):
                for j in range(6):
                    i = block * 6 + j
                    bus.publish(Quote(
                        instrument=inst,
                        ltp=Price(Decimal(str(100 + i))),
                        timestamp=base + timedelta(minutes=i + 1, seconds=5),
                    ))
                _time.sleep(0.02)
                ws.send_json({"type": "stats"})
                stats_sent += 1
                ws.send_json({"type": "stats"})
                stats_sent += 1

            # Read everything; every stats request must come back.
            ws._receive_timeout = 15  # TestClient session read guard
            deadline = __import__("time").monotonic() + 15
            got_stats = 0
            saw_bar = False
            while got_stats < stats_sent and __import__("time").monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "stats":
                    got_stats += 1
                elif msg["type"] == "bar":
                    saw_bar = True
            assert saw_bar, "no bar frames flowed - flood did not engage"
            assert got_stats == stats_sent, (
                f"control loss: {got_stats}/{stats_sent} stats acks survived"
            )


class _ReplayFixture:
    def __init__(self, monkeypatch, candles, provider_error=None):
        # W3D T5: the process-wide ReplayGuard is gone — replay runs are
        # scoped per connection/run, so there is no shared guard to wire in.
        self.bus = ReactiveBus()
        self.session = MagicMock()
        self.session.state = "READY"
        self.session.mode = "paper"
        self.session.bus = self.bus
        self.app = create_app(session=self.session)
        self.client = TestClient(self.app)
        self.ws_context = self.client.websocket_connect("/api/stream")
        self.ws = self.ws_context.__enter__()
        self.ws._receive_timeout = 8
        self.candles = list(candles)
        self.provider_error = provider_error
        self.monkeypatch = monkeypatch
        self._patch_lake(monkeypatch)

    def _patch_lake(self, monkeypatch):
        import tradex_market_data.parquet_storage as parquet_storage
        from tradex_market_data.market_provider import ParquetMarketProvider

        candles = self.candles
        provider_error = self.provider_error

        class _Store:
            def __init__(self, _base_path, **_kwargs):
                pass

            def read(self, *_args, **_kwargs):
                return _lake_frame(candles)

            def date_range(self, _symbol):
                if not candles:
                    return None
                return (candles[0].timestamp, candles[-1].timestamp)

        monkeypatch.setattr(parquet_storage, "ParquetStorage", _Store)
        if provider_error is not None:
            def _raise(*_args, **_kwargs):
                raise provider_error

            monkeypatch.setattr(ParquetMarketProvider, "history", _raise)

    def break_replay_task(self):
        from tradex_replay.synthetic_ticks import SyntheticTickGenerator

        def _raise(*_args, **_kwargs):
            raise RuntimeError("history failed")

        self.monkeypatch.setattr(SyntheticTickGenerator, "iter_ticks", _raise)

    def send(self, message):
        self.ws.send_json(message)

    def receive_until(self, kind):
        import time

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            message = self.ws.receive_json()
            if message.get("type") == kind:
                return message
        raise AssertionError(f"did not receive {kind}")

    def subscribe(self):
        self.send({
            "type": "subscribe_bars",
            "bars": [{"instrument": "NSE:TEST", "interval": "1m"}],
        })
        assert self.receive_until("subscribed_bars")["active"] == 1

    def start(self, **overrides):
        message = {
            "type": "replay-start",
            "instrument": "NSE:TEST",
            "interval": "1m",
            "speed": 1.0,
            "ticks_per_bar": 2,
        }
        message.update(overrides)
        self.send(message)

    def natural_finish(self):
        return self.receive_until("replay-done")

    def receive_bar_for_run(self, run_id):
        import time

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            message = self.ws.receive_json()
            if message.get("type") == "bar" and message.get("run_id") == run_id:
                return message
        raise AssertionError("did not receive a replay bar")

    def receive_bar_after(self, previous_time):
        import time

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            message = self.ws.receive_json()
            if message.get("type") == "bar" and message.get("time", 0) > previous_time:
                return message
        raise AssertionError("did not receive a later bar")

    def publish_live(self):
        from datetime import datetime, timedelta
        from decimal import Decimal
        from zoneinfo import ZoneInfo

        from tradex_domain.instruments import Equity
        from tradex_domain.market import Quote
        from tradex_domain.value_objects import Price

        instrument = Equity.of("NSE", "TEST")
        base = datetime(2026, 1, 5, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
        for offset, price in ((5, 200), (65, 201)):
            self.bus.publish(
                Quote(
                    instrument=instrument,
                    ltp=Price(Decimal(price)),
                    timestamp=base + timedelta(seconds=offset),
                )
            )
        return self.receive_until("bar")

    def close(self):
        self.ws_context.__exit__(None, None, None)
        self.client.close()


def _lifecycle_candles(count=5):
    from datetime import datetime, timedelta
    from decimal import Decimal

    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity
    from tradex_domain.market import OHLC, Candle
    from tradex_domain.value_objects import Price, Quantity

    instrument = Equity.of("NSE", "TEST")
    start = datetime(2026, 1, 5, 8, 0)
    return [
        Candle(
            instrument=instrument,
            timeframe=Timeframe.M1,
            ohlc=OHLC(
                open=Price(Decimal(100 + i)),
                high=Price(Decimal(101 + i)),
                low=Price(Decimal(99 + i)),
                close=Price(Decimal(100 + i)),
            ),
            volume=Quantity(Decimal(10)),
            timestamp=start + timedelta(minutes=i),
        )
        for i in range(count)
    ]


@pytest.fixture
def replay_fixture(monkeypatch):
    fixture = _ReplayFixture(monkeypatch, _lifecycle_candles())
    fixture.subscribe()
    try:
        yield fixture
    finally:
        fixture.close()


def test_replay_done_releases_run_and_live_bars_resume(replay_fixture):
    replay_fixture.start()
    started = replay_fixture.receive_until("replay-started")
    assert started["run_id"]
    replay_fixture.natural_finish()
    # Run-scoped release: no run is active any more, so a control command
    # is refused instead of acked — the observable successor of the old
    # ``guard.active is False`` assertion.
    replay_fixture.send({"type": "replay-pause"})
    assert replay_fixture.receive_until("replay-error")["type"] == "replay-error"
    live = replay_fixture.publish_live()
    assert live.get("source") == "live"


def test_replay_setup_error_releases_run(replay_fixture, monkeypatch):
    replay_fixture.candles = []
    replay_fixture._patch_lake(monkeypatch)
    replay_fixture.start()
    assert replay_fixture.receive_until("replay-error")["type"] == "replay-error"
    assert replay_fixture.publish_live().get("source") == "live"


def test_replay_task_exception_releases_run(replay_fixture):
    replay_fixture.break_replay_task()
    replay_fixture.start()
    assert replay_fixture.receive_until("replay-error")["type"] == "replay-error"
    assert replay_fixture.publish_live().get("source") == "live"


def test_replay_seek_never_reuses_partial_bucket(replay_fixture):
    replay_fixture.start(speed=1.0)
    first = replay_fixture.receive_until("bar")
    partial = replay_fixture.receive_bar_after(first["time"])
    partial_time = partial["time"]
    replay_fixture.send({"type": "replay-pause"})
    replay_fixture.receive_until("replay-paused")
    previous_time = partial_time - 60
    replay_fixture.send({"type": "replay-seek", "start_time": previous_time})
    restarted = replay_fixture.receive_until("replay-started")
    first_after_seek = replay_fixture.receive_bar_for_run(restarted["run_id"])
    assert first_after_seek["time"] < partial_time
    assert first_after_seek["source"] == "sim"
    replay_fixture.send({"type": "replay-stop"})
    replay_fixture.receive_until("replay-stopped")
    assert replay_fixture.publish_live().get("source") == "live"


def test_invalid_replay_parameters_return_error_without_closing_socket(replay_fixture):
    replay_fixture.send({"type": "replay-start", "speed": "not-a-number"})
    assert replay_fixture.receive_until("replay-error")["type"] == "replay-error"
    assert replay_fixture.publish_live().get("source") == "live"


def test_active_replay_errors_include_run_id_and_stop_run(replay_fixture):
    replay_fixture.start()
    started = replay_fixture.receive_until("replay-started")
    replay_fixture.send({"type": "replay-speed", "speed": "invalid"})
    error = replay_fixture.receive_until("replay-error")
    stopped = replay_fixture.receive_until("replay-stopped")
    assert error["run_id"] == started["run_id"]
    assert stopped["run_id"] == started["run_id"]
    # The run is released: live bars flow again on this connection.
    assert replay_fixture.publish_live().get("source") == "live"


def test_stop_and_speed_after_a_stopped_run_answer_without_closing_socket(replay_fixture):
    """A second stop, and a speed change, after a stopped run are answered; the socket stays open.

    Both used to raise ReplayTransitionError out of the receive loop (stop from STOPPED, and the
    speed handler's error path calling stop),
    dropping the shared socket and every subscription on it.
    """
    replay_fixture.start()
    replay_fixture.receive_until("replay-started")
    replay_fixture.send({"type": "replay-stop"})
    replay_fixture.receive_until("replay-stopped")
    replay_fixture.send({"type": "replay-stop"})
    replay_fixture.send({"type": "replay-speed", "speed": 2.0})
    assert replay_fixture.receive_until("replay-error")["type"] == "replay-error"
    assert replay_fixture.publish_live().get("source") == "live"


def test_invalid_new_start_does_not_scope_to_active_run(replay_fixture):
    replay_fixture.start()
    started = replay_fixture.receive_until("replay-started")
    replay_fixture.send({"type": "replay-start", "speed": "invalid"})
    error = replay_fixture.receive_until("replay-error")
    assert "run_id" not in error
    replay_fixture.send({"type": "replay-pause"})
    paused = replay_fixture.receive_until("replay-paused")
    assert paused["run_id"] == started["run_id"]
    replay_fixture.send({"type": "replay-stop"})
    replay_fixture.receive_until("replay-stopped")


    json.dumps({})


# ---------------------------------------------------------------------------
# Wave B6: on_bar_frame integrity hook + terminal path isolation tests
# ---------------------------------------------------------------------------

def _make_session(bus=None):
    session = MagicMock()
    session.state = "READY"
    session.bus = bus or ReactiveBus()
    session.market_feed = None  # explicit: no integrity tracker by default
    return session


def _patch_store(monkeypatch, candles):
    import tradex_market_data.parquet_storage as parquet_storage

    class _Store:
        def __init__(self, _, **kw): pass
        def read(self, *a, **kw): return _lake_frame(candles)
        def date_range(self, _):
            return (candles[0].timestamp, candles[-1].timestamp) if candles else None

    monkeypatch.setattr(parquet_storage, "ParquetStorage", _Store)


class TestOnBarFrameIntegrityHook:
    """on_bar_frame must be called for live closed bars, never for sim/forming bars."""

    def test_live_closed_bar_calls_market_feed_on_bar_frame(self):
        """A live quote that closes a bucket triggers market_feed.on_bar_frame."""
        import time
        from datetime import datetime, timedelta
        from decimal import Decimal
        from unittest.mock import MagicMock
        from zoneinfo import ZoneInfo

        from tradex_domain.instruments import Equity
        from tradex_domain.market import Quote
        from tradex_domain.value_objects import Price

        bus = ReactiveBus()
        session = MagicMock()
        session.state = "READY"
        session.bus = bus
        mock_feed = MagicMock()
        session.market_feed = mock_feed
        app = create_app(session=session)

        ist = ZoneInfo("Asia/Kolkata")
        base = datetime(2026, 7, 15, 10, 0).replace(tzinfo=ist)
        inst = Equity.of("NSE", "INTEGRITY")

        with TestClient(app).websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 5
            ws.send_json({
                "type": "subscribe_bars",
                "bars": [{"instrument": "NSE:INTEGRITY", "interval": "1m"}],
            })
            assert ws.receive_json()["type"] == "subscribed_bars"

            # Two quotes: one in bucket 10:00, one in 10:01 — closes the 10:00 bar.
            for i, ts in enumerate([
                base + timedelta(seconds=5),
                base + timedelta(minutes=1, seconds=5),
            ]):
                bus.publish(Quote(
                    instrument=inst,
                    ltp=Price(Decimal(str(100 + i))),
                    timestamp=ts,
                ))
                time.sleep(0.05)

            # Drain until we see the closed bar.
            deadline = time.monotonic() + 4
            got_closed = False
            while time.monotonic() < deadline:
                msg = ws.receive_json()
                if msg.get("type") == "bar" and msg.get("closed") is True:
                    got_closed = True
                    break

        assert got_closed, "expected a closed live bar frame"
        # Hook must have fired for the closed frame.
        assert mock_feed.on_bar_frame.called
        frame = mock_feed.on_bar_frame.call_args[0][0]
        assert frame.closed is True
        assert frame.source == "live"

    def test_late_tick_for_a_closed_bar_is_not_streamed(self, caplog):
        """A correction to a closed bar neither fails nor sends the client back in time."""
        import time
        from datetime import timedelta
        from decimal import Decimal
        from zoneinfo import ZoneInfo

        from tradex_domain.instruments import Equity
        from tradex_domain.market import Quote
        from tradex_domain.value_objects import Price

        bus = ReactiveBus()
        session = MagicMock()
        session.state = "READY"
        session.bus = bus
        app = create_app(session=session)
        base = datetime(2026, 7, 15, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))

        with TestClient(app).websocket_connect("/api/stream") as ws:
            ws.send_json({
                "type": "subscribe_bars",
                "bars": [{"instrument": "NSE:LATETICK", "interval": "1m"}],
            })
            assert ws.receive_json()["type"] == "subscribed_bars"

            # 10:00:50 arrives after 10:01:05 has closed the 10:00 bar.
            for price, seconds in ((100, 5), (101, 65), (105, 50), (102, 125)):
                bus.publish(Quote(
                    instrument=Equity.of("NSE", "LATETICK"),
                    ltp=Price(Decimal(price)),
                    timestamp=base + timedelta(seconds=seconds),
                ))
                time.sleep(0.05)

            bars = []
            while not bars or bars[-1]["close"] != 102:
                msg = ws.receive_json()
                if msg["type"] == "bar":
                    bars.append(msg)

        assert "shared bar frame subscriber failed" not in caplog.text
        assert [b["time"] for b in bars] == sorted(b["time"] for b in bars)
        # The two real closes only: a correction would count as an out-of-order bar.
        assert session.market_feed.on_bar_frame.call_count == 2

    def test_forming_bar_does_not_call_market_feed_on_bar_frame(self):
        """Forming (open) bars must not trigger on_bar_frame."""
        import time
        from datetime import datetime, timedelta
        from decimal import Decimal
        from unittest.mock import MagicMock
        from zoneinfo import ZoneInfo

        from tradex_domain.instruments import Equity
        from tradex_domain.market import Quote
        from tradex_domain.value_objects import Price

        bus = ReactiveBus()
        session = MagicMock()
        session.state = "READY"
        session.bus = bus
        mock_feed = MagicMock()
        session.market_feed = mock_feed
        app = create_app(session=session)

        ist = ZoneInfo("Asia/Kolkata")
        base = datetime(2026, 7, 15, 10, 0).replace(tzinfo=ist)
        inst = Equity.of("NSE", "FORMTEST")

        with TestClient(app).websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 3
            ws.send_json({
                "type": "subscribe_bars",
                "bars": [{"instrument": "NSE:FORMTEST", "interval": "1m"}],
            })
            assert ws.receive_json()["type"] == "subscribed_bars"

            # Single quote — stays in the open bucket (no close event yet).
            bus.publish(Quote(
                instrument=inst,
                ltp=Price(Decimal("100")),
                timestamp=base + timedelta(seconds=5),
            ))
            time.sleep(0.1)
            # Consume the single forming frame — that's all that should arrive.
            forming = ws.receive_json()
            assert forming.get("type") == "bar"
            assert forming.get("closed") is False
            # Close WS without crossing a bucket boundary.

        # on_bar_frame must NOT have been called (no closed bar emitted).
        assert not mock_feed.on_bar_frame.called

    @pytest.mark.timeout(15, func_only=True)
    def test_sim_bar_does_not_call_market_feed_on_bar_frame(self, monkeypatch):
        """Replay (sim) closed bars must NOT call market_feed.on_bar_frame."""
        from unittest.mock import MagicMock

        mock_feed = MagicMock()
        candles = _lifecycle_candles(count=3)
        _patch_store(monkeypatch, candles)

        bus = ReactiveBus()
        session = MagicMock()
        session.state = "READY"
        session.bus = bus
        session.market_feed = mock_feed
        app = create_app(session=session)

        with TestClient(app).websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 8
            # speed=1000 → delay per tick < 0.001s → no asyncio.sleep → finishes in ms
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "ticks_per_bar": 2,
                "speed": 1000.0,
            })
            import time
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] in ("replay-done", "replay-error"):
                    break

        # Replay emits sim bars — integrity hook must not fire for any of them.
        for call in mock_feed.on_bar_frame.call_args_list:
            frame = call[0][0]
            assert frame.source != "sim", (
                f"on_bar_frame called for sim bar: {frame}"
            )


class TestTerminalPathIsolation:
    """Each terminal path must stop the run, flush the aggregator, and restore controls.

    Runs are scoped per connection (W3D T5), so "released" is observable as:
    control commands on a finished run are refused (replay-error), live bars
    flow again, and a fresh replay can start — no shared guard to inspect.
    """

    @pytest.mark.timeout(15, func_only=True)
    def test_ws_disconnect_during_paused_replay_releases_run(self, monkeypatch):
        """Abrupt WS disconnect (no replay_stop) must still release the run."""
        candles = _lifecycle_candles(count=5)
        _patch_store(monkeypatch, candles)

        bus = ReactiveBus()
        session = MagicMock()
        session.state = "READY"
        session.bus = bus
        session.market_feed = None
        app = create_app(session=session)

        import time
        with TestClient(app).websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 8
            # paused=True keeps the task alive so the disconnect is mid-replay.
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "ticks_per_bar": 2,
                "paused": True,
            })
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-started":
                    break
            # Exit without replay_stop — simulates client crash / network drop.

        # The dead connection's run must not linger: a fresh connection can
        # start a replay (and gets a replay-started, not an error/hang).
        with TestClient(app).websocket_connect("/api/stream") as ws2:
            ws2._receive_timeout = 8
            ws2.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "ticks_per_bar": 2,
                "paused": True,
            })
            started = None
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                msg = ws2.receive_json()
                if msg["type"] == "replay-started":
                    started = msg
                    break
                if msg["type"] == "replay-error":
                    break
            assert started is not None, "replay after disconnect was refused"
            ws2.send_json({"type": "replay-stop"})
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ws2.receive_json()["type"] == "replay-stopped":
                    break

    @pytest.mark.timeout(15, func_only=True)
    def test_new_replay_while_active_replaces_previous(self, monkeypatch):
        """Starting a second replay while one is active must stop the first cleanly."""
        candles = _lifecycle_candles(count=5)
        _patch_store(monkeypatch, candles)

        bus = ReactiveBus()
        session = MagicMock()
        session.state = "READY"
        session.bus = bus
        session.market_feed = None
        app = create_app(session=session)

        import time
        with TestClient(app).websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 8

            # --- First replay (paused so it stays alive) ---
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "ticks_per_bar": 2,
                "paused": True,
            })
            first_run_id = None
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "replay-started":
                    first_run_id = msg["run_id"]
                    break
            assert first_run_id is not None

            # --- Start second replay WITHOUT sending replay_stop ---
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "ticks_per_bar": 2,
            })
            second_run_id = None
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "replay-started":
                    second_run_id = msg["run_id"]
                    break
            assert second_run_id is not None
            assert second_run_id != first_run_id

            # Drain until second replay finishes (not paused) or stop it.
            ws.send_json({"type": "replay-stop"})
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-stopped":
                    break

            # Run fully released: a control command on the stopped run is
            # refused, and a fresh replay can start on this connection.
            ws.send_json({"type": "replay-pause"})
            deadline = time.monotonic() + 5
            refused = False
            while time.monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-error":
                    refused = True
                    break
            assert refused, "pause on a stopped run must be refused (run released)"

    @pytest.mark.timeout(10, func_only=True)
    def test_repeated_stop_after_natural_finish_does_not_corrupt_run_state(self, replay_fixture):
        """Extra stops after natural replay_done are no-ops; the run stays released."""
        replay_fixture.start()
        replay_fixture.natural_finish()

        # Send two extra stop commands. The first-transition stop acks;
        # a redundant stop on an already-stopped run is a silent no-op
        # (no second ack) — either way the run stays released, which the
        # pause-refusal and fresh-start checks below prove.
        replay_fixture.send({"type": "replay-stop"})
        replay_fixture.send({"type": "replay-stop"})
        assert replay_fixture.receive_until("replay-stopped")["type"] == "replay-stopped"
        import time
        time.sleep(0.1)

        # Still no run: pause is refused, and a fresh start works.
        replay_fixture.send({"type": "replay-pause"})
        assert replay_fixture.receive_until("replay-error")["type"] == "replay-error"
        replay_fixture.start()
        replay_fixture.receive_until("replay-started")
        replay_fixture.send({"type": "replay-stop"})
        replay_fixture.receive_until("replay-stopped")

    @pytest.mark.timeout(15, func_only=True)
    def test_repeated_pause_seek_stop_while_active_cleans_up(self, monkeypatch):
        """Rapid repeated control commands while active must all clean up correctly."""
        candles = _lifecycle_candles(count=5)
        _patch_store(monkeypatch, candles)

        bus = ReactiveBus()
        session = MagicMock()
        session.state = "READY"
        session.bus = bus
        session.market_feed = None
        app = create_app(session=session)

        import time
        from zoneinfo import ZoneInfo

        seek_ts = int(
            candles[2].timestamp.replace(tzinfo=ZoneInfo("Asia/Kolkata")).timestamp()
        )

        with TestClient(app).websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 8
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "ticks_per_bar": 2,
            })
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-started":
                    break

            # Fire rapid control commands.
            for _ in range(3):
                ws.send_json({"type": "replay-pause"})
                ws.send_json({"type": "replay-resume"})
            ws.send_json({"type": "replay-seek", "start_time": seek_ts})
            # Allow seek to restart.
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-started":
                    break
            ws.send_json({"type": "replay-stop"})
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-stopped":
                    break

            # Run released: pause on the stopped run is refused (drain any
            # queued bar frames from the seek-restarted run first).
            ws.send_json({"type": "replay-pause"})
            deadline = time.monotonic() + 5
            refused = False
            while time.monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-error":
                    refused = True
                    break
            assert refused, "pause after stop must be refused (run released)"

    @pytest.mark.timeout(15, func_only=True)
    def test_task_exception_releases_run_and_restores_live_bars(self, replay_fixture):
        """Task crash path (replay_error) must release the run; live bars resume."""
        replay_fixture.break_replay_task()
        replay_fixture.start()
        assert replay_fixture.receive_until("replay-error")["type"] == "replay-error"
        live = replay_fixture.publish_live()
        assert live.get("source") == "live", "live bars must flow after replay task crash"


class TestReplayContractFixes:
    """OHLC path, isolation, pause mid-bar, bar_index, seek errors, speed label."""

    def _m1_candles(self, n: int):
        from datetime import datetime, timedelta
        from decimal import Decimal
        from zoneinfo import ZoneInfo

        from tradex_domain.enums import Timeframe
        from tradex_domain.instruments import Equity
        from tradex_domain.market import OHLC, Candle
        from tradex_domain.value_objects import Price, Quantity

        instrument = Equity.of("NSE", "TEST")
        base = datetime(2026, 1, 5, 9, 15, tzinfo=ZoneInfo("Asia/Kolkata"))
        candles = []
        for i in range(n):
            open_ = Decimal("100") + Decimal(i)
            candles.append(
                Candle(
                    instrument=instrument,
                    timeframe=Timeframe.M1,
                    ohlc=OHLC(
                        open=Price(open_),
                        high=Price(open_ + Decimal("2")),
                        low=Price(open_ - Decimal("1")),
                        close=Price(open_ + Decimal("1")),
                    ),
                    volume=Quantity(Decimal("1000")),
                    timestamp=base + timedelta(minutes=i),
                )
            )
        return candles

    def _patch_lake(self, monkeypatch, candles):
        import tradex_market_data.parquet_storage as parquet_storage

        class _Store:
            def __init__(self, _base_path, **_kwargs):
                pass

            def read(self, *_args, **_kwargs):
                return _lake_frame(candles)

            def date_range(self, _symbol):
                if not candles:
                    return None
                return (candles[0].timestamp, candles[-1].timestamp)

        monkeypatch.setattr(parquet_storage, "ParquetStorage", _Store)

    @pytest.mark.timeout(15, func_only=True)
    def test_replay_ohlc_bar_matches_candle_and_emits_no_quotes(self, monkeypatch):
        candles = self._m1_candles(2)
        self._patch_lake(monkeypatch, candles)
        first = candles[0]

        with TestClient(_app()).websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 8
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "speed": 1000.0,
                "paused": True,
            })
            started = None
            import time
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "replay-started":
                    started = msg
                    break
            assert started is not None
            assert started["simulated"] is True
            assert started["wall_seconds_per_bar"] == pytest.approx(1.0 / 1000.0)

            ws.send_json({"type": "replay-step"})
            closed = None
            quotes = []
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "quote":
                    quotes.append(msg)
                if (
                    msg["type"] == "bar"
                    and msg.get("closed") is True
                    and msg.get("source") == "sim"
                ):
                    closed = msg
                if msg["type"] == "replay-stepped":
                    assert msg.get("bar_index") == 0
                    break
            assert closed is not None
            assert closed["open"] == float(first.ohlc.open.value)
            assert closed["high"] == float(first.ohlc.high.value)
            assert closed["low"] == float(first.ohlc.low.value)
            assert closed["close"] == float(first.ohlc.close.value)
            assert closed["volume"] == float(first.volume.value)
            assert quotes == [], "replay must not emit quote frames"

            ws.send_json({"type": "replay-stop"})
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-stopped":
                    break

    @pytest.mark.timeout(15, func_only=True)
    def test_second_connection_replay_allowed_as_independent_run(self, monkeypatch):
        """Run-scoped replay (W3D T5): a second connection gets its own run.

        The process-wide guard used to reject this with "another replay";
        runs are now independent per connection, so ws2 starts cleanly with
        a distinct run_id while ws1's run stays active and controllable.
        """
        candles = self._m1_candles(5)
        self._patch_lake(monkeypatch, candles)
        bus = ReactiveBus()
        session = MagicMock()
        session.state = "READY"
        session.bus = bus
        session.market_feed = None
        app = create_app(session=session)

        import time
        with TestClient(app).websocket_connect("/api/stream") as ws1:
            ws1._receive_timeout = 8
            ws1.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "speed": 1000.0,
                "paused": True,
            })
            first = None
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                msg = ws1.receive_json()
                if msg["type"] == "replay-started":
                    first = msg
                    break
            assert first is not None

            with TestClient(app).websocket_connect("/api/stream") as ws2:
                ws2._receive_timeout = 5
                ws2.send_json({
                    "type": "replay-start",
                    "instrument": "NSE:TEST",
                    "interval": "1m",
                    "speed": 1000.0,
                    "paused": True,
                })
                second = None
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    msg = ws2.receive_json()
                    if msg["type"] == "replay-started":
                        second = msg
                        break
                    if msg["type"] == "replay-error":
                        break
                assert second is not None, "second connection replay must be allowed"
                assert second["run_id"] != first["run_id"], "runs must be independent"

                ws2.send_json({"type": "replay-stop"})
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if ws2.receive_json()["type"] == "replay-stopped":
                        break

            # ws1's run is untouched by ws2's lifecycle: still controllable
            # (it was started paused, so resume is the ack that proves it).
            ws1.send_json({"type": "replay-resume"})
            deadline = time.monotonic() + 5
            resumed = None
            while time.monotonic() < deadline:
                msg = ws1.receive_json()
                if msg["type"] == "replay-resumed":
                    resumed = msg
                    break
            assert resumed is not None and resumed["run_id"] == first["run_id"]

            ws1.send_json({"type": "replay-stop"})
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ws1.receive_json()["type"] == "replay-stopped":
                    break

    @pytest.mark.timeout(15, func_only=True)
    def test_pause_honored_between_prints(self, monkeypatch):
        candles = self._m1_candles(3)
        self._patch_lake(monkeypatch, candles)

        import time
        with TestClient(_app()).websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 8
            # Start paused so the run is armed, resume into a slow pace,
            # pause again, wait wall-clock without draining, then step.
            # If pause were only checked between candles, the in-flight
            # candle would finish (closed bar) during the quiet window.
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "speed": 1.0,
                "paused": True,
            })
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-started":
                    break
            ws.send_json({"type": "replay-resume"})
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-resumed":
                    break
            time.sleep(0.05)
            ws.send_json({"type": "replay-pause"})
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "replay-paused":
                    break
            # Quiet window: do not drain — a closed bar would only appear
            # if the current candle finished despite pause.
            time.sleep(0.7)
            ws.send_json({"type": "replay-step"})
            closed_after = 0
            saw_step = False
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                msg = ws.receive_json()
                if (
                    msg["type"] == "bar"
                    and msg.get("closed")
                    and msg.get("source") == "sim"
                ):
                    closed_after += 1
                if msg["type"] == "replay-stepped":
                    saw_step = True
                    break
            assert saw_step
            # Only the stepped bar should close after the quiet window.
            assert closed_after == 1
            ws.send_json({"type": "replay-stop"})
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-stopped":
                    break

    @pytest.mark.timeout(15, func_only=True)
    def test_replay_stepped_bar_index_advances(self, monkeypatch):
        candles = self._m1_candles(3)
        self._patch_lake(monkeypatch, candles)

        import time
        with TestClient(_app()).websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 8
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "speed": 1000.0,
                "paused": True,
            })
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-started":
                    break

            indices = []
            for expected in (0, 1):
                ws.send_json({"type": "replay-step"})
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    msg = ws.receive_json()
                    if msg["type"] == "replay-stepped":
                        indices.append(msg["bar_index"])
                        assert msg["bar_index"] == expected
                        break
            assert indices == [0, 1]
            ws.send_json({"type": "replay-stop"})
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-stopped":
                    break

    @pytest.mark.timeout(15, func_only=True)
    def test_seek_failure_includes_previous_run_id(self, monkeypatch):
        candles = self._m1_candles(3)
        self._patch_lake(monkeypatch, candles)

        import time
        with TestClient(_app()).websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 8
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "speed": 1000.0,
                "paused": True,
            })
            started = None
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "replay-started":
                    started = msg
                    break
            assert started is not None

            ws.send_json({"type": "replay-seek", "index": 999})
            err = None
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "replay-error":
                    err = msg
                    break
            assert err is not None
            assert err.get("run_id") == started["run_id"]
