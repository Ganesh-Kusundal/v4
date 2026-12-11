"""Supervised live-feed smoke test against a real broker websocket.

Exercises the production subscription path end to end — no fake backends, no
stubbed sockets — and asserts the two things a unit test cannot:

1. a fresh subscribe puts the resolved security id on the wire **once**;
2. after the socket dies, the reopened socket replays the live wire set, so a
   dropped connection does not silently unsubscribe the trader.

The only fake is a recording proxy wrapped around the real socket: every frame
it logs was actually sent to the venue, and every byte read came from the
venue. No token or credential is printed.

    python trading/scripts/live_feed_smoke.py                  # market feed
    python trading/scripts/live_feed_smoke.py --depth          # + depth socket
    python trading/scripts/live_feed_smoke.py --second NSE:TCS # partial unsub
    python trading/scripts/live_feed_smoke.py --broker upstox  # other adapter
    python trading/scripts/live_feed_smoke.py --no-drop        # subscribe only

Exits non-zero if any check fails; prints one PASS/FAIL line per check. Run it
during NSE hours (09:15-15:30 IST, weekday) to also verify that ticks resume
after the reconnect — outside the session the venue sends at most a snapshot,
so tick flow is reported as unobservable rather than passed or failed.

Requires ``.env.local`` with the broker's credentials (the standard
``build_broker_from_env`` path; no credential handling happens here).
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

RELIANCE = "NSE:RELIANCE"
IST = timezone(timedelta(hours=5, minutes=30))

#: Dhan's default 1-minute-equity market feed mode; the depth socket's own.
_SESSION_OPEN = (9, 15)
_SESSION_CLOSE = (15, 30)


# ---------------------------------------------------------------------------
# recording socket
# ---------------------------------------------------------------------------


class RecordingSocket:
    """Transparent proxy over a real socket that records outbound frames."""

    def __init__(self, sock: Any, url: str) -> None:
        self.sock = sock
        self.url = url
        self.sent: list[bytes] = []
        self._lock = threading.Lock()

    @property
    def kind(self) -> str:
        return "depth" if _is_depth_url(self.url) else "market"

    def send(self, data: Any) -> Any:
        with self._lock:
            self.sent.append(data.encode() if isinstance(data, str) else data)
        return self.sock.send(data)

    def recv(self) -> Any:
        return self.sock.recv()

    def close(self) -> Any:
        return self.sock.close()

    def frames(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for raw in list(self.sent):
            try:
                out.append(json.loads(raw))
            except Exception:  # noqa: BLE001 - binary frames are not replayable
                out.append({"_unparsed": repr(raw[:24])})
        return out

    def ids(self) -> set[str]:
        """Security ids the socket was asked to stream, from any frame shape."""
        found: set[str] = set()
        for frame in self.frames():
            for item in frame.get("InstrumentList", []):
                found.add(str(item.get("SecurityId")))
            for key in frame.get("data", {}).get("instrumentKeys", []) or []:
                found.add(str(key))
        return found

    def request_codes(self) -> list[Any]:
        return [frame.get("RequestCode") for frame in self.frames()]


def _is_depth_url(url: str) -> bool:
    return "depth" in url.lower()


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


@dataclass
class Checks:
    lines: list[tuple[str, bool, str]] = field(default_factory=list)

    def add(self, name: str, ok: bool, detail: str = "") -> None:
        self.lines.append((name, ok, detail))
        suffix = f" — {detail}" if detail else ""
        print(f"[{'PASS' if ok else 'FAIL'}] {name}{suffix}", flush=True)

    def note(self, name: str, detail: str) -> None:
        self.lines.append((name, True, detail))
        print(f"[note] {name} — {detail}", flush=True)

    @property
    def failures(self) -> list[tuple[str, bool, str]]:
        return [line for line in self.lines if not line[1]]


def _instrument(spec: str) -> Any:
    from tradex_domain import Equity

    exchange, _, symbol = spec.partition(":")
    if not symbol:
        raise SystemExit(f"instrument must look like NSE:RELIANCE, got {spec!r}")
    return Equity.of(exchange, symbol)


def _session_open(now: datetime | None = None) -> bool:
    """NSE weekday session window. Exchange holidays are not modelled."""
    current = (now or datetime.now(IST)).astimezone(IST)
    if current.weekday() >= 5:
        return False
    start = current.replace(hour=_SESSION_OPEN[0], minute=_SESSION_OPEN[1], second=0)
    end = current.replace(hour=_SESSION_CLOSE[0], minute=_SESSION_CLOSE[1], second=0)
    return start <= current <= end


def _wait_for(predicate: Any, timeout: float, step: float = 0.2) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


@dataclass
class _Capture:
    quotes: list[Any] = field(default_factory=list)
    depths: list[Any] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def on_quote(self, quote: Any) -> None:
        with self.lock:
            self.quotes.append(quote)

    def on_depth(self, depth: Any) -> None:
        with self.lock:
            self.depths.append(depth)

    def count(self, kind: str) -> int:
        with self.lock:
            return len(self.quotes if kind == "quote" else self.depths)


# ---------------------------------------------------------------------------
# the smoke
# ---------------------------------------------------------------------------


def run_smoke(
    *,
    broker_name: str = "dhan",
    symbol: str = RELIANCE,
    second_symbol: str | None = None,
    depth: bool = False,
    drop: bool = True,
    drop_timeout: float = 60.0,
    tick_window: float = 5.0,
) -> Checks:
    """Run the smoke; returns the collected checks (exit code derives from it)."""
    from tradex_config.env import load_env_file

    load_env_file(".env.local")

    checks = Checks()
    primary = _instrument(symbol)
    second = _instrument(second_symbol) if second_symbol else None

    sockets: list[RecordingSocket] = []
    factory = _recording_factory(sockets, broker_name)
    _patch_factory(broker_name, factory)

    from tradex_runtime.live import build_broker_from_env

    broker = build_broker_from_env(broker_name)
    broker.connect()
    print(f"== {broker_name} connected ==", flush=True)

    capture = _Capture()
    subscriptions: list[str] = []
    try:
        instruments = [primary] + ([second] if second else [])
        subscriptions.append(broker.subscribe_quotes(instruments, capture.on_quote))
        market = broker._ws_backend  # noqa: SLF001 - assertion handle only
        market_hook = threading.Event()
        market.set_reconnect_hook(market_hook.set)

        opened = _wait_for(lambda: bool(_of_kind(sockets, "market")), 20.0)
        market_socks = _of_kind(sockets, "market")
        first = market_socks[0] if market_socks else None
        checks.add("market socket opened", opened and first is not None)
        expected = _expected_ids(broker, instruments)
        checks.add(
            "subscribe frame carries the requested securities",
            bool(first) and expected <= first.ids(),
            f"ids={sorted(first.ids()) if first else []} want={sorted(expected)}",
        )
        checks.add(
            "one frame on first open (no double subscribe)",
            bool(first) and len(first.sent) == 1,
            f"frames={len(first.sent) if first else 0} "
            f"codes={first.request_codes() if first else []}",
        )
        checks.add(
            "wire set holds every requested instrument",
            set(market._subscribed_instruments) == set(instruments),  # noqa: SLF001
            f"wire={[str(i.instrument_id) for i in market._subscribed_instruments]}",  # noqa: SLF001
        )

        if second is not None:
            broker.unsubscribe_instruments([second])
            checks.add(
                "partial unsubscribe prunes the wire set",
                market._subscribed_instruments == [primary],  # noqa: SLF001
                f"wire={[str(i.instrument_id) for i in market._subscribed_instruments]}",  # noqa: SLF001
            )

        depth_backend = None
        if depth:
            subscriptions.append(broker.subscribe_depth([primary], capture.on_depth))
            depth_backend = broker._depth_backend  # noqa: SLF001
            depth_hook = threading.Event()
            depth_backend.set_reconnect_hook(depth_hook.set)
            depth_ready = _wait_for(lambda: bool(_of_kind(sockets, "depth")), 20.0)
            depth_sock = (_of_kind(sockets, "depth") or [None])[0]
            checks.add("depth socket opened", depth_ready and depth_sock is not None)
            checks.add(
                "depth frame carries the security",
                bool(depth_sock) and _security_id(broker, primary) in depth_sock.ids(),
                f"codes={depth_sock.request_codes() if depth_sock else []}",
            )
            checks.add(
                "one frame on first depth open",
                bool(depth_sock) and len(depth_sock.sent) == 1,
                f"frames={len(depth_sock.sent) if depth_sock else 0}",
            )

        if not drop:
            checks.note("drop skipped", "--no-drop")
            return checks
        if first is None:
            checks.add("forced drop", False, "no market socket to drop")
            return checks

        # --- the supervised drop -----------------------------------------
        before = capture.count("quote")
        sockets_before = len(sockets)
        first.sock.close()
        print("== forced a drop on the market socket ==", flush=True)
        reconnected = market_hook.wait(timeout=drop_timeout)
        checks.add("market reconnect completed (reopen + replay)", reconnected)
        market_socks = _of_kind(sockets, "market")
        checks.add(
            "a new market socket was opened",
            len(market_socks) >= 2,
            f"{len(market_socks)} market socket(s), {len(sockets) - sockets_before} new overall",
        )
        if len(market_socks) >= 2:
            replay = market_socks[1]
            want = {_security_id(broker, primary)}
            checks.add(
                "wire set replayed on the new socket",
                want <= replay.ids(),
                f"ids={sorted(replay.ids())} want={sorted(want)}",
            )
            checks.add(
                "replay is one frame, not a duplicate",
                len(replay.sent) == 1,
                f"frames={len(replay.sent)} codes={replay.request_codes()}",
            )
            if second is not None:
                checks.add(
                    "replay excludes the partially unsubscribed instrument",
                    _security_id(broker, second) not in replay.ids(),
                    f"ids={sorted(replay.ids())}",
                )
        checks.add(
            "wire set survived the drop",
            market._subscribed_instruments == [primary],  # noqa: SLF001
            f"wire={[str(i.instrument_id) for i in market._subscribed_instruments]}",  # noqa: SLF001
        )
        checks.add(
            "no refcount leak across reconnect",
            market._instrument_refs.get(primary.instrument_id) == 1,  # noqa: SLF001
            f"refs={market._instrument_refs}",  # noqa: SLF001
        )

        if depth_backend is not None:
            depth_sock = (_of_kind(sockets, "depth") or [None])[0]
            if depth_sock is not None:
                depth_sock.sock.close()
                print("== forced a drop on the depth socket ==", flush=True)
                depth_hook.wait(timeout=drop_timeout)
                depth_socks = _of_kind(sockets, "depth")
                checks.add(
                    "depth reconnect replayed the wire set",
                    len(depth_socks) >= 2
                    and _security_id(broker, primary) in depth_socks[1].ids(),
                    f"{len(depth_socks)} depth socket(s)"
                    + (f" ids={sorted(depth_socks[1].ids())}" if len(depth_socks) >= 2 else ""),
                )

        # --- tick flow ----------------------------------------------------
        waited = _wait_for(lambda: capture.count("quote") > before, tick_window)
        if waited:
            checks.add(
                "ticks resumed after reconnect",
                True,
                f"{capture.count('quote') - before} tick(s) on the replayed subscription",
            )
        elif _session_open():
            checks.add(
                "ticks resumed after reconnect",
                False,
                f"no tick within {tick_window:.0f}s inside the session — the venue "
                "should be streaming; treat as a real failure",
            )
        else:
            checks.note(
                "ticks resumed after reconnect",
                f"unobservable: venue session is closed ({datetime.now(IST):%H:%M} IST); "
                "rerun inside 09:15-15:30 IST to verify tick flow",
            )
        return checks
    finally:
        for subscription in subscriptions:
            try:
                broker.unsubscribe(subscription)
            except Exception:  # noqa: BLE001 - teardown
                pass
        broker.close()
        print("== closed ==", flush=True)


def _security_id(broker: Any, instrument: Any) -> str:
    key = broker.registry.provider_key(instrument.instrument_id)
    return str(key).rsplit(":", 1)[-1]


def _expected_ids(broker: Any, instruments: list[Any]) -> set[str]:
    """Security ids as the venue labels them (bare Dhan ids or Upstox keys)."""
    keys = {broker.registry.provider_key(i.instrument_id) for i in instruments}
    if all(k and k.startswith("NSE:") for k in keys):
        return {str(k).rsplit(":", 1)[-1] for k in keys}
    return {str(k) for k in keys}


def _of_kind(sockets: list[RecordingSocket], kind: str) -> list[RecordingSocket]:
    return [sock for sock in sockets if sock.kind == kind]


def _recording_factory(sockets: list[RecordingSocket], broker_name: str) -> Any:
    """Wrap the adapter's real socket factory, recording every socket."""
    module = _ws_module(broker_name)
    real = module.default_ws_factory

    def factory(url: str) -> RecordingSocket:
        sock = RecordingSocket(real(url), url)
        sockets.append(sock)
        print(f"[socket] opened {sock.kind} #{len(sockets)}", flush=True)
        return sock

    return factory


def _ws_module(broker_name: str) -> Any:
    import importlib

    return importlib.import_module(f"tradex_brokers.{broker_name}.ws_streams")


def _patch_factory(broker_name: str, factory: Any) -> None:
    _ws_module(broker_name).default_ws_factory = factory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--broker", default="dhan", help="dhan (default) or upstox")
    parser.add_argument("--symbol", default=RELIANCE, help="primary instrument, NSE:RELIANCE")
    parser.add_argument(
        "--second",
        default=None,
        help="second instrument for the partial-unsubscribe check, e.g. NSE:TCS",
    )
    parser.add_argument("--depth", action="store_true", help="also smoke the depth socket")
    parser.add_argument("--no-drop", action="store_true", help="subscribe only, no forced drop")
    parser.add_argument("--drop-timeout", type=float, default=60.0)
    parser.add_argument("--tick-window", type=float, default=5.0)
    args = parser.parse_args(argv)

    checks = run_smoke(
        broker_name=args.broker,
        symbol=args.symbol,
        second_symbol=args.second,
        depth=args.depth,
        drop=not args.no_drop,
        drop_timeout=args.drop_timeout,
        tick_window=args.tick_window,
    )
    passed = len(checks.lines) - len(checks.failures)
    print(f"\n{passed}/{len(checks.lines)} checks passed", flush=True)
    return 1 if checks.failures else 0


if __name__ == "__main__":
    sys.exit(main())
