"""Task 20 item 9: Dhan depth subscribe frames respect the 100-cap.

``DhanMarketDataStreamBackend._send_subscribe`` chunks its
InstrumentList at ``_DHAN_MAX_SUBSCRIBE_BATCH`` (100), but the depth
backend sent the whole list in one RequestCode-23 frame — a >100
depth subscription (or a reconnect replaying one) exceeded the cap
the constant's own comment states.
"""

from __future__ import annotations

import json

from tradex_domain.instruments import Equity

from tradex_brokers.dhan.ws_streams import DhanDepthStreamBackend


class _FakeRegistry:
    def provider_key(self, instrument_id):
        return f"NSE:{instrument_id.underlying}"


class _FakeWs:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send(self, payload: str) -> None:
        self.sent.append(payload)


def test_depth_subscribe_chunks_at_100() -> None:
    backend = DhanDepthStreamBackend(
        token_provider=lambda: "tok",
        client_id="CID",
        registry=_FakeRegistry(),
        reconnect=False,
    )
    ws = _FakeWs()
    backend._ws = ws  # noqa: SLF001 - the socket under test
    instruments = [Equity.of("NSE", f"SYM{i}") for i in range(250)]

    backend._send_subscribe(instruments)  # noqa: SLF001

    frames = [json.loads(s) for s in ws.sent]
    assert [f["InstrumentCount"] for f in frames] == [100, 100, 50]
    assert all(f["RequestCode"] == 23 for f in frames)
    assert all(f["InstrumentCount"] == len(f["InstrumentList"]) for f in frames)
    security_ids = [item["SecurityId"] for f in frames for item in f["InstrumentList"]]
    assert len(security_ids) == len(set(security_ids)) == 250


def test_depth_subscribe_below_cap_is_one_frame() -> None:
    backend = DhanDepthStreamBackend(
        token_provider=lambda: "tok",
        client_id="CID",
        registry=_FakeRegistry(),
        reconnect=False,
    )
    ws = _FakeWs()
    backend._ws = ws  # noqa: SLF001
    backend._send_subscribe([Equity.of("NSE", "RELIANCE")])  # noqa: SLF001
    frames = [json.loads(s) for s in ws.sent]
    assert len(frames) == 1
    assert frames[0]["InstrumentCount"] == 1
