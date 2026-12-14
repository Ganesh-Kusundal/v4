"""Live feed hub: refcounted broker subscriptions, fan-out and cold failover."""

from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

from tradex_domain.constants import RECOVERY_TRIGGERS
from tradex_domain.enums import Timeframe
from tradex_domain.events import FeedGapDetected
from tradex_domain.instruments import Instrument
from tradex_domain.market import Depth, Quote
from tradex_domain.market_calendar import IST, to_ist_naive

from tradex_market_data.aggregator import BarAggregator, BarFrame, RevisedBar
from tradex_market_data.config import GatewayConfig
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.feed.connection_manager import Connection, ConnectionManager
from tradex_market_data.feed.connector_workers import ConnectorWorkers
from tradex_market_data.feed.freshness import FreshnessTracker
from tradex_market_data.feed.integrity import FeedIntegrityTracker
from tradex_market_data.feed.readiness import FeedReadiness, FeedState
from tradex_market_data.feed.rebalance_actor import RebalanceActor
from tradex_market_data.feed.router import MarketDataRouter
from tradex_market_data.feed.tape import TapeRecorder
from tradex_market_data.quotes import CachedDepth, depth_payload, quote_payload

log = logging.getLogger(__name__)

#: Per-client socket queue sizes. Defined HERE (Increment 3c) - they were
#: previously dead constants in this module while stream.py hardcoded its
#: own copies. ``tradex_gateway.routes.stream`` imports these, so the hub's
#: overflow accounting and the queues built there share one source.
_TICK_QUEUE_MAX = 4096
_CONTROL_QUEUE_MAX = 256

#: Ops whose frames supersede themselves per instrument while a drain is
#: pending. Depth frames are full snapshots and quotes are last-price updates,
#: so keeping only the newest of each loses nothing.
_COALESCED_OPS = frozenset({"quote", "depth"})


@dataclass(frozen=True)
class _Subscription:
    mode: str
    levels: int
    timeframe: str


@dataclass
class _Client:
    client_id: str
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue
    control: asyncio.Queue
    instruments: dict[str, Instrument] = field(default_factory=dict)
    subscriptions: dict[str, _Subscription] = field(default_factory=dict)
    subscription_map: dict[str, list[str]] = field(default_factory=dict)
    close_requested: bool = False
    dropped: int = 0
    # 3c scheduling-backlog state, all guarded by ``send_lock``: the latest
    # not-yet-scheduled frame per (op, instrument) — coalescing replaces the
    # value in place instead of scheduling another callback — plus whether a
    # drain callback is already pending on the client loop.
    send_lock: threading.Lock = field(default_factory=threading.Lock)
    pending_quotes: dict[str, dict[str, Any]] = field(default_factory=dict)
    send_scheduled: bool = False


@dataclass
class _Wanted:
    """The union of every client's subscriptions, grouped by feed kind."""

    quotes: dict[str, Instrument] = field(default_factory=dict)
    depths: dict[str, Instrument] = field(default_factory=dict)
    greeks: dict[str, Instrument] = field(default_factory=dict)
    bars: set[tuple[str, str]] = field(default_factory=set)
    levels: int = 5


class _BrokerFeed:
    """One broker's upstream subscriptions for the current wanted sets.

    Every handler is bound to the ``Connection`` generation it was registered
    under (T35). The broker backend keeps its handler for the life of the socket,
    so ``unsubscribe`` does not unbind it: without the captured generation a
    superseded depth stream keeps publishing into the client after the hub has
    re-opened it.
    """

    def __init__(self, runtime: BrokerRuntime, hub: LiveHub) -> None:
        self.runtime = runtime
        self.name = runtime.name
        broker = runtime.broker
        if broker is None:
            raise ValueError(f"broker runtime {runtime.name} has no adapter")
        self.broker = cast(Any, broker)
        self.hub = hub
        self._lock = threading.RLock()
        self._quotes: dict[str, Instrument] = {}
        self._depths: dict[str, Instrument] = {}
        self._greeks: dict[str, Instrument] = {}
        self._levels = 0
        self._quote_sub: Any | None = None
        self._extra_quote_subs: list[Any] = []  # incremental adds on the same socket
        self._depth_sub: Any | None = None
        self._greeks_sub: Any | None = None
        self._quote_conn: Connection | None = None
        self._depth_conn: Connection | None = None
        self._greeks_conn: Connection | None = None
        self._depth_refused: tuple[frozenset[str], int] | None = None
        # A handler registered before any connection exists is unfenced, so the
        # default capture is ``None`` rather than a generation. ``_quote_cb``
        # must stay the *same object* for the life of one quote socket: the
        # backends key handlers by ``id(handler)``, so a fresh closure per
        # incremental ``subscribe_quotes`` would register a duplicate and publish
        # every tick twice.
        self._quote_cb = self._make_quote_cb(None)

    def _make_quote_cb(self, conn: Connection | None) -> Callable[[Quote], None]:
        def on_quote(quote: Quote) -> None:
            if not self._current(conn, "quote"):
                return
            self.hub._publish_quote(quote, self.name)

        return on_quote

    def _make_depth_cb(self, conn: Connection | None) -> Callable[[Depth], None]:
        def on_depth(depth: Depth) -> None:
            if not self._current(conn, "depth"):
                return
            self.hub._publish_depth(depth, self.name)

        return on_depth

    def _current(self, conn: Connection | None, kind: str) -> bool:
        if self.hub._connections.is_current(conn):
            return True
        self.hub._note_stale_callback(self.name, kind)
        return False

    def _acquire(self, kind: str) -> Connection | None:
        conn = self.hub._connections.acquire(self.name, kind)
        if conn is None:
            self.hub._note_socket_refused(self.name, kind)
        return conn

    def _io(self, kind: str, fn: Callable[[], Any]) -> Any:
        """Broker I/O runs on the (broker, kind) connector worker, never on
        the caller's thread (T36/G2). The feed lock still serializes sync_*
        per feed; the hub switch lock is never held across this wait."""
        return self.hub._workers.call_sync(self.name, kind, fn)

    def supports_option_greeks(self) -> bool:
        return callable(getattr(self.broker, "subscribe_option_greeks", None))

    def sync_option_greeks(self, instruments: Mapping[str, Instrument]) -> None:
        sub_fn = getattr(self.broker, "subscribe_option_greeks", None)
        if not callable(sub_fn):
            return
        with self._lock:
            if dict(instruments) == self._greeks:
                return
            # No per-instrument greeks unsubscribe exists, and the shared
            # unsubscribe_instruments path would decrement quote refs — so a
            # changed set means dropping the whole greeks subscription and
            # re-subscribing the new one.
            if self._greeks_sub is not None:
                sub = self._greeks_sub
                try:
                    self._io("greeks", lambda: self.broker.unsubscribe(sub))
                except Exception:  # noqa: BLE001 - teardown is best effort
                    pass
                self._greeks_sub = None
            self._greeks = {}
            self.hub._connections.release(self._greeks_conn)
            self._greeks_conn = None
            if not instruments:
                return
            self._greeks_conn = self._acquire("greeks")
            if self._greeks_conn is None:
                return
            greeks_values = list(instruments.values())
            greeks_cb = self._make_quote_cb(self._greeks_conn)
            try:
                self._greeks_sub = self._io("greeks", lambda: sub_fn(greeks_values, greeks_cb))
            except Exception:
                self.hub._connections.release(self._greeks_conn)
                self._greeks_conn = None
                raise
            self._greeks = dict(instruments)

    def sync_quotes(self, instruments: Mapping[str, Instrument]) -> None:
        with self._lock:
            add = [inst for iid, inst in instruments.items() if iid not in self._quotes]
            remove = [inst for iid, inst in self._quotes.items() if iid not in instruments]
            if add:
                if self._quote_sub is None:
                    self._quote_conn = self._acquire("quotes")
                    if self._quote_conn is None:
                        return
                    # New socket, new generation: the handler must carry it.
                    self._quote_cb = self._make_quote_cb(self._quote_conn)
                    self._quote_sub = self._io(
                        "quotes", lambda: self.broker.subscribe_quotes(add, self._quote_cb)
                    )
                else:
                    # Same socket, same generation: re-binding a fresh handler
                    # here would register a duplicate (backends key by
                    # ``id(handler)``), so the live callback is reused.
                    extra = self._io(
                        "quotes", lambda: self.broker.subscribe_quotes(add, self._quote_cb)
                    )
                    if extra is not None:
                        self._extra_quote_subs.append(extra)
            if remove:
                # Named, so only the quote hold goes: depth and greeks streams
                # on the same instrument keep theirs.
                sub = self._quote_sub
                self._io(
                    "quotes",
                    lambda: self.broker.unsubscribe_instruments(remove, subscription=sub),
                )
            self._quotes = dict(instruments)

    def has_depths(self) -> bool:
        with self._lock:
            return bool(self._depths)

    def sync_depth(self, instruments: Mapping[str, Instrument], levels: int) -> None:
        with self._lock:
            if levels == self._levels and set(instruments) == set(self._depths):
                return
            refused_key = (frozenset(instruments), levels)
            if self._depth_refused == refused_key:
                # Declined once for exactly this request. Retrying on every
                # rebalance tick would count a refusal per second; a changed
                # instrument set or depth level clears it and tries again.
                return
            if self._depth_sub is not None:
                self._stop_depth()
            if not instruments:
                return
            self._depth_conn = self._acquire("depth")
            if self._depth_conn is None:
                self._depth_refused = refused_key
                return
            try:
                self._depth_sub = self._subscribe_depth(
                    list(instruments.values()), levels, self._depth_conn
                )
            except Exception:
                self.hub._connections.release(self._depth_conn)
                self._depth_conn = None
                raise
            self._depths = dict(instruments)
            self._levels = levels

    def _subscribe_depth(self, instruments: list[Instrument], levels: int, conn: Connection) -> Any:
        handler = self._make_depth_cb(conn)
        declared = int(getattr(self.runtime.capabilities, "depth_levels", 0) or 0)
        deep = getattr(self.broker, "subscribe_depth_30", None)
        if levels > 5 and declared >= 30 and callable(deep):
            return self._io("depth", lambda: deep(instruments, handler))
        return self._io("depth", lambda: self.broker.subscribe_depth(instruments, handler))

    def _stop_depth(self) -> None:
        self._depth_refused = None
        if self._depth_sub is not None:
            sub = self._depth_sub
            try:
                self._io("depth", lambda: self.broker.unsubscribe(sub))
            except Exception:  # noqa: BLE001 - teardown is best effort
                pass
            self._depth_sub = None
        # No unsubscribe_instruments here: unsubscribe(sub) already released the
        # depth holds, and the instrument-wide drop would take the quote holds.
        self._depths = {}
        self._levels = 0
        self.hub._connections.release(self._depth_conn)
        self._depth_conn = None

    def stop(self) -> None:
        with self._lock:
            # Released by named subscription: an instrument-wide drop would take
            # holds belonging to other subscriptions on the same instrument.
            for kind, subscription in (
                ("quotes", self._quote_sub),
                *(("quotes", extra) for extra in self._extra_quote_subs),
                ("depth", self._depth_sub),
                ("greeks", self._greeks_sub),
            ):
                if subscription is not None:
                    try:
                        self._io(kind, lambda sub=subscription: self.broker.unsubscribe(sub))
                    except Exception:  # noqa: BLE001 - teardown is best effort
                        pass
            for conn in (self._quote_conn, self._depth_conn, self._greeks_conn):
                self.hub._connections.release(conn)
            self._quote_sub = None
            self._extra_quote_subs = []
            self._depth_sub = None
            self._greeks_sub = None
            self._quote_conn = None
            self._depth_conn = None
            self._greeks_conn = None
            self._quotes = {}
            self._depths = {}
            self._greeks = {}
            self._levels = 0
            self._depth_refused = None




#: Client-wire state per FSM state (existing op vocabulary, unchanged).
_CLIENT_STATE: dict[FeedState, str] = {
    FeedState.NEW: "halted",
    FeedState.CONNECTING: "switching",
    FeedState.READY: "ready",
    FeedState.DEGRADED: "degraded",
    FeedState.SWITCHING: "switching",
    FeedState.NO_FEED: "degraded",
    FeedState.HALTED: "halted",
}


class LiveHub:
    def __init__(
        self,
        config: GatewayConfig,
        router: MarketDataRouter,
        directory: InstrumentDirectory,
        runtimes: Mapping[str, BrokerRuntime],
        *,
        clock: Callable[[], float] = time.monotonic,
        on_event: Callable[[str], None] | None = None,
        quote_sink: Callable[[dict[str, Any]], None] | None = None,
        connections: ConnectionManager | None = None,
        wall_clock: Callable[[], datetime] | None = None,
        on_gauge: Callable[[str, float], None] | None = None,
        bus: Any | None = None,
        readiness: FeedReadiness | None = None,
        recorder: TapeRecorder | None = None,
        integrity: FeedIntegrityTracker | None = None,
        recovery: Any | None = None,
    ) -> None:
        # T2 grafts from the runtime stack (FeedService): bus publish, tape,
        # integrity tracker, recovery with epochs, readiness flag. All
        # optional so existing hub callers/tests are unchanged; when bound,
        # every accepted quote/depth takes the same path as FeedService.
        self._bus = bus
        self._readiness = readiness
        self._recorder = recorder
        self._integrity = integrity
        self._recovery = recovery
        self._config = config
        self._router = router
        self._directory = directory
        self._runtimes = dict(runtimes)
        self._clock = clock
        self._event = on_event or (lambda _name: None)
        self._on_gauge = on_gauge
        self._quote_sink = quote_sink or (lambda _payload: None)
        self._clients: dict[str, _Client] = {}
        self._active: str | None = None
        self._feed: _BrokerFeed | None = None
        # Freshness state owned by FreshnessTracker (T37+): tick timestamps,
        # staleness, eligibility and market-session gating in one component.
        self._freshness = FreshnessTracker(
            clock, stale_after_seconds=config.stale_after_seconds, wall_clock=wall_clock
        )
        self._wall_clock = wall_clock or (lambda: datetime.now(IST))
        self._stale_suppressed_logged = False
        self._last_depth: dict[str, CachedDepth] = {}
        self._aggregators: dict[tuple[str, str], BarAggregator] = {}
        self._bar_lock = threading.RLock()
        # Serializes switches and teardown across threads; it may span broker
        # calls. The state lock `_lock` is the one never held across broker I/O.
        self._switch_lock = threading.RLock()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._supervisor: RebalanceActor | None = None
        self._workers = ConnectorWorkers(timeout=config.request_timeout)
        self._next_switch_at = 0.0
        self._stale_snapshot: set[str] = set()
        self._switch_level = 0
        self._feed_state = FeedState.NEW
        self._halted_since: float | None = None
        self._halt_broadcast = False
        self._last_active: str | None = None
        self._connections = connections or ConnectionManager(brokers=self._runtimes.keys())
        self._stale_episode_recorded = False
        self._healthy_since: dict[str, float] = {}
        self._probe_at: dict[str, float] = {}

    # -- client lifecycle -------------------------------------------------
    def add_client(
        self,
        client_id: str,
        loop: asyncio.AbstractEventLoop,
        queue: asyncio.Queue,
        control: asyncio.Queue,
    ) -> None:
        with self._lock:
            self._clients[client_id] = _Client(client_id, loop, queue, control)

    def client_count(self) -> int:
        with self._lock:
            return len(self._clients)

    def remove_client(self, client_id: str) -> None:
        with self._lock:
            self._clients.pop(client_id, None)
        self._supervisor_rebalance()

    def subscribe(
        self,
        client_id: str,
        instrument_ids: list[str],
        mode: str,
        levels: int,
        timeframe: str = "1m",
    ) -> dict[str, Any]:
        if len(instrument_ids) > self._config.max_subscriptions:
            return _error("too_many_subscriptions", "subscription limit exceeded")
        if mode not in {"quote", "depth", "option_greeks", "bars"}:
            return _error("invalid_request", f"invalid mode: {mode!r}")
        if mode == "bars":
            try:
                Timeframe(timeframe)
            except ValueError:
                return _error("invalid_request", f"invalid timeframe: {timeframe!r}")
        accepted: list[str] = []
        errors: dict[str, str] = {}
        resolved: dict[str, Instrument] = {}
        for raw in instrument_ids:
            try:
                # ``capability="live"`` is the whole ``YH:`` guard on this path: the WS
                # surface has no ``broker=`` pin, so ``route()``/``refuse_exclusive()``
                # never run and the refusal comes from Yahoo not declaring "live" in
                # ``yahoo.CAPABILITIES``. Pinned by
                # ``test_yahoo.py::test_the_live_capability_tuple_is_what_refuses_yh``.
                item = self._directory.resolve(raw, capability="live")
            except Exception as exc:  # noqa: BLE001 - one bad ID must not fail the rest
                errors[raw] = str(exc)
                continue
            key = str(item.instrument_id)
            resolved[key] = item.instrument
            accepted.append(key)
        with self._lock:
            client = self._clients.get(client_id)
            if client is None:
                return _error("unknown_client", "client is not registered")
            added = [key for key in accepted if key not in client.subscriptions]
            if len(client.subscriptions) + len(added) > self._config.max_subscriptions:
                return _error("too_many_subscriptions", "subscription limit exceeded")
            client.instruments.update(resolved)
            clamped_levels = max(1, min(30, levels))
            for key in accepted:
                client.subscriptions[key] = _Subscription(mode, clamped_levels, timeframe)
            subscription_id = uuid.uuid4().hex
            client.subscription_map[subscription_id] = list(accepted)
        try:
            broker = self._supervisor_rebalance(strict=True)
        except Exception as exc:  # noqa: BLE001 - never ack a subscribe that did not bind
            # The client was told it failed, so a later rebalance must not bind it.
            with self._lock:
                client = self._clients.get(client_id)
                if client is not None:
                    client.subscription_map.pop(subscription_id, None)
                    for key in added:
                        client.subscriptions.pop(key, None)
                        client.instruments.pop(key, None)
            return _error("feed_unavailable", type(exc).__name__)
        return {
            "op": "ack",
            "subscription_id": subscription_id,
            "instruments": accepted,
            "mode": mode,
            "levels": max(1, min(30, levels)),
            "timeframe": timeframe,
            "broker": broker,
            "errors": errors,
        }

    def unsubscribe(
        self,
        client_id: str,
        instrument_ids: list[str] | None = None,
        subscription_id: str | None = None,
    ) -> dict[str, Any]:
        removed: list[str] = []
        with self._lock:
            client = self._clients.get(client_id)
            if client is None:
                return _error("unknown_client", "client is not registered")
            if subscription_id:
                targets = client.subscription_map.pop(subscription_id, [])
            elif instrument_ids is not None:
                requested = set(instrument_ids)
                targets = [key for key in client.subscriptions if key in requested]
                for sid, keys in list(client.subscription_map.items()):
                    remaining = [key for key in keys if key not in requested]
                    if remaining:
                        client.subscription_map[sid] = remaining
                    else:
                        client.subscription_map.pop(sid, None)
            else:
                targets = list(client.subscriptions)
                client.subscription_map.clear()
            for key in targets:
                if any(key in keys for keys in client.subscription_map.values()):
                    continue
                client.subscriptions.pop(key, None)
                client.instruments.pop(key, None)
                removed.append(key)
        self._supervisor_rebalance()
        return {"op": "ack", "unsubscribed": removed}

    def close_requested(self, client_id: str) -> bool:
        if self._stop.is_set():  # stop() clears the registry; the writer must still see it
            return True
        with self._lock:
            client = self._clients.get(client_id)
            return bool(client is not None and client.close_requested)

    # -- fan-out ----------------------------------------------------------
    # -- T2 grafts from the runtime feed stack -------------------------
    def set_recovery(self, recovery: Any) -> None:
        self._recovery = recovery

    def request_recovery(self) -> bool:
        """Trigger bound recovery (epoch-aware via the coordinator)."""
        recovery = self._recovery
        if recovery is None:
            return False
        try:
            recovery.recover()
        except TypeError:
            recovery.recover()
        return True

    def _publish_violations(self, instrument: Any, violations: Any) -> None:
        trigger = False
        for kind in violations:
            kind_str = str(getattr(kind, "value", kind))
            if self._bus is not None:
                self._bus.publish(FeedGapDetected(instrument=instrument, kind=kind_str))
            if kind_str in RECOVERY_TRIGGERS:
                trigger = True
        if trigger and self._recovery is not None:
            threading.Thread(target=self.request_recovery, daemon=True).start()

    def _graft_quote(self, quote: Quote) -> None:
        if self._bus is not None:
            self._bus.publish(quote)
        if self._readiness is not None and isinstance(quote.timestamp, datetime):
            self._readiness.record_event(quote.timestamp)
        if self._recorder is not None:
            self._recorder.record(quote)
        if self._integrity is not None:
            self._publish_violations(
                quote.instrument, self._integrity.on_quote(quote)
            )

    def _publish_quote(self, quote: Quote, broker_name: str) -> None:
        instrument_id = str(quote.instrument.instrument_id)
        with self._lock:
            if broker_name != self._active:
                return
            self._freshness.record_tick(instrument_id)
            if quote.depth is not None:
                self._last_depth[instrument_id] = CachedDepth(
                    depth=quote.depth,
                    broker=broker_name,
                    received_at=datetime.now(UTC),
                )
            clients = list(self._clients.values())
        self._graft_quote(quote)
        payload = quote_payload(quote, broker_name)
        self._quote_sink(payload)
        bar_timeframes: set[str] = set()
        for client in clients:
            subscription = client.subscriptions.get(instrument_id)
            if subscription is None:
                continue
            if subscription.mode in {"quote", "option_greeks"}:
                self._send(client, {"op": "quote", **payload})
            elif subscription.mode == "bars":
                bar_timeframes.add(subscription.timeframe)
        if bar_timeframes and quote.ltp is not None:
            ts_ist = to_ist_naive(quote.timestamp)
            price = quote.ltp.value
            volume = quote.volume.value if quote.volume is not None else None
            with self._bar_lock:
                for tf in sorted(bar_timeframes):
                    agg = self._aggregators.get((instrument_id, tf))
                    if agg is None:
                        agg = BarAggregator(
                            instrument_id,
                            Timeframe(tf),
                            on_frame=self._on_bar_frame,
                            now=self._clock,
                        )
                        self._aggregators[(instrument_id, tf)] = agg
                    agg.on_quote(ts_ist, price, volume)

    def _on_bar_frame(self, frame: BarFrame | RevisedBar) -> None:
        # A late tick arrives wrapped in RevisedBar (the corrected frame is
        # ``frame.frame``); unwrap so the payload reads BarFrame fields.
        frame = frame.frame if isinstance(frame, RevisedBar) else frame
        if self._integrity is not None:
            self._publish_violations(None, self._integrity.on_bar(frame))
        payload = _bar_payload(frame)
        with self._lock:
            clients = list(self._clients.values())
        for client in clients:
            subscription = client.subscriptions.get(frame.instrument)
            if (
                subscription is not None
                and subscription.mode == "bars"
                and subscription.timeframe == frame.timeframe
            ):
                self._send(client, payload)

    def _publish_depth(self, depth: Depth, broker_name: str) -> None:
        instrument_id = str(depth.instrument.instrument_id)
        with self._lock:
            if broker_name != self._active:
                return
            self._freshness.record_tick(instrument_id)
            self._last_depth[instrument_id] = CachedDepth(
                depth=depth,
                broker=broker_name,
                received_at=datetime.now(UTC),
            )
            clients = list(self._clients.values())
        if self._bus is not None:
            self._bus.publish(depth)
        if self._integrity is not None:
            self._publish_violations(depth.instrument, self._integrity.on_depth(depth))
        for client in clients:
            subscription = client.subscriptions.get(instrument_id)
            if subscription is None or subscription.mode != "depth":
                continue
            levels = subscription.levels
            payload = depth_payload(depth, broker_name, levels, source="stream", degraded=False)
            payload["op"] = "depth"
            payload["levels"] = payload["delivered_levels"]
            self._send(client, payload)

    def _send(self, client: _Client, frame: dict[str, Any]) -> None:
        """Enqueue *frame* for *client* with a bounded scheduling backlog (3c).

        Previously every send scheduled its own ``call_soon_threadsafe``
        closure, so a stalled client loop accumulated an UNBOUNDED number
        of pending callbacks ahead of the 4096-frame queue bound (probe
        P5: 10 sends, 10 pending callbacks, 0 drops). Now:

        * quote and depth frames coalesce per (op, instrument): only the
          latest of each is kept pending, and each superseded send counts as
          dropped. Depth frames are whole snapshots, so last-wins loses
          nothing, and without this a stalled loop grew one pending entry per
          depth frame — the unbounded backlog this method exists to prevent;
        * at most ONE drain callback is pending per client at any time -
          all other frames (control lane, depth, bars) ride the same
          scheduled drain in arrival order;
        * the drain applies the pre-existing queue policy unchanged
          (data: evict-oldest with a ``dropped`` report on the replacing
          frame; control: overflow closes the client).
        """
        op = frame.get("op")
        instrument = frame.get("instrument")
        coalescible = (
            op in _COALESCED_OPS
            and isinstance(instrument, str)
            and bool(instrument)
        )
        # Keyed by op as well as instrument: a quote must never overwrite a
        # pending depth snapshot for the same instrument, while repeated frames
        # of one op do replace each other.
        coalesce_key = f"{op}:{instrument}"
        with client.send_lock:
            if coalescible and client.send_scheduled:
                # A drain is already pending on the loop: replace the staged
                # frame for this instrument in place instead of scheduling
                # another callback. The superseded send counts as dropped;
                # the count rides on the next eviction report / frame.
                if coalesce_key in client.pending_quotes:
                    client.dropped += 1
                client.pending_quotes[coalesce_key] = frame
                return
            if coalescible:
                # No drain pending yet: stage under the coalesce key (a
                # following send before the drain runs finds send_scheduled
                # set and coalesces onto this slot).
                client.pending_quotes[coalesce_key] = frame
            else:
                # Non-coalescible frames join the same pending drain queue
                # under a synthetic key so they keep arrival order behind
                # any quotes already staged.
                client.pending_quotes[f"\x00{op}:{id(frame)}"] = frame
            if client.send_scheduled:
                return
            client.send_scheduled = True
        try:
            client.loop.call_soon_threadsafe(self._drain_client, client)
        except RuntimeError:
            # The connection closed between the snapshot and this send.
            with client.send_lock:
                client.send_scheduled = False
                client.pending_quotes.clear()

    def _drain_client(self, client: _Client) -> None:
        """Loop-thread drain: move staged frames into the socket queues."""
        while True:
            with client.send_lock:
                if not client.pending_quotes:
                    client.send_scheduled = False
                    return
                # Drain the whole staged batch in one scheduling slot.
                batch = list(client.pending_quotes.values())
                client.pending_quotes.clear()
            for frame in batch:
                self._put_frame(client, frame)
            # Loop: sends that landed during the drain above have staged
            # new frames; only clear send_scheduled when truly empty.

    @staticmethod
    def _put_frame(client: _Client, frame: dict[str, Any]) -> None:
        peer = client.queue if frame.get("op") not in {"status", "gap"} else client.control
        try:
            peer.put_nowait(frame)
        except asyncio.QueueFull:
            if peer is client.control:
                client.close_requested = True
                return
            try:
                peer.get_nowait()
                with client.send_lock:
                    client.dropped += 1
            except asyncio.QueueEmpty:
                pass
            try:
                # the evicted frame is reported on the frame that replaced it
                with client.send_lock:
                    dropped = client.dropped
                    client.dropped = 0
                peer.put_nowait({**frame, "dropped": dropped})
            except asyncio.QueueFull:
                pass

    def _broadcast(self, frame: dict[str, Any]) -> None:
        with self._lock:
            clients = list(self._clients.values())
        for client in clients:
            self._send(client, frame)

    def latest_depth(self, instrument_id: str) -> CachedDepth | None:
        with self._lock:
            return self._last_depth.get(instrument_id)

    def _note_stale_callback(self, broker: str, kind: str) -> None:
        self._event("live_stale_callback_total")

    def _note_socket_refused(self, broker: str, kind: str) -> None:
        self._event("live_socket_budget_refused_total")

    def status(self) -> dict[str, Any]:
        with self._lock:
            instruments = len(
                {key for client in self._clients.values() for key in client.subscriptions}
            )
            active = self._active
        state = _CLIENT_STATE[self._feed_state]
        if state == "degraded" and instruments == 0:
            state = "halted"
        return {
            "state": state,
            "broker": active,
            "clients": len(self._clients),
            "instruments": instruments,
            "halted_for_s": round(self._clock() - self._halted_since, 3)
            if self._halted_since is not None
            else 0.0,
            "connections": self._connections.snapshot(),
        }

    # -- feed selection ---------------------------------------------------
    def _wanted(self) -> _Wanted:
        wanted = _Wanted()
        with self._lock:
            for client in self._clients.values():
                for key, subscription in client.subscriptions.items():
                    instrument = client.instruments.get(key)
                    if instrument is None:
                        continue
                    if subscription.mode == "depth":
                        wanted.depths[key] = instrument
                        wanted.levels = max(wanted.levels, subscription.levels)
                    elif subscription.mode == "option_greeks":
                        wanted.greeks[key] = instrument
                    else:
                        wanted.quotes[key] = instrument
                        if subscription.mode == "bars":
                            wanted.bars.add((key, subscription.timeframe))
        return wanted

    def _prune_state(self, wanted: _Wanted) -> None:
        keys = set(wanted.quotes) | set(wanted.depths) | set(wanted.greeks)
        with self._lock:
            self._freshness.prune(keys)
            for key in list(self._last_depth):
                if key not in keys:
                    self._last_depth.pop(key, None)
        with self._bar_lock:
            for bar_key in list(self._aggregators):
                if bar_key not in wanted.bars:
                    # Flush before dropping so the open bucket closes out.
                    self._aggregators[bar_key].flush()
                    self._aggregators.pop(bar_key, None)

    def _sync_feed(
        self,
        feed: _BrokerFeed,
        wanted: _Wanted,
        levels: int,
    ) -> None:
        # Quote failures propagate (failover trigger); depth/greeks failures
        # degrade only that stream and never move the quote feed.
        if feed.supports_option_greeks():
            feed.sync_quotes(wanted.quotes)
            self._degradable(feed, "greeks", lambda: feed.sync_option_greeks(wanted.greeks))
        else:
            feed.sync_quotes({**wanted.quotes, **wanted.greeks})
        if wanted.depths:
            self._degradable(feed, "depth", lambda: feed.sync_depth(wanted.depths, levels))
        elif feed.has_depths():
            self._degradable(feed, "depth", lambda: feed.sync_depth({}, 0))

    @staticmethod
    def _degradable(feed: _BrokerFeed, kind: str, fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - this stream only
            log.warning("live %s sync failed on %s: %s", kind, feed.name, type(exc).__name__)

    def _dwell_ok(self, runtime: BrokerRuntime) -> bool:
        if runtime.name == self._active:
            return True
        since = self._healthy_since.get(runtime.name)
        return since is not None and self._clock() - since >= self._config.failback_dwell_seconds

    def _choose_broker(self, depth_levels: int) -> tuple[str, int] | None:
        candidates: list[tuple[BrokerRuntime, int]] = []
        for runtime in self._router.order("live"):
            health = runtime.health
            if not health.available("live"):
                continue
            caps = runtime.capabilities
            declared = int(getattr(caps, "depth_levels", 0) or 0)
            if depth_levels > 5 and declared < min(depth_levels, 6):
                continue
            effective = min(depth_levels, declared) if depth_levels > 5 else 5
            candidates.append((runtime, effective))
        if not candidates:
            return None
        # Dwell first: a cooled-down primary whose health is unproven does
        # not win back the feed on cooldown expiry alone (T37/G12).
        for runtime, effective in candidates:
            if self._dwell_ok(runtime):
                return runtime.name, effective
        # Stick with the live broker while no candidate is dwell-proven.
        for runtime, effective in candidates:
            if runtime.name == self._active:
                return runtime.name, effective
        runtime, effective = candidates[0]
        return runtime.name, effective

    def _probe_broker(self, broker_name: str, instrument: Instrument) -> bool:
        """Half-open probe: one real subscription + first-tick wait on the
        candidate broker's connector worker. Success stamps healthy_since;
        the dwell window in _choose_broker gates actual readmission."""
        runtime = self._runtimes.get(broker_name)
        if runtime is None or runtime.broker is None:
            return False
        self._probe_at[broker_name] = self._clock()

        def _probe() -> bool:
            got = threading.Event()

            def handler(_quote: Quote) -> None:
                got.set()

            sub = runtime.broker.subscribe_quotes([instrument], handler)
            try:
                return got.wait(timeout=3.0)
            finally:
                # unsubscribe(sub) releases the probe's own hold; an
                # instrument-wide drop would release another holder's too.
                try:
                    runtime.broker.unsubscribe(sub)
                except Exception:  # noqa: BLE001
                    pass

        try:
            ok = self._workers.call(broker_name, "quotes", _probe).result(timeout=10)
        except Exception:  # noqa: BLE001 - probe failure is data, not an error path
            ok = False
        if ok:
            runtime.health.record_success("live")
            self._healthy_since[broker_name] = self._clock()
        return ok

    def _maybe_failback(self, wanted: _Wanted) -> None:
        if self._active is None:
            return
        order = self._router.order("live")
        if not order:
            return
        primary = order[0]
        if primary.name == self._active or primary.exclusive:
            return
        if not primary.health.available("live"):
            return
        if self._dwell_ok(primary):
            self._switch_to(primary.name, reason="failback")
            return
        now = self._clock()
        if now - self._probe_at.get(primary.name, 0.0) < max(
            self._config.failback_dwell_seconds, 10.0
        ):
            return
        instruments = {**wanted.quotes, **wanted.depths, **wanted.greeks}
        if instruments:
            self._probe_broker(primary.name, next(iter(instruments.values())))
        # T37 remainder: HALF_OPEN probe every broker, not only the primary,
        # so a cooled-down non-primary is readmission-proven too.
        for runtime in order:
            if (
                runtime.name == self._active
                or runtime.name == primary.name
                or runtime.exclusive
            ):
                continue
            if now - self._probe_at.get(runtime.name, 0.0) < max(
                self._config.failback_dwell_seconds, 10.0
            ):
                continue
            if instruments:
                self._probe_broker(runtime.name, next(iter(instruments.values())))

    # -- anti-thrash / halt-grace helpers -----------------------------------
    # Switch backoff escalates per consecutive switch that produced no fresh
    # ticks; a flat retry cadence turned one dead Dhan socket into a
    # ready→switching→halted flap loop every ~10–25s. Both ladders are C12
    # config rows, reviewed and validated with the stale and halt windows.

    def _switch_delay(self) -> float:
        ladder = self._config.switch_delays_seconds
        delay = ladder[min(self._switch_level, len(ladder) - 1)]
        self._switch_level += 1
        return delay

    def _record_live_failure(self, broker_name: str, message: str) -> None:
        runtime = self._runtimes.get(broker_name)
        if runtime is None:
            return
        failures = runtime.health.state("live").consecutive_failures + 1
        base = self._config.breaker_base_cooldown_seconds
        cap = self._config.breaker_max_cooldown_seconds
        steps = math.ceil(math.log2(cap / base)) if cap > base else 0
        cooldown = min(base * float(2**min(failures - 1, steps)), cap)
        runtime.health.record_failure("live", cooldown, message)
        self._healthy_since.pop(broker_name, None)

    def _log_transition(
        self, state: str, broker: str | None, reason: str, stale_count: int = 0
    ) -> None:
        halted_for = self._clock() - self._halted_since if self._halted_since is not None else 0.0
        log.warning(
            "live_state_change state=%s broker=%s reason=%s stale=%d halted_for_s=%.1f ts=%s",
            state,
            broker,
            reason,
            stale_count,
            halted_for,
            datetime.now(UTC).isoformat(),
        )

    def _set_feed_state(
        self,
        to_state: FeedState,
        broker: str | None,
        reason: str,
        stale_count: int = 0,
        *,
        stale: list[str] | None = None,
        force: bool = False,
        silent: bool = False,
    ) -> None:
        """Single transition authority: log + broadcast exactly once per
        actual transition (or when forced, e.g. a changed stale list).
        ``silent`` records the state without a log/broadcast (idle reset)."""
        changed = (to_state is not self._feed_state or force) and not silent
        self._feed_state = to_state
        if to_state is FeedState.HALTED:
            self._halt_broadcast = True
        elif to_state is FeedState.READY:
            self._halted_since = None
            self._halt_broadcast = False
        if not changed:
            return
        client_state = _CLIENT_STATE[to_state]
        self._log_transition(client_state, broker, reason, stale_count)
        frame: dict[str, Any] = {"op": "status", "state": client_state, "broker": broker}
        if stale is not None:
            frame["stale"] = stale
        self._broadcast(frame)

    def _wanted_keys(self) -> set[str]:
        wanted = self._wanted()
        return set(wanted.quotes) | set(wanted.depths) | set(wanted.greeks)

    def _enter_no_feed(self, reason: str) -> None:
        """No broker is serving right now. Broadcast degraded during the
        halt grace window; only a sustained outage becomes halted."""
        now = self._clock()
        if self._halted_since is None:
            self._halted_since = now
            self._halt_broadcast = False
        stale_keys = sorted(self._wanted_keys())
        if now - self._halted_since >= self._config.halt_after_seconds:
            self._set_feed_state(FeedState.HALTED, None, reason, len(stale_keys))
        else:
            self._set_feed_state(
                FeedState.NO_FEED, self._last_active, reason, len(stale_keys), stale=stale_keys
            )

    def _leave_no_feed(self) -> None:
        if self._feed_state is FeedState.HALTED:
            self._event("live_halted_total")
        self._halted_since = None
        self._halt_broadcast = False
        self._switch_level = 0

    def _rebalance(self) -> str | None:
        wanted = self._wanted()
        keys = set(wanted.quotes) | set(wanted.depths) | set(wanted.greeks)
        self._prune_state(wanted)
        if not keys:
            self._stop_feed()
            return None
        choice = self._choose_broker(wanted.levels if wanted.depths else 5)
        if choice is None and self._feed is not None and self._active is not None:
            # Nobody choosable (active broker cooling down) but a feed is live:
            # keep it and bind the new subscriptions on it rather than acking
            # a subscribe that never reaches the wire.
            choice = (self._active, 5)
        if choice is None:
            self._enter_no_feed("no_healthy_broker")
            return None
        broker_name, effective_levels = choice
        if self._active != broker_name or self._feed is None:
            self._switch_to(broker_name, reason="failover" if self._active else "initial")
            return self._active
        feed = self._feed
        if feed is None:
            return None
        try:
            self._sync_feed(feed, wanted, effective_levels)
        except Exception as exc:  # noqa: BLE001 - a subscribe failure is a failover trigger
            # Class name, agreeing with the health record on the next line: the
            # adapter's own text names its endpoint and its session token.
            log.warning("live subscribe failed on %s: %s", broker_name, type(exc).__name__)
            self._record_live_failure(broker_name, type(exc).__name__)
            if self._clock() < self._next_switch_at:
                return self._active
            self._next_switch_at = self._clock() + self._switch_delay()
            self._switch_to(self._other_broker(broker_name), reason="failover")
            return self._active
        self._ensure_monitor()
        return self._active

    def _other_broker(
        self, current: str | None, exclude: frozenset[str] = frozenset()
    ) -> str | None:
        for runtime in self._router.order("live"):
            if runtime.name == current or runtime.name in exclude:
                continue
            if not runtime.health.available("live"):
                continue
            return runtime.name
        return None

    def _switch_to(
        self,
        broker_name: str | None,
        *,
        reason: str,
        attempted: frozenset[str] = frozenset(),
    ) -> None:
        # T7/G1: the supervisor actor is ensured before the first switch,
        # so switch serialization never depends on a prior rebalance.
        if not self._stop.is_set():
            self._ensure_supervisor()
        if broker_name is None or broker_name in attempted:
            self._active = None
            self._enter_no_feed(reason)
            return
        attempted = attempted | {broker_name}
        self._event("live_switches_total")
        if self._feed_state in (FeedState.NO_FEED, FeedState.HALTED):
            # Retry from no-feed: the attempt is logged, but clients already
            # hold the degraded/halted status — re-broadcasting
            # switching→degraded on every retry is flap spam (the incident).
            self._log_transition("switching", broker_name, reason)
        else:
            self._set_feed_state(FeedState.SWITCHING, broker_name, reason)
        with self._switch_lock:
            with self._lock:
                previous = self._active
                old_feed = self._feed
                wanted = self._wanted()
                self._feed = None
                self._active = None
        # Broker I/O (stop + sync) runs outside _switch_lock on connector
        # workers (T36/G2): the lock guards pointer swaps only. Switch
        # serialization in production comes from the supervisor actor.

        if old_feed is not None:
            old_feed.stop()

        runtime = self._runtimes.get(broker_name)
        if runtime is None or runtime.broker is None:
            self._enter_no_feed(reason)
            return

        feed = _BrokerFeed(runtime, self)
        effective = min(
            wanted.levels, int(getattr(runtime.capabilities, "depth_levels", 0) or 5)
        )
        try:
            self._sync_feed(feed, wanted, effective)
        except Exception as exc:  # noqa: BLE001 - try the other broker
            self._record_live_failure(broker_name, type(exc).__name__)
            feed.stop()
            target = self._other_broker(broker_name, exclude=attempted)
            if target is not None:
                self._switch_to(target, reason=reason, attempted=attempted)
            else:
                self._enter_no_feed(reason)
            return

        with self._lock:
            self._feed = feed
            self._active = broker_name
            self._last_active = broker_name
            # Freshness baseline resets at switch: instruments are judged
            # stale from the switch moment, not from the previous
            # broker's last tick — otherwise the new feed is instantly
            # "all stale" and the supervisor rotates straight back.
            self._freshness.reset_baseline(
                {*wanted.quotes, *wanted.depths, *wanted.greeks}, self._clock()
            )
        runtime.health.record_success("live")
        self._healthy_since[broker_name] = self._clock()
        self._leave_no_feed()
        self._set_feed_state(FeedState.READY, broker_name, reason)
        if previous is not None and previous != broker_name:
            for key in {*wanted.quotes, *wanted.depths, *wanted.greeks}:
                self._broadcast(
                    {
                        "op": "gap",
                        "instrument": key,
                        "from_ms": None,
                        "to_ms": int(time.time() * 1000),
                        "reason": reason,
                        "broker": broker_name,
                    }
                )
        self._ensure_monitor()

    def _stop_feed(self) -> None:
        with self._switch_lock:
            with self._lock:
                feed = self._feed
                self._feed = None
                self._active = None
                # No subscriptions remain: back to INIT (status reports
                # halted while idle, as before) without a broadcast.
                if self._feed_state is not FeedState.NEW:
                    self._set_feed_state(FeedState.NEW, None, "idle", silent=True)
                    self._halted_since = None
                    self._halt_broadcast = False
        if feed is not None:
            feed.stop()  # outside the switch lock, on connector workers

    # -- staleness monitor ------------------------------------------------
    @property
    def _last_tick(self) -> dict[str, float]:
        return self._freshness.last_tick

    @property
    def _supervisor_thread(self) -> threading.Thread | None:
        return self._supervisor.thread if self._supervisor is not None else None

    def _ensure_supervisor(self) -> RebalanceActor:
        if self._supervisor is None:
            interval = max(1.0, min(2.0, self._config.stale_after_seconds / 3))
            self._supervisor = RebalanceActor(
                self, interval, timeout=2 * self._config.request_timeout
            )
        self._supervisor.start()
        return self._supervisor

    def _supervisor_rebalance(self, *, strict: bool = False) -> str | None:
        """Route a rebalance through the supervisor actor (T34).

        Callers on the actor thread itself (monitor cycles) run inline;
        everyone else waits for the actor to process the request, which
        preserves synchronous ack semantics while serializing all
        feed-state transitions onto one thread.
        """
        try:
            if self._stop.is_set():
                return self._rebalance()
            supervisor = self._ensure_supervisor()
            if threading.current_thread() is supervisor.thread:
                return self._rebalance()
            return supervisor.request_rebalance()
        except Exception:  # noqa: BLE001 - actor failure must not break clients
            log.exception("feed supervisor rebalance failed")
            if strict:
                raise
            return self._active

    def _ensure_monitor(self) -> None:
        # The supervisor actor's timer drives monitor cycles (T34);
        # ensuring the monitor now means ensuring the supervisor runs.
        self._ensure_supervisor()

    def _stale_instruments(self, now: float, wanted: set[str]) -> list[str]:
        return self._freshness.stale_instruments(now, wanted)

    def _instrument_market_open(self, instrument: Instrument) -> bool:
        return self._freshness.instrument_market_open(instrument)

    def _any_wanted_market_open(self, wanted: _Wanted) -> bool:
        instruments = {**wanted.quotes, **wanted.depths, **wanted.greeks}
        return self._freshness.any_market_open(instruments.values())

    def _switch_eligible(self, keys: set[str]) -> bool:
        return self._freshness.switch_eligible(keys)

    def _emit_gauges(self) -> None:
        if self._on_gauge is None:
            return
        now = self._clock()
        freshest = self._freshness.freshest_tick()
        self._on_gauge(
            "live_tick_age_seconds",
            float(now - freshest)
            if freshest is not None
            else float(self._config.stale_after_seconds),
        )
        self._on_gauge(
            "live_halted_seconds",
            float(now - self._halted_since) if self._halted_since is not None else 0.0,
        )
        for name, runtime in self._runtimes.items():
            self._on_gauge(
                f"live_consecutive_failures_{name}",
                float(runtime.health.state("live").consecutive_failures),
            )

    def _monitor_cycle(self) -> None:
        self._emit_gauges()
        wanted = self._wanted()
        keys = set(wanted.quotes) | set(wanted.depths) | set(wanted.greeks)
        if not keys:
            return
        now = self._clock()
        stale = self._stale_instruments(now, keys)
        if set(stale) != self._stale_snapshot:
            self._stale_snapshot = set(stale)
            if stale:
                if self._active is not None:
                    self._set_feed_state(
                        FeedState.DEGRADED, self._active, "stale_instruments", len(stale),
                        stale=stale, force=True,
                    )
                # No active feed: NO_FEED already communicated degradation;
                # a stale-list broadcast here would only add flap spam.
            else:
                # Fresh ticks observed: the switch backoff ladder resets and
                # the active broker's live health clears (record_success was
                # never called in the live path, so failure counters climbed
                # forever and cooldowns pinned at max).
                self._switch_level = 0
                self._stale_episode_recorded = False
                self._stale_suppressed_logged = False
                if self._active is not None:
                    self._runtimes[self._active].health.record_success("live")
                    self._healthy_since[self._active] = self._clock()
                    self._set_feed_state(FeedState.READY, self._active, "ticks_resumed")
        if len(stale) != len(keys) or now < self._next_switch_at:
            self._maybe_failback(wanted)
            return
        stale_broker = self._active
        if stale_broker is None:
            self._next_switch_at = now + self._switch_delay()
            self._supervisor_rebalance()
            return
        if not self._any_wanted_market_open(wanted) or not self._switch_eligible(keys):
            # Silence is expected (market closed) or uninformative (nothing
            # ever ticked): stay on the current broker, record nothing.
            if not self._stale_suppressed_logged:
                self._stale_suppressed_logged = True
                self._log_transition(
                    "degraded", stale_broker, "stale_suppressed_not_eligible", len(stale)
                )
            return
        if not self._stale_episode_recorded:
            # Once per all-stale episode: re-recording every backoff cycle
            # inflated consecutive_failures into the hundreds overnight.
            self._record_live_failure(stale_broker, "StaleFeed")
            self._stale_episode_recorded = True
        self._next_switch_at = now + self._switch_delay()
        target = self._other_broker(stale_broker)
        if target is not None:
            self._switch_to(target, reason="stale_feed")
        else:
            # No healthy alternative: keep serving the stale feed (clients
            # fail-safe on stale data) instead of flapping to halted.
            self._log_transition(
                "degraded", stale_broker, "stale_feed_no_healthy_broker", len(stale)
            )

    def stop(self) -> None:
        self._stop.set()
        if self._supervisor is not None:
            self._supervisor.stop()
            self._supervisor = None
        self._stop_feed()
        with self._bar_lock:
            for aggregator in self._aggregators.values():
                aggregator.flush()
            self._aggregators.clear()
        with self._lock:
            for client in self._clients.values():
                client.close_requested = True
            self._clients.clear()
        self._workers.stop_all()


def _bar_payload(frame: BarFrame) -> dict[str, Any]:
    return {
        "op": "bar",
        "instrument": frame.instrument,
        "timeframe": frame.timeframe,
        "t": frame.time,
        "o": frame.open,
        "h": frame.high,
        "l": frame.low,
        "c": frame.close,
        "v": frame.volume,
        "closed": frame.closed,
    }


def _error(code: str, message: str) -> dict[str, Any]:
    return {"op": "error", "code": code, "message": message}
