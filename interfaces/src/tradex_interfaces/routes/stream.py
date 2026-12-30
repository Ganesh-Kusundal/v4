"""``/ws/stream`` WebSocket handler.

Top-level async function extracted from ``fastapi_app.create_app``. All
closure state is now passed as explicit parameters — no hidden coupling to
the app factory. Per-connection state (queues, writer task, wanted-set,
depth-mode, bar aggregators, replay task) lives inside the function as
local variables and nested closures, which is correct: it is the actual
state of one connection, not a hidden dependency.

Registered with the FastAPI app via a 5-line wrapper in ``create_app``
that binds the four state values (``session``, ``feed_registry``,
``outbound_max``, ``normalize_depth``) and delegates here.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import secrets
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from tradex_brokers.common.provider_common import instrument_from_id
from tradex_brokers.common.streaming import StreamBackendMissing
from tradex_domain.bar_source import BarSource
from tradex_domain.constants import (
    WS_INDICATOR_SUB,
    WS_INDICATOR_UNSUB,
    WS_REPLAY_PAUSE,
    WS_REPLAY_SEEK,
    WS_REPLAY_START,
    WS_SUBSCRIBE_BARS,
)
from tradex_domain.enums import Mode
from tradex_domain.errors import (
    BudgetExhaustedError,
    CapabilityNotSupportedError,
    RateLimitError,
)
from tradex_domain.events import OrderFilled, PositionUpdated
from tradex_domain.market import Depth, Quote
from tradex_domain.timeframe import to_timeframe
from tradex_domain.timezones import IST_ZONE
from tradex_domain.value_objects import InstrumentId
from tradex_market_data.aggregator import RevisedBar
from tradex_market_data.quotes import change_pct
from tradex_runtime.replay_controller import (
    ReplayController,
    ReplayStartParams,
    ReplayTransitionError,
    parse_replay_start,
)

from tradex_interfaces._helpers import feed_status_payload
from tradex_interfaces.contracts import (
    WSIndicatorSubRequest,
    WSIndicatorUnsubRequest,
    WSReplaySeekRequest,
    WSReplaySpeedRequest,
    WSReplayStartRequest,
    WSSubscribeBarsRequest,
    WSSubscribeRequest,
    WSUnsubscribeBarsRequest,
    WSUnsubscribeRequest,
)
from tradex_interfaces.queueing import (
    BARRIER_QUEUE_MAX,
    CONTROL_QUEUE_MAX,
    _enqueue_barrier,
    _enqueue_control,
    _enqueue_drop_oldest,
    outbound_queue_stats,
)
from tradex_interfaces.routes.deps import data_broker
from tradex_interfaces.routes.run_queries import record_run_status
from tradex_interfaces.routes.stream_connection import (
    parse_stream_params,
    resolve_stream_registry,
    run_passive_attach,
    run_writer,
)
from tradex_interfaces.routes.stream_indicators import (
    IndicatorStream,
    IndicatorStreamRegistry,
)
from tradex_interfaces.routes.stream_registry import resolve_bar_aggregator_registry
from tradex_interfaces.routes.stream_serializer import classify_drop

log = logging.getLogger(__name__)

#: How often a connection re-checks feed health for an unsolicited
#: ``feed_status`` push. Cheap (a supervisor read) and only a *transition*
#: emits a frame.
FEED_STATUS_POLL_SECONDS = 2.0

#: Most instruments one ``quote_batch`` call may carry (Upstox's request limit).
_QUOTE_BATCH = 500


# ---------------------------------------------------------------------------
# Module-level helpers extracted from the ws_stream closure (T19b): pure
# builders/loader with no per-connection state. The replay loader takes
# its one closure capture (session metrics) explicitly.
# ---------------------------------------------------------------------------


def _book_side(levels: Any) -> list[dict[str, float]]:
    return [
        {"price": float(price.value), "qty": float(qty.value)} for price, qty in levels
    ]


def _seed_number(raw: Any, name: str, *, default: float | None = None) -> float:
    if raw is None and default is not None:
        raw = default
    if isinstance(raw, bool):
        raise ValueError(f"{name} must be a number")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    return value


def _seed_frame(
    raw: Any,
    *,
    iid: str,
    interval: str,
    provisional: bool,
    closed: bool,
) -> Any:
    from tradex_runtime.bar_aggregator import BarFrame

    if not isinstance(raw, dict):
        raise ValueError("bar seed must be an object")
    time_value = _seed_number(raw.get("time"), "time")
    if time_value < 0 or not time_value.is_integer():
        raise ValueError("time must be a non-negative integer")
    return BarFrame(
        instrument=iid,
        timeframe=interval,
        time=int(time_value),
        open=_seed_number(raw.get("open"), "open"),
        high=_seed_number(raw.get("high"), "high"),
        low=_seed_number(raw.get("low"), "low"),
        close=_seed_number(raw.get("close"), "close"),
        volume=_seed_number(raw.get("volume"), "volume", default=0.0),
        closed=closed,
        source="live",
        provisional=provisional,
    )


def _parse_bar_seed(
    item: dict[str, Any],
    *,
    iid: str,
    interval: str,
) -> tuple[Any | None, Any | None, bool]:
    has_provisional = "provisional" in item
    provisional = item.get("provisional", True)
    if not isinstance(provisional, bool):
        raise ValueError("provisional must be a boolean")
    raw_seed = item.get("seed")
    if raw_seed is None:
        raw_seed = {}
    if not isinstance(raw_seed, dict):
        raise ValueError("seed must be an object")
    last_closed = raw_seed.get("lastClosed")
    current_bucket = raw_seed.get("currentBucket")
    if not has_provisional:
        provisional = current_bucket is None
    last_frame = (
        _seed_frame(
            last_closed,
            iid=iid,
            interval=interval,
            provisional=False,
            closed=True,
        )
        if last_closed is not None
        else None
    )
    current_frame = (
        _seed_frame(
            current_bucket,
            iid=iid,
            interval=interval,
            provisional=provisional,
            closed=False,
        )
        if current_bucket is not None
        else None
    )
    return last_frame, current_frame, provisional


def _apply_bar_seed(
    aggregator: Any, last_closed: Any, current_bucket: Any, provisional: bool
) -> None:
    """Seed a (possibly shared) aggregator, unless it already knows more.

    A second tab or a re-send carries an older copy than a bar that is forming,
    or one already closed; both seeds are then skipped, not refused.
    """
    newest = current_bucket or last_closed
    if newest is None or aggregator.is_forming:
        return
    closed_at = aggregator.last_closed_time
    if closed_at is not None and newest.time <= closed_at:
        return
    if last_closed is not None:
        aggregator.seed_last_closed(last_closed)
    if current_bucket is not None:
        aggregator.seed_current_bucket(current_bucket, provisional=provisional)


def _load_replay_candles(
    params: ReplayStartParams, *, metrics: Any = None
) -> tuple[Any, ...]:
    """Resolve the replay dataset via the shared MarketWindowLoader.

    Same resolution path as chart history/backtest, so a window that
    one path sees the other path sees — the data gate's whole point.

    The store is constructed here (not inside the loader's default)
    so a test that monkeypatches ``ParquetStorage`` still reaches the
    fake: ``ParquetMarketProvider`` binds the class at import time.
    """
    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity
    from tradex_market_data.market_provider import ParquetMarketProvider
    from tradex_market_data.parquet_storage import ParquetStorage
    from tradex_market_data.paths import datalake_root
    from tradex_market_data.window_loader import MarketSource, MarketWindowLoader

    exchange, symbol = params.instrument.split(":", 1)
    equity = Equity.of(exchange, symbol)
    store = ParquetStorage(datalake_root(), metrics=metrics)
    loader = MarketWindowLoader(
        provider=ParquetMarketProvider(store=store),
    )
    window = loader.load_replay_m1(
        equity,
        minutes=params.minutes,
        start_time=params.start_time,
    )
    if window.source is MarketSource.NONE or not window.candles:
        raise ValueError(
            f"no datalake history in last {params.minutes}m for {symbol}"
            if params.start_time is None
            else f"no datalake history for {symbol}"
        )
    if any(candle.timeframe != Timeframe.M1 for candle in window.candles):
        raise ValueError("replay dataset must contain M1 candles")
    return window.candles


async def _close_superseded(ws: WebSocket) -> None:
    try:
        await ws.close(code=1000, reason="superseded")
    except (OSError, RuntimeError, WebSocketDisconnect):  # already gone
        pass
    except Exception:  # the teardown of status_tasks would swallow it
        log.exception("superseded socket close failed")


class _WsClientSession:
    """One client connection of ``ws_stream``: its state and message handlers."""

    def __init__(
        self,
        app: Any,
        ws: WebSocket,
        session: Any,
        registry: Any,
        outbound_max: int,
        normalize_depth: Any,
    ) -> None:
        self.app = app
        self.ws = ws
        self.session = session
        self.registry = registry
        self.outbound_max = outbound_max
        self.normalize_depth = normalize_depth

    async def run(self) -> None:
        if self.session is None:
            await self.ws.close(code=1011, reason="no session bound")
            return

        # D: Metric counter for outbound queue drops; incremented alongside
        # dropped[0] so operators can alert on feed_queue_drops_total.
        _session_metrics = getattr(self.session, "metrics", None)
        self._drops_counter = (
            _session_metrics.counter("feed_queue_drops_total")
            if _session_metrics is not None
            else None
        )

        # OPEN-2: stream/from_seq select seq namespace + resume point only.
        stream_id_param, from_seq, seq_error = parse_stream_params(self.ws.url.query)
        if seq_error is not None:
            await self.ws.close(code=1008, reason=seq_error)
            return

        await self.ws.accept()
        self.loop = asyncio.get_running_loop()
        stream_store = resolve_stream_registry(self.app)
        if stream_id_param is not None and stream_id_param.startswith("run:"):
            await run_passive_attach(
                self.ws, stream_store, stream_id_param.split(":", 1)[1], from_seq
            )
            return
        client_supplied_id = stream_id_param is not None
        stream_id = stream_id_param or secrets.token_hex(8)
        self.stream, stream_created = stream_store.get_or_create(
            stream_id, outbound_max=self.outbound_max
        )
        previous_ws = self.stream.attached_ws
        if previous_ws is not None:
            log.info("stream superseded client=%s", self.stream.holder)
        # Claim the stream before any await, so the old session cannot detach or evict it.
        stream_store.attach(self.stream)
        self.stream.attached_ws = self.ws
        log.info("stream opened client=%s resumed=%s", self.stream.holder, not stream_created)
        if self.registry is not None:
            self.registry.acquire()
            self._publish_client_gauge()
        if self.stream.writer_task is not None:
            # Waited for, not only cancelled: its pending get() could still take a frame.
            self.stream.writer_task.cancel()
            await asyncio.wait({self.stream.writer_task})
        # Registry-owned selection + queues + shared cells (T1): producers built
        # for this stream enqueue here across reattachments during the grace.
        self.wanted = self.stream.wanted
        self.depth_mode = self.stream.depth_mode
        self.stream_default_source = (
            "paper" if getattr(self.session, "mode", None) == Mode.PAPER else "live"
        )
        self.serializer = self.stream.serializer

        self.disposables = self.stream.bus_disposables
        # Bounded outbound queues + single writer task: producers enqueue
        # (never await the socket) so a slow consumer cannot buffer the
        # event loop's memory without bound. Control messages (acks/fills)
        # get strict priority over ticks. Overflow policy differs by class:
        # ticks drop the oldest (freshness-bound market data), while control
        # frames are NEVER evicted — a lost fill is a false view of real
        # money, so an overflowing control queue marks the connection for
        # termination and the client reconnects and re-syncs a snapshot.
        self.ticks = self.stream.ticks
        self.control = self.stream.control
        # Third lane, drained before BOTH others. Control has strict priority over
        # ticks, which is right for a fill racing a quote — but it inverts a
        # dependency the replay protocol states: a ``replay_stepped`` ack means
        # "the bar you just stepped over is on the wire". With only two lanes the
        # writer sorts the ack ahead of the bar that is still queued, so the client
        # receives the ack first and can act on a bar it has not got. A barrier
        # frame is therefore not a normal control frame: it is a control frame
        # that additionally waits for the tick queue to be empty.
        self.barrier = self.stream.barrier
        self.dropped = self.stream.dropped_cell  # closure cell — incremented by producers
        # Set when a control frame could not be enqueued. The writer drains
        # what it can, then closes the socket rather than leaving the client
        # silently desynchronized from OMS state.
        self.control_overflow = self.stream.control_overflow_cell

        # --- attach priming (OPEN-2 §3.3) -----------------------------------
        resume_prelude: list[dict[str, Any]] = []
        needs_cold_snapshot = False
        if client_supplied_id and stream_created:
            self._control({
                "type": "stream_opened",
                "stream": self.stream.stream_id,
                "epoch": self.stream.epoch,
                "resumed": False,
            })
            if from_seq:
                self._control({
                    "type": "resync_required",
                    "stream": self.stream.stream_id,
                    "reason": "unknown_stream",
                })
        elif client_supplied_id and not stream_created:
            # A replay goes first, tagged: this untagged frame marks where it ends.
            # An unsent marker from an earlier connection would pass for this one.
            overflowed = self.control_overflow[0]
            self.control_overflow[0] = False
            for _ in range(self.control.qsize()):
                frame = self.control.get_nowait()
                if frame.get("type") == "stream_opened":
                    continue
                if overflowed:  # a full queue would refuse the marker and set the flag again
                    resume_prelude.append(self._stamp(frame))
                else:
                    self.control.put_nowait(frame)
            self._control({
                "type": "stream_opened",
                "stream": self.stream.stream_id,
                "epoch": self.stream.epoch,
                "resumed": True,
            })
            if overflowed or from_seq:
                if from_seq and not overflowed:
                    kind, decision = self.stream.resume_decision(from_seq)
                else:
                    kind, decision = "resync", "control_overflow"
                if kind == "replay":
                    resume_prelude = [{**frame, "replayed": True} for frame in decision]
                else:
                    self._control({
                        "type": "resync_required",
                        "stream": self.stream.stream_id,
                        "reason": decision,
                    })
                    for _tap in self.stream.snapshot_tap_payloads():
                        _enqueue_barrier(self.barrier, _tap)
                    _enqueue_barrier(self.barrier, {
                        "type": "snapshot_complete",
                        "stream": self.stream.stream_id,
                    })
                    needs_cold_snapshot = True

        writer_task = asyncio.create_task(
            run_writer(
                self.ws,
                ticks=self.ticks,
                control=self.control,
                barrier=self.barrier,
                control_overflow=self.control_overflow,
                stamp=self._stamp,
                resume_prelude=resume_prelude,
                take_pending_resync=self._take_pending_resync,
                emit_snapshot=self._emit_snapshot,
                is_current=lambda: self.stream.attached_ws is self.ws,
            )
        )
        self.stream.writer_task = writer_task
        status_tasks: list[asyncio.Task[Any]] = []

        try:
            if previous_ws is not None:
                # A task: on a half-open peer close() blocks, and this socket's pongs go unread.
                status_tasks.append(asyncio.create_task(_close_superseded(previous_ws)))

            self.bus = self.session.bus

            self.last_ltp = self.stream.last_ltp

            self.status_baseline: list[Any] = [None]

            # Optional broker order-stream subscription: when the session has
            # a wired order backend (live Dhan/Upstox), a client can opt in to
            # receive broker order-updates as control-priority ``order``
            # messages. The handle is cancelled on unsubscribe and on socket
            # teardown.
            self.order_handle = self.stream.order_handle

            # --- Bar streaming (chart forming bars + replay) ----------------
            #
            # W3D T7: aggregators are FeedService-owned — one shared instance
            # per (instrument, timeframe) live, per (instrument, timeframe,
            # run_id) for replay — instead of one per connection. This stream
            # holds handles; disposing a handle releases only this stream's
            # subscription. Quotes reach the aggregator through a bus
            # subscription filtered by the bar wanted-set; frames ride the
            # ticks queue so a slow chart client drops old forming bars.
            self.bar_aggregators = self.stream.bar_aggregators
            self.bar_disposables = self.stream.bar_disposables
            self.bar_agg_registry = resolve_bar_aggregator_registry(self.app, self.session)

            # --- Indicator push (Tier-2 subscribe seam) ----------------------
            # One registry per connection (subscriptions are per-connection), but
            # the datalake tail and warm indicator state behind it are
            # process-level, so a second client on the same series reuses them.
            if self.stream.indicator_registry is None:
                self.indicator_registry = IndicatorStreamRegistry(
                    lambda frame_dict: self._track_drop(self._enqueue_tick(frame_dict))
                )
                self.stream.indicator_registry = self.indicator_registry
                # Not _ack: this callback serves later sessions too, _ack stops at a takeover.
                self.indicator_stream = IndicatorStream(self.indicator_registry, self._control)
                self.stream.indicator_stream = self.indicator_stream
            else:
                self.indicator_registry = self.stream.indicator_registry
                self.indicator_stream = self.stream.indicator_stream

            # Replay orchestration lives in the runtime (ReplayController); this
            # closure is transport only -- it owns the socket and the queues, not
            # the replay lifecycle. Lifecycle frames go to the CONTROL queue, which
            # is never evicted: a dropped replay_stopped would leave the client
            # believing a run ended when it did not. Bar frames stay on the lossy
            # tick queue. Frames that assert something about bars already produced
            # go through the barrier lane instead, so they cannot overtake a bar
            # that is still queued.
            replay_cleanup_tasks: set[asyncio.Task[Any]] = set()

            if not self.stream.producers_built:
                d_quote = self.bus.of_type(Quote).subscribe(self._on_quote)
                d_depth = self.bus.of_type(Depth).subscribe(self._on_depth)
                d_fill = self.bus.of_type(OrderFilled).subscribe(self._on_fill)
                d_position = self.bus.of_type(PositionUpdated).subscribe(
                    lambda event: self.loop.call_soon_threadsafe(self._send_position, event)
                )
                self.disposables.extend([d_quote, d_depth, d_fill, d_position])

                self.stream.teardown_callback = self._stream_teardown
                self.stream.producers_built = True

            # Built here, not at the top of the closure, so every adapter it
            # references is already bound. Constructing it earlier made the
            # handler raise UnboundLocalError on the first frame — which the
            # TestClient surfaces as a socket that closed before any ack.
            if self.stream.replay_controller is None:
                self.replay_controller = ReplayController(
                    make_aggregator=self._replay_aggregator,
                    emit_control=self._replay_control,
                    emit_bar=self._send_replay_bar,
                    emit_barrier=self._replay_barrier,
                    await_ticks_idle=self._await_ticks_idle,
                    load_candles=lambda params: _load_replay_candles(
                        params, metrics=getattr(self.session, "metrics", None)
                    ),
                    on_bar_frame=lambda frame: self.indicator_registry.handle_bar_frame(frame),
                    purge_run_frames=self._drop_replay_frames,
                )
                self.stream.replay_controller = self.replay_controller
            else:
                self.replay_controller = self.stream.replay_controller

            status_tasks.append(asyncio.create_task(self._feed_status_watch()))

            if needs_cold_snapshot and self.stream.wanted:
                await self._snapshot(list(self.stream.wanted.values()))

            while True:
                text = await self.ws.receive_text()
                await self._handle_message(text)
        except WebSocketDisconnect:
            pass
        except RuntimeError as exc:
            # A superseded socket was closed under us while a message was being
            # handled; the next receive raises this instead of a disconnect.
            if not str(exc).startswith("WebSocket is not connected"):
                raise
        finally:
            if self.stream.attached_ws is self.ws:
                # Before close(): a socket that attaches meanwhile must build its own.
                self.stream.replay_controller = None
                try:
                    await self.replay_controller.close()
                except Exception:
                    log.exception("replay teardown failed")
            # Cancel and drain the writer so no "task was destroyed but it is
            # pending" warning leaks on loop teardown (it may be parked in
            # ``outbound.get()`` when the client leaves).
            if replay_cleanup_tasks:
                await asyncio.gather(*tuple(replay_cleanup_tasks), return_exceptions=True)
            writer_task.cancel()
            try:
                await writer_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 – teardown
                pass
            for task in status_tasks:
                task.cancel()
            for task in status_tasks:
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001 – teardown
                    pass
            if self.registry is not None:
                try:
                    self.registry.release()  # connection count only; holdings go at eviction
                except Exception:  # pragma: no cover – defensive
                    pass
            # Detach, do not tear down: producers + buffer persist for the grace
            # so a reconnect can resume from seq (OPEN-2 §3.3). Eviction after
            # the grace runs stream.teardown_callback (feed unsubscribe,
            # indicator close, producer disposal) exactly once.
            try:
                if self.stream.attached_ws is self.ws:
                    self.stream.attached_ws = None
                    # Before detach(), which can evict at once; a superseded socket is silent.
                    log.info("stream detached client=%s", self.stream.holder)
                stream_store.detach(self.stream)
            except Exception:  # pragma: no cover – defensive
                log.exception("stream detach failed")
            self._publish_client_gauge()

    def _publish_client_gauge(self) -> None:
        metrics = getattr(self.session, "metrics", None)
        if metrics is not None and self.registry is not None:
            metrics.gauge("stream_clients").set(self.registry.connection_count)

    def _track_drop(self, n: int) -> int:
        if n > 0 and self._drops_counter is not None:
            self._drops_counter.inc(n)
        return n

    def _control(self, payload: dict[str, Any]) -> None:
        """Enqueue a control frame, never evicting a queued one.

        Returns nothing; on overflow the connection is flagged for teardown
        so the client reconnects and re-syncs instead of drifting.
        """
        if not _enqueue_control(self.control, payload):
            if not self.control_overflow[0]:
                self.control_overflow[0] = True
                self._track_drop(1)
                log.error(
                    "control queue overflow (cap=%d) for %s; closing client "
                    "to force resync rather than dropping order events",
                    CONTROL_QUEUE_MAX,
                    payload.get("type"),
                )

    def _stamp(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.serializer.stamp(
            payload,
            default_stream=self.stream.stream_id,
            default_source=self.stream_default_source,
        )

    def _enqueue_tick(self, payload: dict[str, Any]) -> int:
        """Tick-lane enqueue with non-supersedable drop accounting (§2.3)."""
        oldest: dict[str, Any] | None = None
        if self.ticks.full():
            try:
                oldest = self.ticks._queue[0]  # noqa: SLF001 — peek before eviction
            except IndexError:  # peek is best-effort
                oldest = None
        n = _enqueue_drop_oldest(self.ticks, payload)
        if n and oldest is not None and not classify_drop(oldest):
            self.stream.resync_pending_drops += 1
        return n

    def _take_pending_resync(self) -> dict[str, Any] | None:
        if self.stream.resync_pending_drops:
            n_dropped = self.stream.resync_pending_drops
            self.stream.resync_pending_drops = 0
            return {
                "type": "resync_required",
                "stream": self.stream.stream_id,
                "reason": "dropped_frames",
                "dropped": n_dropped,
            }
        return None

    def _emit_snapshot(self) -> None:
        for _tap in self.stream.snapshot_tap_payloads():
            _enqueue_barrier(self.barrier, _tap)
        _enqueue_barrier(self.barrier, {
            "type": "snapshot_complete",
            "stream": self.stream.stream_id,
        })

    def _send_quote(self, quote: Quote) -> None:
        if quote.instrument.instrument_id not in self.wanted:
            return
        iid = quote.instrument.instrument_id
        self.last_ltp[iid] = float(quote.ltp.value)
        frame: dict[str, Any] = {
            "type": "quote",
            "instrument": str(iid),
            "ltp": str(quote.ltp.value),
            "bid": str(quote.bid.value) if quote.bid is not None else None,
            "ask": str(quote.ask.value) if quote.ask is not None else None,
        }
        change = change_pct(quote)
        if change is not None:
            frame["change_pct"] = change
        if quote.depth is not None and self.depth_mode.get(iid) != "off":
            frame["depth"] = {
                "buy": _book_side(quote.depth.bids),
                "sell": _book_side(quote.depth.asks),
            }
        self.dropped[0] += self._track_drop(self._enqueue_tick(frame))

    def _send_depth(self, depth: Depth) -> None:
        # Engine MarketDepth contract (openalgo-charts src/feed/types.ts:28):
        # object levels, numeric values, ltp required. LTP falls back to the
        # best bid (openalgo-ws.ts:363 does the same for its own adapter).
        iid = depth.instrument.instrument_id
        if iid not in self.wanted or self.depth_mode.get(iid) == "off":
            return
        bids = _book_side(depth.bids)
        asks = _book_side(depth.asks)
        ltp = self.last_ltp.get(iid)
        if ltp is None:
            ltp = bids[0]["price"] if bids else (asks[0]["price"] if asks else 0.0)
        self.dropped[0] += self._track_drop(self._enqueue_tick({
            "type": "depth",
            "instrument": str(iid),
            "bids": bids,
            "asks": asks,
            "ltp": ltp,
        }))

    def _send_fill(self, event: OrderFilled) -> None:
        fill = event.fill
        self._control({
            "type": "fill",
            "order_id": str(fill.order_id),
            "instrument": str(fill.instrument.instrument_id),
            "price": str(fill.price.value),
            "quantity": str(fill.quantity.value),
        })

    def _send_position(self, event: PositionUpdated) -> None:
        position = event.position
        if position.instrument.instrument_id not in self.wanted:
            return
        self._control({
            "type": "position",
            "instrument": str(position.instrument.instrument_id),
            "quantity": str(position.quantity.value),
            "avg_price": str(position.avg_price.value),
            "realized_pnl": str(position.realized_pnl.amount),
            "unrealized_pnl": str(position.unrealized_pnl.amount),
            "mark_price": str(position.mark_price.value) if position.mark_price else None,
            "marked_at": position.marked_at.isoformat() if position.marked_at else None,
            "mark_source": position.mark_source,
        })

    def _send_order(self, payload: Any) -> None:
        """Forward a broker order update onto the priority control queue."""
        order = getattr(payload, "order", payload)
        self._control({
            "type": "order",
            "order_id": str(order.order_id),
            "status": str(getattr(order, "status", "")),
            "instrument": str(order.instrument.instrument_id),
            "side": str(getattr(order, "side", "")),
            "quantity": (
                str(order.quantity.value)
                if getattr(order, "quantity", None) is not None
                else None
            ),
            "price": str(order.price.value) if getattr(order, "price", None) else None,
        })

    def _ack(self, message: dict[str, Any]) -> None:
        if self.stream.attached_ws is self.ws:  # else it would reach the newer client
            self._control(message)

    def _drop_replay_frames(self, run_id: str) -> None:
        retained: list[dict[str, Any]] = []
        while True:
            try:
                frame = self.ticks.get_nowait()
            except asyncio.QueueEmpty:
                break
            if (
                frame.get("type") != "bar"
                or frame.get("source") != BarSource.SIM.value
                or frame.get("run_id") != run_id
            ):
                retained.append(frame)
        for frame in retained:
            try:
                self.ticks.put_nowait(frame)
            except asyncio.QueueFull:
                pass

    async def _feed_status_watch(self) -> None:
        """Push ``feed_status`` when the feed state changes.

        The first observation is recorded silently, so a client connecting
        to an already-healthy feed gets no unsolicited frame; only a real
        transition (READY -> DEGRADED/HALTED, generation bump, depth on or
        off) is pushed.
        ``/health/ready`` and the explicit ``feed_status`` request stay the
        pull paths.
        """
        while True:
            await asyncio.sleep(FEED_STATUS_POLL_SECONDS)
            payload = feed_status_payload(self.session)
            key = tuple(
                payload[k] for k in ("state", "ready", "generation", "depth_active")
            )
            if self.status_baseline[0] is None:
                self.status_baseline[0] = key
                continue
            if key != self.status_baseline[0]:
                self.status_baseline[0] = key
                self._ack(payload)

    def _parse_instruments(self, raw: object) -> list[Any]:
        if not isinstance(raw, list) or not raw:
            raise ValueError("instruments must be a non-empty list")
        instruments: list[Any] = []
        for item in raw:
            instruments.append(instrument_from_id(InstrumentId.parse(str(item))))
        return instruments

    async def _subscribe(self, instruments: list[Any], depth: str) -> None:
        """Subscribe a connection; roll back on any subscribe failure."""
        ids = [inst.instrument_id for inst in instruments]
        earlier_wanted = {i: self.wanted[i] for i in ids if i in self.wanted}
        earlier_depth = {i: self.depth_mode[i] for i in ids if i in self.depth_mode}
        for inst in instruments:
            iid = inst.instrument_id
            self.wanted[iid] = inst
            self.depth_mode[iid] = depth
        live = self.registry is not None
        try:
            if self.registry is not None:
                # The broker call can open a WebSocket and, on Upstox, mint a
                # token over REST. Both block: run the subscribe off the
                # event loop, or one cold subscription freezes every other
                # client and every HTTP request on this worker.
                await asyncio.to_thread(
                    self.registry.subscribe,
                    instruments,
                    depth=depth,
                    client=self.stream.holder,
                )
        except StreamBackendMissing:
            # The broker has no tick stream (paper). Keep the selection so
            # the snapshot still answers with the broker's last price, and
            # say so: ``feed.live`` false means no ticks will follow.
            live = False
        except Exception as exc:  # noqa: BLE001 — must not kill the socket
            # Cap exceeded, depth requested on an exchange with no depth
            # feed (NSE only), or a broker/socket failure: roll back the
            # connection's local state and surface a loud error instead of
            # silently dropping keys or tearing down the connection.
            for inst in instruments:
                iid = inst.instrument_id
                if self.wanted.get(iid) is not inst:
                    continue  # changed since, by a newer socket
                del self.wanted[iid]
                self.depth_mode.pop(iid, None)
                if iid in earlier_wanted:
                    self.wanted[iid] = earlier_wanted[iid]
                if iid in earlier_depth:
                    self.depth_mode[iid] = earlier_depth[iid]
            self.stream.note_selection_change()
            if isinstance(exc, (ValueError, CapabilityNotSupportedError)):
                message = str(exc)
            else:
                log.warning("stream subscribe failed", exc_info=True)
                message = f"subscribe failed: {exc}"
            self._ack({"type": "error", "message": message})
            return
        feed_info: dict[str, Any] = {}
        if self.registry is not None and self.registry.feed is not None:
            feed_info = {
                "depth_levels": self.registry.feed.depth_levels,
                "max_stream_instruments": self.registry.feed.max_stream_instruments,
            }
        feed_info["dropped"] = self.dropped[0]
        feed_info["live"] = live
        # The UI must not enable a live order button unless
        # live_orders_enabled; feed_state/feed_ready describe the data feed.
        status = feed_status_payload(self.session)
        feed_info["feed_state"] = status["state"]
        feed_info["feed_ready"] = status["ready"]
        feed_info["live_orders_enabled"] = status["live_orders_enabled"]
        self.stream.note_selection_change()
        # A list, so repr escapes anything odd in a client-sent id.
        log.info(
            "stream subscribed client=%s depth=%s count=%d ids=%s",
            self.stream.holder,
            depth,
            len(ids),
            [str(i) for i in ids[:5]],
        )
        self._ack({
            "type": "subscribed",
            "instruments": [str(i.instrument_id) for i in instruments],
            "depth": depth,
            "feed": feed_info,
        })

    async def _handle_message(self, text: str) -> None:
        try:
            msg = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            self._ack({"type": "error", "message": "invalid JSON"})
            return
        if not isinstance(msg, dict):
            self._ack({"type": "error", "message": "message must be an object"})
            return
        msg_type = msg.get("type")
        if msg_type == "subscribe":
            try:
                req = WSSubscribeRequest.model_validate(msg)
            except ValueError as exc:
                self._ack({"type": "error", "message": str(exc)})
                return
            try:
                instruments = self._parse_instruments(req.instruments)
            except ValueError as exc:
                self._ack({"type": "error", "message": str(exc)})
                return
            depth = self.normalize_depth(req.depth)
            await self._subscribe(instruments, depth)
            if req.snapshot:
                await self._snapshot(instruments)
        elif msg_type == "unsubscribe":
            try:
                unsub_req = WSUnsubscribeRequest.model_validate(msg)
            except ValueError as exc:
                self._ack({"type": "error", "message": str(exc)})
                return
            try:
                instruments = self._parse_instruments(unsub_req.instruments)
            except ValueError as exc:
                self._ack({"type": "error", "message": str(exc)})
                return
            for inst in instruments:
                self.wanted.pop(inst.instrument_id, None)
                self.depth_mode.pop(inst.instrument_id, None)
            if self.registry is not None:
                await asyncio.to_thread(
                    self.registry.unsubscribe, instruments, client=self.stream.holder
                )
            self.stream.note_selection_change()
            log.info(
                "stream unsubscribed client=%s count=%d", self.stream.holder, len(instruments)
            )
            self._ack({
                "type": "unsubscribed",
                "instruments": [str(i.instrument_id) for i in instruments],
            })
        elif msg_type == "subscribe_orders":
            await self._subscribe_orders()
        elif msg_type == "unsubscribe_orders":
            self._unsubscribe_orders()
            self._ack({"type": "unsubscribed_orders"})
        elif msg_type == WS_SUBSCRIBE_BARS:
            try:
                bars_req = WSSubscribeBarsRequest.model_validate(msg)
            except ValueError as exc:
                self._ack({"type": "error", "message": str(exc)})
                return
            await self._subscribe_bars(bars_req)
        elif msg_type == "unsubscribe_bars":
            try:
                unsub_bars_req = WSUnsubscribeBarsRequest.model_validate(msg)
            except ValueError as exc:
                self._ack({"type": "error", "message": str(exc)})
                return
            self._unsubscribe_bars(unsub_bars_req)
            self._ack({"type": "unsubscribed_bars"})
        elif msg_type == WS_INDICATOR_SUB:
            try:
                ind_sub_req = WSIndicatorSubRequest.model_validate(msg)
            except ValueError as exc:
                self._ack({"type": "error", "message": str(exc)})
                return
            self._indicator_sub(ind_sub_req)
        elif msg_type == WS_INDICATOR_UNSUB:
            try:
                ind_unsub_req = WSIndicatorUnsubRequest.model_validate(msg)
            except ValueError as exc:
                self._ack({"type": "error", "message": str(exc)})
                return
            self._indicator_unsub(ind_unsub_req)
        elif msg_type == WS_REPLAY_START:
            try:
                replay_req = WSReplayStartRequest.model_validate(msg)
            except ValueError as exc:
                self._replay_error(str(exc))
                return
            await self._replay_start(replay_req)
        elif msg_type == WS_REPLAY_PAUSE:
            await self._replay_pause()
        elif msg_type == "replay-resume":
            await self._replay_resume()
        elif msg_type == "replay-speed":
            try:
                speed_req = WSReplaySpeedRequest.model_validate(msg)
            except ValueError as exc:
                self._replay_error(str(exc), self.replay_controller.run_id)
                await self._replay_stop()
                return
            await self._replay_speed(speed_req)
        elif msg_type == "replay-step":
            await self._replay_step()
        elif msg_type == WS_REPLAY_SEEK:
            try:
                seek_req = WSReplaySeekRequest.model_validate(msg)
            except ValueError as exc:
                self._replay_error(str(exc), self.replay_controller.run_id)
                return
            await self._replay_seek(seek_req)
        elif msg_type == "replay-stop":
            await self._replay_stop()
        elif msg_type == "stats":
            # Surface backpressure + resync health so a client can
            # observe tick drops, control pressure, and whether it
            # must reconnect for a fresh OMS snapshot.
            self._ack(outbound_queue_stats(
                dropped=self.dropped[0],
                queued_ticks=self.ticks.qsize(),
                queued_control=self.control.qsize(),
                queued_barrier=self.barrier.qsize(),
                tick_cap=self.outbound_max,
                control_cap=CONTROL_QUEUE_MAX,
                barrier_cap=BARRIER_QUEUE_MAX,
                resync_required=self.control_overflow[0],
            ))
        elif msg_type == "feed_status":
            # Pull path for the live-order gate (state/ready/generation/
            # last_event_at/age). Pushed automatically on transition.
            self._ack(feed_status_payload(self.session))
        elif msg_type == "snapshot":
            await self._snapshot_batch()
        else:
            self._ack({"type": "error", "message": f"unknown message type: {msg_type!r}"})

    def _on_order(self, order: Any) -> None:
        self.loop.call_soon_threadsafe(self._send_order, order)

    async def _subscribe_orders(self) -> None:
        if self.order_handle:
            self._ack({"type": "subscribed_orders"})
            return
        try:
            # Live broker order updates — backend if bound, else fall
            # back to the reactive bus's OrderPlaced stream (the same
            # path StreamService used; inlined here per G8 since the
            # service layer is gone).
            from tradex_domain.events import OrderPlaced
            from tradex_runtime.streaming import (
                BackendStreamSubscription,
                StreamSubscription,
            )

            backend = getattr(self.session, "_stream_backend", None)
            if backend is not None and hasattr(backend, "subscribe_orders"):
                sub = BackendStreamSubscription(
                    backend, backend.subscribe_orders(self._on_order), "orders",
                )
            else:
                disposable = self.session.bus.of_type(OrderPlaced).subscribe(self._on_order)
                sub = StreamSubscription(disposable, "orders")  # type: ignore[assignment]
            handle = sub
        except Exception as exc:  # noqa: BLE001 – no backend / not READY
            self._ack({"type": "error", "message": f"order stream unavailable: {exc}"})
            return
        self.order_handle.append(handle)
        self._ack({"type": "subscribed_orders"})

    def _unsubscribe_orders(self) -> None:
        if not self.order_handle:
            return
        handle = self.order_handle.pop()
        try:
            handle.cancel()
        except Exception:  # noqa: BLE001 – best-effort teardown
            pass

    def _normalize_ws_interval(self, interval: str) -> str:
        """REST daily is ``D``; domain Timeframe / WS is ``1d``.

        Both spellings go through the one domain path —
        :func:`to_timeframe` resolves every daily alias onto the
        canonical Timeframe, whose ``.value`` is the wire form. Total
        on purpose: an unresolvable interval passes through unchanged
        so the refusal still happens where the aggregator is built
        (inside the subscribe try), exactly as when this was a pure
        string mapping.
        """
        try:
            return to_timeframe(interval).value
        except ValueError:
            return interval

    def _send_bar_frame(self, frame: Any) -> None:
        # Replay bars deliberately do NOT come through here: the
        # controller frames its own SIM bars so it can track its own
        # bucket closure. This path is live bars only.
        if isinstance(frame, RevisedBar):
            # A late tick changed a bar that already closed. Clients re-read
            # closed bars from history; an older bar here would move them back.
            return
        self.dropped[0] += self._track_drop(self._enqueue_tick({
            "type": "bar",
            "instrument": frame.instrument,
            "interval": frame.timeframe,
            "time": frame.time,
            "open": frame.open,
            "high": frame.high,
            "low": frame.low,
            "close": frame.close,
            "volume": frame.volume,
            "closed": frame.closed,
            "source": getattr(frame, "source", "live"),
            "run_id": getattr(frame, "run_id", None),
            "provisional": bool(getattr(frame, "provisional", False)),
        }))
        self.indicator_registry.handle_bar_frame(frame)
        # A1 leftover: wire live closed bars into MISSING_BAR integrity tracker.
        # Sim bars (source="sim") must never reach the integrity tracker — replay
        # quotes are synthetic and gap detection against them is meaningless.
        if (
            getattr(frame, "closed", False) is True
            and getattr(frame, "source", "live") == "live"
        ):
            _mf = getattr(self.session, "market_feed", None)
            if _mf is not None:
                try:
                    _mf.on_bar_frame(frame)
                except Exception:
                    log.exception("on_bar_frame integrity hook failed for %s", frame.instrument)

    def _indicator_sub(self, req: WSIndicatorSubRequest) -> None:
        self.indicator_stream.sub(req.model_dump())
        for _item in req.indicators:
            self.stream.indicator_keys.add((
                str(_item.get("instrument", "")),
                self._normalize_ws_interval(str(_item.get("interval", ""))),
                tuple(str(x) for x in (_item.get("ids") or [])),
                str(_item.get("mode") or ""),
            ))
        self.stream.note_selection_change()

    def _indicator_unsub(self, req: WSIndicatorUnsubRequest) -> None:
        self.indicator_stream.unsub(req.model_dump())
        for _item in req.indicators:
            _iid = str(_item.get("instrument", ""))
            _iv = self._normalize_ws_interval(str(_item.get("interval", "")))
            _ids = tuple(str(x) for x in (_item.get("ids") or []))
            self.stream.indicator_keys = {
                spec for spec in self.stream.indicator_keys
                if not (
                    spec[0] == _iid and spec[1] == _iv
                    and (not _ids or set(_ids) <= set(spec[2]))
                )
            }
        self.stream.note_selection_change()

    def _make_aggregator(self,
        inst_id: str,
        interval: str,
        *,
        run_id: str | None = None,
        provisional: bool = False,
    ) -> Any:
        return self.bar_agg_registry.get_or_create(
            instrument_id=inst_id,
            timeframe_value=self._normalize_ws_interval(interval),
            on_frame=self._send_bar_frame,
            run_id=run_id,
            provisional=provisional,
        )

    def _on_bar_quote(self, quote: Quote) -> None:
        """Route a quote into any matching per-connection aggregator."""
        iid = str(quote.instrument.instrument_id)
        ts = quote.timestamp if quote.timestamp is not None else None
        if ts is None:
            return
        ist = IST_ZONE
        ts_ist = (
            ts.astimezone(ist).replace(tzinfo=None)
            if ts.tzinfo is not None
            else ts
        )
        for (bar_iid, _bar_iv), agg in list(self.bar_aggregators.items()):
            if bar_iid != iid:
                continue
            price = quote.ltp.value
            volume = quote.volume.value if quote.volume is not None else None
            try:
                agg.on_quote(ts_ist, price, day_volume=volume)
            except Exception:
                log.exception("bar aggregation failed for %s", iid)

    def _on_bar_quote_threadsafe(self, quote: Quote) -> None:
        try:
            self.loop.call_soon_threadsafe(self._on_bar_quote, quote)
        except RuntimeError:
            return

    async def _subscribe_bars(self, req: WSSubscribeBarsRequest) -> None:
        raw = req.bars or req.instruments
        if not isinstance(raw, list) or not raw:
            self._ack({
                "type": "error",
                "message": "subscribe_bars needs 'bars': [{instrument, interval}]",
            })
            return
        added: list[tuple[str, str]] = []
        pending: list[tuple[tuple[str, str], Any]] = []
        pending_keys: set[tuple[str, str]] = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            iid = str(item.get("instrument", ""))
            interval = self._normalize_ws_interval(str(item.get("interval", "1m")))
            key = (iid, interval)
            if key in pending_keys:
                continue
            try:
                last_closed, current_bucket, provisional = _parse_bar_seed(
                    item,
                    iid=iid,
                    interval=interval,
                )
            except (ValueError, KeyError, TypeError, OverflowError, OSError) as exc:
                for _, candidate in pending:
                    candidate.dispose(flush=False)
                self._ack({"type": "error", "message": f"bad bar subscription {key}: {exc}"})
                return
            existing = self.bar_aggregators.get(key)
            try:
                aggregator = existing or self._make_aggregator(
                    iid,
                    interval,
                    provisional=provisional,
                )
                if existing is None:
                    pending.append((key, aggregator))
                else:
                    self.stream.selection_nonce += 1
                _apply_bar_seed(aggregator, last_closed, current_bucket, provisional)
            except (ValueError, KeyError, TypeError, OverflowError, OSError) as exc:
                for _, candidate in pending:
                    candidate.dispose(flush=False)
                self._ack({"type": "error", "message": f"bad bar subscription {key}: {exc}"})
                return
            if existing is not None:
                continue
            pending_keys.add(key)
            added.append(key)
        for key, aggregator in pending:
            self.bar_aggregators[key] = aggregator
            self.stream.bar_keys.add(key)
        self.stream.note_selection_change()
        if not self.bar_disposables:
            self.bar_disposables.append(self.bus.of_type(Quote).subscribe(self._on_bar_quote_threadsafe))
        self._ack({
            "type": "subscribed_bars",
            "bars": [f"{i}|{iv}" for i, iv in added],
            "active": len(self.bar_aggregators),
        })

    def _unsubscribe_bars(self, req: WSUnsubscribeBarsRequest) -> None:
        raw = req.bars
        if not isinstance(raw, list):
            return
        for item in raw:
            if isinstance(item, dict):
                key = (
                    str(item.get("instrument", "")),
                    self._normalize_ws_interval(str(item.get("interval", ""))),
                )
            else:
                iid, _, interval = str(item).partition("|")
                key = (iid, self._normalize_ws_interval(interval))
            _handle = self.bar_aggregators.pop(key, None)
            if _handle is not None:
                try:
                    _handle.dispose(flush=False)
                except Exception:  # noqa: BLE001 — release is best-effort
                    pass
            self.stream.bar_keys.discard(key)
        self.stream.note_selection_change()

    def _replay_control(self, frame: dict[str, Any]) -> None:
        if not _enqueue_control(self.control, frame) and not self.control_overflow[0]:
            self.control_overflow[0] = True
            self._track_drop(1)
            log.error(
                "replay control frame dropped (cap=%d) type=%s; closing "
                "client to force resync",
                CONTROL_QUEUE_MAX,
                frame.get("type"),
            )

    def _replay_barrier(self, frame: dict[str, Any]) -> None:
        """Enqueue a lifecycle frame that must not overtake queued bars.

        Used for ``replay_stepped`` and the ``replay_paused`` that follows
        it. The writer will not send one until the tick queue is empty,
        which is what makes "the bar you stepped over has arrived" true on
        the wire rather than only inside the controller.

        Bounded with the control lane's never-evict policy: on overflow
        the frame is refused and the connection is flagged for the
        resync close, rather than the queue growing without limit or a
        step ack being silently evicted.
        """
        if not _enqueue_barrier(self.barrier, frame) and not self.control_overflow[0]:
            self.control_overflow[0] = True
            self._track_drop(1)
            log.error(
                "barrier queue overflow (cap=%d) type=%s; closing "
                "client to force resync",
                BARRIER_QUEUE_MAX,
                frame.get("type"),
            )

    async def _await_ticks_idle(self) -> None:
        """Block until the tick queue is empty (writer has drained bars).

        Bound so a wedged writer cannot hang a step forever.
        """
        for _ in range(200):
            if self.ticks.empty():
                return
            await asyncio.sleep(0.01)
        log.warning("tick queue still non-empty after step drain wait")

    def _replay_error(self, message: str, run_id: str | None = None) -> None:
        frame: dict[str, Any] = {
            "type": "replay-error",
            "message": str(message),
        }
        if run_id is not None:
            frame["run_id"] = run_id
        self._replay_control(frame)

    def _send_replay_bar(self, frame: dict[str, Any]) -> None:
        """Replay bars stay on the lossy tick queue (market-data policy)."""
        self.dropped[0] += self._track_drop(self._enqueue_tick(frame))

    def _replay_aggregator(self,
        instrument: str, interval: str, run_id: str, on_frame: Any
    ) -> Any:
        """Replay bars are SIM-sourced, so they get their own aggregator.

        Deliberately not the live key: the registry keys replay entries
        by ``run_id``, so a synthetic tick path can never touch the
        live aggregator the missing-bar integrity tracker watches.
        """
        return self.bar_agg_registry.get_or_create(
            instrument_id=instrument,
            timeframe_value=self._normalize_ws_interval(interval),
            on_frame=on_frame,
            run_id=run_id,
        )

    async def _replay_start(self,
        req: WSReplayStartRequest, dataset: tuple[Any, ...] | None = None
    ) -> None:
        msg_dict = {k: v for k, v in req.model_dump().items() if v is not None}
        try:
            params = parse_replay_start(msg_dict)
        except ValueError as exc:
            self._replay_error(str(exc))
            return
        try:
            await self.replay_controller.start(params, dataset=dataset)
            record_run_status(self.app, self.replay_controller.run_id, "running")
        except ValueError as exc:
            # A client-caused refusal (no datalake history, empty or
            # non-M1 dataset). The controller has already emitted the
            # ``replay_error`` frame; nothing more to do here.
            log.debug("replay_start refused for %s: %s", params.instrument, exc)
        except ReplayTransitionError as exc:
            self._replay_error(str(exc), self.replay_controller.run_id)
        except RuntimeError as exc:
            # Client-visible run refusal (no process-wide guard anymore:
            # runs are run-scoped, T5). Also a client-visible condition.
            self._replay_error(str(exc))
        except Exception:
            # A defect in this process, not a client problem. Log it loudly
            # and re-raise so it is not laundered into a "replay did not
            # start" reply: catching Exception here hid a NameError in
            # this module behind that reply for a whole debugging pass.
            log.exception("replay_start failed for %s", params.instrument)
            raise

    async def _replay_pause(self) -> None:
        try:
            await self.replay_controller.pause()
        except ReplayTransitionError as exc:
            self._replay_error(str(exc), self.replay_controller.run_id)

    async def _replay_resume(self) -> None:
        try:
            await self.replay_controller.resume()
        except ReplayTransitionError as exc:
            self._replay_error(str(exc), self.replay_controller.run_id)

    async def _replay_step(self) -> None:
        try:
            await self.replay_controller.step()
        except ReplayTransitionError as exc:
            self._replay_error(str(exc), self.replay_controller.run_id)

    async def _replay_seek(self, req: WSReplaySeekRequest) -> None:
        try:
            await self.replay_controller.seek(req.model_dump())
        except ReplayTransitionError as exc:
            self._replay_error(str(exc), self.replay_controller.run_id)

    async def _replay_speed(self, req: WSReplaySpeedRequest) -> None:
        try:
            self.replay_controller.set_speed(req.speed)
        except (ReplayTransitionError, ValueError) as exc:
            self._replay_error(str(exc), self.replay_controller.run_id)
            await self.replay_controller.stop()

    async def _replay_stop(self, silent: bool = False) -> None:
        # The ``replay-stop`` WS message is the stop command (INT ruling,
        # T6): stopping releases the run — recorded for the job-status
        # query — and never touches the bound live/paper session.
        stopping_run_id = self.replay_controller.run_id
        await self.replay_controller.stop()
        record_run_status(self.app, stopping_run_id, "stopped")

    async def _snapshot(self, instruments: list[Any]) -> None:
        """Push one-shot REST quotes (and depth when requested).

        Opt-in (``"snapshot": true``) because a large set would hammer
        the provider's REST endpoint. Quotes come from one batch call per
        500 instruments; a slow/failed fetch for one instrument never
        blocks the rest.
        """
        def _push(inst: Any, quote: Any) -> None:
            # A paper session answers with the lake's last close through
            # the broker's own reference price (price_paper_from_lake).
            if quote is not None and inst.instrument_id in self.wanted:
                self.loop.call_soon_threadsafe(self._send_quote, quote)

        def _batch() -> list[Any]:
            """Send what the batch returns; give back what to ask singly."""
            missing: list[Any] = []
            for start in range(0, len(instruments), _QUOTE_BATCH):
                chunk = instruments[start : start + _QUOTE_BATCH]
                try:
                    quotes = data_broker(self.session).quote_batch(chunk)
                except (RateLimitError, BudgetExhaustedError) as exc:
                    # Asking one by one would only deepen the limit.
                    log.warning("snapshot quotes skipped: %s", type(exc).__name__)
                    return []
                except Exception as exc:  # noqa: BLE001 — any other failure: ask singly
                    if not isinstance(exc, CapabilityNotSupportedError):
                        log.warning(
                            "snapshot batch failed, asking singly: %s", type(exc).__name__
                        )
                    quotes = {}
                for inst in chunk:
                    quote = quotes.get(inst.instrument_id)
                    if quote is None:
                        missing.append(inst)
                    else:
                        _push(inst, quote)
            return missing

        def _quote(inst: Any) -> None:
            try:
                quote = data_broker(self.session).get_quote(inst)
            except Exception:  # noqa: BLE001 — best-effort snapshot
                return
            _push(inst, quote)

        def _depth(inst: Any) -> None:
            try:
                depth = data_broker(self.session).depth(inst)
            except Exception:  # noqa: BLE001 — best-effort snapshot
                return
            if inst.instrument_id in self.wanted:
                self.loop.call_soon_threadsafe(self._send_depth, depth)

        missing = await asyncio.to_thread(_batch)
        await asyncio.gather(*(asyncio.to_thread(_quote, inst) for inst in missing))
        # Depth after quotes: _send_depth takes its ltp from the last quote.
        await asyncio.gather(*(
            asyncio.to_thread(_depth, inst)
            for inst in instruments
            if self.depth_mode.get(inst.instrument_id, "off") != "off"
        ))

    async def _snapshot_batch(self) -> None:
        """Tap-first snapshot for the whole selection, then snapshot_complete."""
        if self.stream.wanted:
            await self._snapshot(list(self.stream.wanted.values()))
        for _tap in self.stream.snapshot_tap_payloads():
            _enqueue_barrier(self.barrier, _tap)
        _enqueue_barrier(self.barrier, {
            "type": "snapshot_complete",
            "stream": self.stream.stream_id,
        })

    def _on_quote(self, quote: Quote) -> None:
        self.loop.call_soon_threadsafe(self._send_quote, quote)

    def _on_depth(self, depth: Depth) -> None:
        self.loop.call_soon_threadsafe(self._send_depth, depth)

    def _on_fill(self, event: OrderFilled) -> None:
        self.loop.call_soon_threadsafe(self._send_fill, event)

    def _stream_teardown(self) -> None:
        """Eviction teardown (detach grace expired): dispose producers."""
        holds_feed = self.registry is not None and bool(self.stream.wanted)
        if holds_feed:
            # Off the loop: the registry lock is held across other clients' broker calls.
            self.loop.run_in_executor(
                None, self._release_feed, list(self.stream.wanted.values())
            )
        if self.stream.indicator_registry is not None:
            try:
                self.stream.indicator_registry.close()
            except Exception:  # noqa: BLE001 — defensive teardown
                log.exception("indicator registry close failed")
        while self.stream.order_handle:
            _handle = self.stream.order_handle.pop()
            try:
                _handle.cancel()
            except Exception:  # noqa: BLE001 — best-effort teardown
                pass
        for _agg_handle in list(self.bar_aggregators.values()):
            try:
                _agg_handle.dispose(flush=False)
            except Exception:  # noqa: BLE001 — defensive teardown
                pass
        self.bar_aggregators.clear()
        for _d in list(self.bar_disposables):
            try:
                _d.dispose()
            except Exception:  # noqa: BLE001 — defensive teardown
                pass
        self.bar_disposables.clear()
        for _d in list(self.disposables):
            try:
                _d.dispose()
            except Exception:  # noqa: BLE001 — defensive teardown
                pass
        self.disposables.clear()
        if not holds_feed:  # otherwise _release_feed logs it, once the release succeeds
            log.info("stream released client=%s", self.stream.holder)

    def _release_feed(self, instruments: list[Any]) -> None:
        try:
            self.registry.unsubscribe(instruments, client=self.stream.holder)
        except Exception:  # noqa: BLE001 — nothing awaits this worker
            log.warning("stream release failed client=%s", self.stream.holder, exc_info=True)
        else:
            log.info("stream released client=%s", self.stream.holder)


async def ws_stream(
    app: Any,
    ws: WebSocket,
    session: Any,
    registry: Any,
    outbound_max: int,
    normalize_depth: Any,
) -> None:
    """Bridge the ReactiveBus onto a single /ws/stream client.

    Args:
        app: The FastAPI app (kept for symmetry / future state lookups).
        ws: The WebSocket connection.
        session: The bound ``TradingSession`` (``None`` for paper).
        registry: The per-app ``FeedRegistry`` (``None`` if no live feed).
        outbound_max: Per-connection outbound tick queue capacity.
        normalize_depth: Depth-mode normalizer shared with MarketFeed.
    """
    await _WsClientSession(app, ws, session, registry, outbound_max, normalize_depth).run()
