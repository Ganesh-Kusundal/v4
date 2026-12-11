"""W0 golden-day harness (master §5 W0 T2; corrections R11).

``run_golden_day(day, driver="backtest")`` replays one candle file from
``tests/golden/days/`` through today's backtest path and returns a
``JournalDigest``: sha256 over the ordered, canonically serialized journal
of a run-scoped (in-memory) SQLite event store, plus the event count.

How the journal is produced, and its known limits on today's code:

* The execution engine is supplied to ``BacktestEngine(engine=...)`` with a
  fresh ``SQLiteEventStore(":memory:")`` per run — that is the run-scoped
  event store. ``BacktestEngine`` only builds its own (storeless) engine
  when none is supplied (``replay/src/tradex_replay/backtest.py`` ``run()``).
* R11 discipline: domain events default their timestamp to wall clock
  (``domain/events.py:42``) and ``ExecutionEngine`` takes no clock, so the
  harness wraps the store in ``_ClockStampingStore``, which re-stamps every
  appended event with the harness ``SimClock`` — the same clock handed to
  ``BacktestEngine``, which advances it per candle. The digest then fails
  loudly (``AssertionError``) if any replayed event carries a timestamp
  later than the simulated day's last candle. Until W2A T12 removes the
  wall-clock defaults, this wrapper is what makes the journal hashable.
* Canonical serialization replaces generated identity values (``OrderId``,
  ``CorrelationId``, … — uuid4-minted per run) with sequential tokens by
  first appearance, so structurally identical runs hash identically while
  any change to event types, order, prices, quantities or relationships
  still changes the hash. Identity *relationships* are preserved.
* Known limit (today's wiring, not hidden): a supplied engine publishes on
  its own bus/cache, while ``BacktestEngine.run`` drives its own bus/cache,
  so the run's ``BacktestResult`` under-reports fills and its protective-exit
  simulation (which reads the run bus) does not fire for supplied-engine
  runs. The journal here is therefore the execution engine's durable
  journal (requests, placements, acknowledgements, fills it applied), and
  the bracket levels declared by a day still ride the journalled requests.
  W3A's pipeline rewire is expected to change these hashes once, with that
  reason recorded.
* ``restart-mid-day``: the harness runs two segments with a fresh engine
  and store for the second (a process restart). The open position is not
  carried across — documented, deterministic, and visible in the journal
  as a second ``CashAccountInitialized``.

Only ``driver="backtest"`` is implemented on today's path; ``"replay"`` and
``"paper"`` raise ``NotImplementedError`` rather than inventing a journal.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from tradex_domain.clocks import SimClock
from tradex_domain.enums import OrderSide, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.strategy import Signal
from tradex_domain.value_objects import Price, Quantity
from tradex_execution import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.sqlite_event_store import SQLiteEventStore
from tradex_reactive.bus import ReactiveBus
from tradex_replay.backtest import BacktestEngine

__all__ = ["JournalDigest", "run_golden_day"]

DAYS_DIR = Path(__file__).resolve().parent / "days"
_ID_TYPES = frozenset({"OrderId", "CorrelationId", "FillId", "EventId"})
_OPENING_CASH = Decimal("1000000")


@dataclasses.dataclass(frozen=True, slots=True)
class JournalDigest:
    """Hash over the ordered journal, serialized canonically."""

    sha256: str
    events: int


class _ClockStampingStore:
    """Run-scoped store facade: stamps every event from the harness clock.

    Delegates everything else (replay, counts, fill dedup) to the inner
    ``SQLiteEventStore``. This is the R11 seam: no wall-clock timestamp
    reaches the journal.
    """

    def __init__(self, inner: SQLiteEventStore, clock: SimClock) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_clock", clock)

    def append(self, event: Any, *, stream_id: str | None = None) -> int:
        stamped = dataclasses.replace(event, timestamp=self._clock.now())
        if stream_id is not None:
            return self._inner.append(stamped, stream_id=stream_id)
        return self._inner.append(stamped)

    def replay(self, stream: str = "orders", after_sequence: int | None = None) -> Any:
        return self._inner.replay(stream, after_sequence=after_sequence)

    def count(self, stream: str = "orders") -> int:
        return self._inner.count(stream)

    def fill_seen(self, fill: object, *, account_id: str | None = None) -> bool:
        return self._inner.fill_seen(fill, account_id=account_id)

    def record_fill(self, fill: object, *, account_id: str | None = None) -> bool:
        return self._inner.record_fill(fill, account_id=account_id)

    def fill_dedup_count(self, account_id: str | None = None) -> int:
        return self._inner.fill_dedup_count(account_id)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_inner"), name)


class _ScriptedStrategy:
    """Deterministic driver strategy: emits the day's scripted orders.

    Orders are addressed by bar index (local to the segment being run).
    Signals are *recorded* (appended to ``signals``), so they fill through
    the backtest bridge at the next bar's open — the same path the probe
    runs in ``replay/tests`` exercise.
    """

    strategy_id = "w0-golden-scripted"
    version = "1.0.0"

    def __init__(self, instrument: Equity, orders: list[dict[str, Any]]) -> None:
        self._instrument = instrument
        self._orders = {int(o["bar_index"]): o for o in orders}
        self.signals: list[Signal] = []
        self._bars = 0

    def on_start(self, context: object) -> None:
        return None

    def on_stop(self) -> None:
        return None

    def on_quote(self, context: object, quote: object) -> None:
        return None

    def on_depth(self, context: object, depth: object) -> None:
        return None

    def on_fill(self, context: object, fill: object) -> None:
        return None

    def on_event(self, event: object) -> None:
        return None

    def on_bar(self, context: object, bar: Candle) -> None:
        index = self._bars
        self._bars += 1
        order = self._orders.get(index)
        if order is None:
            return None
        metadata: dict[str, Any] = {}
        for key in ("stop_loss_price", "target_price"):
            if order.get(key) is not None:
                metadata[key] = float(order[key])
        self.signals.append(
            Signal(
                instrument=self._instrument,
                direction=OrderSide.BUY if order["side"] == "BUY" else OrderSide.SELL,
                strength=1.0,
                reason=str(order.get("reason", "golden")),
                quantity=Quantity(Decimal(str(order["quantity"]))),
                metadata=metadata,
                timestamp=bar.timestamp,
            )
        )
        return None


def _load_day(day: str) -> dict[str, Any]:
    name = day[:-5] if day.endswith(".json") else day
    path = DAYS_DIR / f"{name}.json"
    if not path.is_file():
        available = ", ".join(sorted(p.stem for p in DAYS_DIR.glob("*.json")))
        raise FileNotFoundError(f"golden day {day!r} not found; available: {available}")
    return json.loads(path.read_text(encoding="utf-8"))


def _candles(doc: dict[str, Any]) -> list[Candle]:
    instrument = Equity.of(doc["exchange"], doc["symbol"])
    candles: list[Candle] = []
    for raw in doc["candles"]:
        candles.append(
            Candle(
                instrument=instrument,
                timeframe=Timeframe.M1,
                ohlc=OHLC(
                    open=Price(Decimal(str(raw["open"]))),
                    high=Price(Decimal(str(raw["high"]))),
                    low=Price(Decimal(str(raw["low"]))),
                    close=Price(Decimal(str(raw["close"]))),
                ),
                volume=Quantity(Decimal(str(raw["volume"]))),
                timestamp=datetime.fromisoformat(raw["timestamp"]),
            )
        )
    return candles


def _run_segment(
    candles: list[Candle], orders: list[dict[str, Any]], instrument: Equity
) -> list[Any]:
    clock = SimClock(start=candles[0].timestamp)
    inner = SQLiteEventStore(":memory:")
    store = _ClockStampingStore(inner, clock)
    engine = ExecutionEngine(
        ReactiveBus(),
        SimulatedFillSource(),
        event_store=store,
        cash=_OPENING_CASH,
        allow_negative_cash=True,
    )
    strategy = _ScriptedStrategy(instrument, orders)
    BacktestEngine(engine=engine, clock=clock).run(strategy, list(candles))
    return list(inner.replay("*"))


_ADDED_NULLABLE = frozenset({("Fill", "fees"), ("Fill", "fill_model")})


def _canonical(value: Any, id_tokens: dict[tuple[str, str], str]) -> Any:
    # Generated identity wrappers (OrderId('uuid4'), CorrelationId, ...) are
    # either str subclasses or single-field dataclasses; both normalize to a
    # sequential token so identical structure hashes identically.
    if type(value).__name__ in _ID_TYPES and (
        isinstance(value, str)
        or (dataclasses.is_dataclass(value) and not isinstance(value, type))
    ):
        raw = value if isinstance(value, str) else getattr(value, "value", str(value))
        key = (type(value).__name__, str(raw))
        token = id_tokens.get(key)
        if token is None:
            token = f"{key[0]}#{len(id_tokens)}"
            id_tokens[key] = token
        return {"$id": token}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            "$type": type(value).__name__,
            "fields": {
                field.name: _canonical(getattr(value, field.name), id_tokens)
                for field in dataclasses.fields(value)
                # Fields added after the digests were pinned (W2A) hash only
                # when set, so a day that never sets them keeps its pin.
                if not (
                    (type(value).__name__, field.name) in _ADDED_NULLABLE
                    and getattr(value, field.name) is None
                )
            },
        }
    if isinstance(value, Enum):
        return {"$enum": _canonical(value.value, id_tokens)}
    if isinstance(value, Decimal):
        return {"$decimal": str(value)}
    if isinstance(value, datetime):
        return {"$datetime": value.isoformat()}
    if isinstance(value, dict):
        return {
            str(k): _canonical(value[k], id_tokens)
            for k in sorted(value, key=lambda k: str(k))
        }
    if isinstance(value, (list, tuple)):
        return [_canonical(v, id_tokens) for v in value]
    if isinstance(value, (set, frozenset)):
        items = [_canonical(v, id_tokens) for v in value]
        return sorted(items, key=lambda v: json.dumps(v, sort_keys=True))
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return {"$repr": repr(value)}


def _naive(ts: datetime) -> datetime:
    if ts.tzinfo is not None:
        return ts.astimezone(UTC).replace(tzinfo=None)
    return ts


def _check_r11(events: list[Any], day_end: datetime, day: str) -> None:
    """Fail loudly if any event carries a time later than the simulated day."""
    bound = _naive(day_end)
    for position, event in enumerate(events):
        stamps = [getattr(event, "timestamp", None)]
        fill = getattr(event, "fill", None)
        if fill is not None:
            stamps.append(getattr(fill, "timestamp", None))
        for ts in stamps:
            if ts is not None and _naive(ts) > bound:
                raise AssertionError(
                    f"R11: event {position} ({type(event).__name__}) of golden day "
                    f"{day!r} carries timestamp {ts.isoformat()}, later than the "
                    f"simulated day end {bound.isoformat()} — the harness clock "
                    "must stamp every journal event (see _ClockStampingStore)"
                )


def run_golden_day(
    day: str, *, driver: Literal["backtest", "replay", "paper"]
) -> JournalDigest:
    """Replay one golden day and digest its run-scoped journal.

    ``day`` is a name (``"trend"``) or file name (``"trend.json"``) under
    ``tests/golden/days/``. Only the ``"backtest"`` driver exists on today's
    path; the other drivers raise ``NotImplementedError``.
    """
    if driver != "backtest":
        raise NotImplementedError(
            f"driver {driver!r} has no journal-producing path on today's code; "
            "W0 implements driver='backtest' only"
        )
    doc = _load_day(day)
    candles = _candles(doc)
    instrument = candles[0].instrument
    assert isinstance(instrument, Equity)
    orders: list[dict[str, Any]] = list(doc.get("orders", []))

    restart_after = doc.get("restart_after_bar_index")
    if restart_after is None:
        events = _run_segment(candles, orders, instrument)
    else:
        cut = int(restart_after) + 1
        seg1_orders = [o for o in orders if int(o["bar_index"]) < cut]
        seg2_orders = [
            {**o, "bar_index": int(o["bar_index"]) - cut}
            for o in orders
            if int(o["bar_index"]) >= cut
        ]
        events = _run_segment(candles[:cut], seg1_orders, instrument)
        events += _run_segment(candles[cut:], seg2_orders, instrument)

    _check_r11(events, candles[-1].timestamp, doc["name"])

    id_tokens: dict[tuple[str, str], str] = {}
    lines = [
        json.dumps(_canonical(event, id_tokens), sort_keys=True, separators=(",", ":"))
        for event in events
    ]
    digest = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
    return JournalDigest(sha256=digest, events=len(events))
