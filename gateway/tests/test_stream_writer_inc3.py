"""Increment 3b: WebSocket writer frame-delivery and task-hygiene regressions.

Finding 7 / X5 acceptance (probe P3): every completed frame is delivered
(control before data when both are ready), no queue ``get`` task is orphaned
by teardown, and an idle writer notices a hub close request promptly
instead of at its 20-second pong timeout.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
import tradex_gateway.routes.stream as stream_mod
from fastapi import WebSocketDisconnect


class _FakeHub:
    """Minimal LiveHub surface the stream endpoint touches."""

    def __init__(self) -> None:
        self.queues: dict[str, tuple[asyncio.Queue, asyncio.Queue]] = {}
        self.close_flag = False
        self.removed: list[str] = []

    def add_client(self, client_id, loop, queue, control) -> None:  # noqa: ANN001
        self.queues[client_id] = (queue, control)

    def status(self) -> dict[str, Any]:
        return {"state": "ready"}

    def client_count(self) -> int:
        return len(self.queues)

    def close_requested(self, client_id: str) -> bool:
        return self.close_flag

    def remove_client(self, client_id: str) -> None:
        self.removed.append(client_id)


class _FakeExecutor:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, tuple[Any, ...]]] = []

    def submit(self, fn: Any, *args: Any) -> None:
        self.calls.append((fn, args))


class _FakeWS:
    def __init__(self, hub: _FakeHub) -> None:
        self.query_params: dict[str, str] = {}
        self.headers: dict[str, str] = {}
        executor = _FakeExecutor()

        async def run(fn: Any, *args: Any) -> Any:
            return fn(*args)

        config = SimpleNamespace(
            api_key=None, allow_anon=True, max_ws_connections=10
        )
        self.app = SimpleNamespace(
            state=SimpleNamespace(config=config, hub=hub, executor=executor, run=run)
        )
        self.executor = executor
        self.sent: list[dict[str, Any]] = []
        self.closed_code: int | None = None
        self.block_first_send = False
        self.send_started = asyncio.Event()
        self.release_send = asyncio.Event()
        self._send_block_consumed = False
        self._disconnect = asyncio.Event()

    async def accept(self) -> None:
        return None

    async def close(self, code: int = 1000) -> None:
        self.closed_code = code
        self._disconnect.set()

    async def send_json(self, frame: dict[str, Any]) -> None:
        if self.block_first_send and not self._send_block_consumed:
            self._send_block_consumed = True
            self.send_started.set()
            await self.release_send.wait()
        self.sent.append(frame)

    async def receive_json(self) -> Any:
        await self._disconnect.wait()
        raise WebSocketDisconnect(code=1000)

    def disconnect(self) -> None:
        self._disconnect.set()

    async def wait_sent(self, count: int, timeout: float = 3.0) -> None:
        deadline = asyncio.get_running_loop().time() + timeout
        while len(self.sent) < count:
            if asyncio.get_running_loop().time() >= deadline:
                return
            await asyncio.sleep(0.01)


def _pending_tasks() -> list[asyncio.Task]:
    current = asyncio.current_task()
    return [
        task
        for task in asyncio.all_tasks()
        if task is not current
        and not task.done()
        and "Queue.get" in repr(task.get_coro())
    ]


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.anyio
async def test_simultaneous_control_and_data_frames_are_both_delivered_control_first() -> None:
    hub = _FakeHub()
    ws = _FakeWS(hub)
    ws.block_first_send = True  # park the writer on the initial status frame
    task = asyncio.create_task(stream_mod.stream(ws))
    try:
        await asyncio.wait_for(ws.send_started.wait(), timeout=3)
        queue, control = next(iter(hub.queues.values()))
        control.put_nowait({"op": "ack", "n": "control"})
        queue.put_nowait({"op": "quote", "n": "data"})
        ws.release_send.set()
        await ws.wait_sent(3, timeout=2)
    finally:
        ws.disconnect()
        ws.release_send.set()
        await asyncio.wait_for(task, timeout=3)
    ops = [frame.get("op") for frame in ws.sent]
    assert ops == ["status", "ack", "quote"], (
        f"both simultaneously-ready frames must be delivered, control first; got {ws.sent}"
    )


@pytest.mark.anyio
async def test_idle_writer_notices_close_request_promptly() -> None:
    hub = _FakeHub()
    ws = _FakeWS(hub)
    task = asyncio.create_task(stream_mod.stream(ws))
    try:
        await ws.wait_sent(1, timeout=3)
        await _settle()
        hub.close_flag = True  # hub.stop() / control-overflow path, socket still open
        await asyncio.wait_for(task, timeout=3)
    except TimeoutError:
        ws.disconnect()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        pytest.fail("idle writer did not notice close_requested within 3s (20s pong poll)")
    assert ws.closed_code == 1013


@pytest.mark.anyio
async def test_no_orphan_queue_gets_after_disconnect_teardown() -> None:
    hub = _FakeHub()
    ws = _FakeWS(hub)
    task = asyncio.create_task(stream_mod.stream(ws))
    await ws.wait_sent(1, timeout=3)
    await _settle()
    ws.disconnect()
    await asyncio.wait_for(task, timeout=3)
    await _settle()
    orphans = _pending_tasks()
    assert orphans == [], f"teardown left orphan tasks behind: {orphans!r}"
