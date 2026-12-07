"""``/v1/stream`` — the live-data WebSocket.

Writer contract (Increment 3b, Findings 7/X5): every completed queue read
is delivered - control frames before data frames when both complete in the
same wakeup - pending gets are cancelled AND awaited on every exit, and an
idle writer polls ``hub.close_requested`` on a short cadence so a hub stop
or control-overflow close lands promptly instead of at the 20s pong tick.
"""

from __future__ import annotations

import asyncio
import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import TypeAdapter, ValidationError

from tradex_gateway.auth import check_api_key
from tradex_gateway.errors import GatewayError, Unauthorized
from tradex_gateway.live import _CONTROL_QUEUE_MAX, _TICK_QUEUE_MAX, LiveHub
from tradex_gateway.models import (
    ClientMessage,
    PingMessage,
    StatusMessage,
    SubscribeMessage,
    UnsubscribeMessage,
)
from tradex_gateway.routes.deps import _now_ms

router = APIRouter()

_CLIENT_MESSAGE: TypeAdapter[ClientMessage] = TypeAdapter(ClientMessage)

#: Per-client socket queue sizes are defined in ``tradex_gateway.live``
#: (Increment 3c) and imported above - one source for both modules.

#: Idle-writer close-poll cadence. The writer waits this long for a frame
#: or a close signal before re-checking ``hub.close_requested``; the pong
#: heartbeat rides the same wakeup so idle sockets still emit at 20s.
_CLOSE_POLL_SECONDS = 0.25
_PONG_IDLE_SECONDS = 20.0


async def _cancel_and_await(tasks: set[asyncio.Task] | list[asyncio.Task]) -> None:
    """Cancel *tasks* and await them, so no queue ``get`` is ever orphaned."""
    pending = [task for task in tasks if not task.done()]
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


def _reap_writer_gets(writer_task: asyncio.Task) -> None:
    """Reap the writer's inner queue gets once *writer_task* finishes.

    The writer creates its ``queue.get`` tasks fresh each iteration and
    stashes the live pair where this helper can find them (see ``writer``).
    Cancelling the writer alone leaves those gets pending on the queues -
    the X5 orphan - so when the writer dies, cancel and await them on the
    running loop from a prerequisite task. A plain ``await`` in the
    endpoint's ``finally`` cannot do this under the TestClient portal's
    cancel scope (see the teardown comment in ``stream``).
    """
    gets: list[asyncio.Task] = getattr(writer_task, "_inc3_queue_gets", [])
    if writer_task.done():
        if gets:
            asyncio.get_running_loop().create_task(_cancel_and_await(gets))
        return

    def _on_done(_task: asyncio.Task) -> None:
        pending = [g for g in gets if not g.done()]
        if pending:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            loop.create_task(_cancel_and_await(pending))

    writer_task.add_done_callback(_on_done)


@router.websocket("/v1/stream")
async def stream(ws: WebSocket) -> None:
    provided = ws.query_params.get("api_key") or ws.headers.get("x-api-key")
    try:
        check_api_key(provided, ws.app.state.config)
    except Unauthorized:
        await ws.close(code=1008)
        return
    hub: LiveHub = ws.app.state.hub
    # shortcut: soft cap, tolerates a few over under a connect burst;
    # make add_client enforce it if that matters
    if hub.client_count() >= ws.app.state.config.max_ws_connections:
        await ws.close(code=1013)
        return
    await ws.accept()
    client_id = uuid.uuid4().hex
    queue: asyncio.Queue = asyncio.Queue(maxsize=_TICK_QUEUE_MAX)
    control: asyncio.Queue = asyncio.Queue(maxsize=_CONTROL_QUEUE_MAX)
    loop = asyncio.get_running_loop()
    hub.add_client(client_id, loop, queue, control)
    await queue.put({"op": "status", **hub.status()})

    # Shared with the writer: it rewrites this list in place each iteration
    # with the live queue-get pair, so teardown can reap exactly those.
    _writer_gets: list[asyncio.Task] = []

    async def writer() -> None:
        idle_for = 0.0
        while True:
            if hub.close_requested(client_id):
                await ws.close(code=1013)
                return
            control_task = asyncio.create_task(control.get())
            tick_task = asyncio.create_task(queue.get())
            _writer_gets[:] = [control_task, tick_task]
            try:
                done, pending = await asyncio.wait(
                    {control_task, tick_task},
                    timeout=_CLOSE_POLL_SECONDS,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                # Request cancellation of the losing get and await it: in
                # normal operation this reaps immediately. Under the
                # TestClient portal's cancel scope this await is itself
                # cancelled on exit - harmless here, because the gets are
                # already cancelled and the endpoint reaper awaits them
                # after this writer dies.
                try:
                    await _cancel_and_await(pending)
                except asyncio.CancelledError:
                    for get_task in pending:
                        get_task.cancel()
                    raise
            except BaseException:
                # Teardown cancellation: request cancellation of the gets
                # and re-raise WITHOUT awaiting them here. Awaiting in a
                # cancelled task is cancelled on entry (and under the
                # TestClient portal's anyio scope it wedges exit); the
                # endpoint's done-callback reaper awaits them on the loop
                # after this writer dies, which is where the X5 reaping
                # actually completes.
                for get_task in (control_task, tick_task):
                    get_task.cancel()
                raise
            if not done:
                idle_for += _CLOSE_POLL_SECONDS
                if idle_for >= _PONG_IDLE_SECONDS:
                    idle_for = 0.0
                    await ws.send_json({"op": "pong", "ts": _now_ms()})
                continue
            idle_for = 0.0
            # Deliver EVERY completed frame, control first: a completed read
            # was already dequeued, so sending only one would silently lose
            # the other (the Finding 7 defect). The surviving order keeps
            # subscription acks ahead of the quotes they refer to.
            frames: list[object] = []
            if control_task in done:
                frames.append(control_task.result())
            if tick_task in done:
                frames.append(tick_task.result())
            for frame in frames:
                await ws.send_json(frame)  # type: ignore[arg-type]

    async def reader() -> None:
        while True:
            try:
                raw = await ws.receive_json()
            except (ValueError, KeyError, TypeError):
                # JSONDecodeError is a ValueError; a binary frame yields no
                # "text" key (KeyError) and an oversized int literal makes
                # json.loads raise plain ValueError. None of them may tear
                # down the connection. WebSocketDisconnect/RuntimeError are
                # deliberately left uncaught so teardown still propagates.
                await control.put(
                    {
                        "op": "error",
                        "code": "invalid_request",
                        "message": "invalid frame",
                    }
                )
                continue
            try:
                message = _CLIENT_MESSAGE.validate_python(raw)
            except ValidationError as exc:
                await control.put(
                    {
                        "op": "error",
                        "code": "invalid_request",
                        "message": exc.errors()[0]["msg"],
                    }
                )
                continue

            match message:
                case SubscribeMessage():
                    try:
                        ack = await ws.app.state.run(
                            hub.subscribe,
                            client_id,
                            message.instruments,
                            message.mode,
                            message.levels,
                            message.timeframe,
                        )
                    except GatewayError as exc:
                        # a timed-out subscribe may still have applied, unacked
                        ack = {"op": "error", **exc.to_envelope()["error"]}
                    await control.put(ack)
                case UnsubscribeMessage():
                    try:
                        ack = await ws.app.state.run(
                            hub.unsubscribe,
                            client_id,
                            message.instruments,
                            message.subscription_id,
                        )
                    except GatewayError as exc:
                        ack = {"op": "error", **exc.to_envelope()["error"]}
                    await control.put(ack)
                case PingMessage():
                    await control.put({"op": "pong", "ts": _now_ms()})
                case StatusMessage():
                    await control.put({"op": "status", **hub.status()})

    writer_task = asyncio.create_task(writer())
    writer_task._inc3_queue_gets = _writer_gets  # type: ignore[attr-defined]
    reader_task = asyncio.create_task(reader())
    try:
        done, pending = await asyncio.wait(
            {writer_task, reader_task}, return_when=asyncio.FIRST_COMPLETED
        )
        # Cancel (not await) the survivor here: awaiting it under the
        # TestClient portal's anyio cancel scope raises CancelledError out
        # of the endpoint and wedges portal exit (observed). The finally
        # below cancels both loops again (idempotent) and the writer-get
        # reaper awaits the gets after the writer dies, so the X5 reaping
        # still completes - just not on this task's stack.
        for task in pending:
            task.cancel()
        for task in done:
            task.result()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        # Awaited teardown (X5): cancel both loops and reap the writer's
        # inner queue gets instead of orphaning them. The reaping cannot be
        # a plain await here: Starlette's TestClient portal cancels the
        # endpoint task through an anyio cancel scope on exit, and every
        # shielded await inside that scope is cancelled with it, so the
        # endpoint would either abandon the reap or wedge the portal's
        # exit future. Instead, request cancellation of both loops and
        # register a done-callback that cancels and awaits the writer's
        # pending gets on the loop after the writer dies: the gets are
        # reaped deterministically (the orphan test pins this), and this
        # endpoint returns immediately so portal shutdown proceeds.
        for task in (writer_task, reader_task):
            task.cancel()
        _reap_writer_gets(writer_task)
        # deliberately unbounded and un-awaited: a timed-out or cancelled wait would drop
        # the queued removal and leak the client and its slot
        try:
            ws.app.state.executor.submit(hub.remove_client, client_id)
        except RuntimeError:  # executor already shut down; the hub is going away too
            pass
