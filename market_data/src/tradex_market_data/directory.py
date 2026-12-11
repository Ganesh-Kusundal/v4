"""Canonical instrument resolution shared by every gateway service."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, cast

from tradex_domain.instruments import instrument_from_id
from tradex_domain.enums import register_exchange
from tradex_domain.instruments import Instrument, Option
from tradex_domain.market_calendar import to_ist_naive
from tradex_domain.value_objects import InstrumentId

from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.errors import BadRequest, CapabilityUnsupported, InstrumentNotFound

#: External sources (Yahoo) that no broker carries: ``YH:<symbol>``.
SOURCE_EXCHANGE = "YH"
_SOURCE_SYMBOL = re.compile(r"[A-Z0-9^.\-=&]{1,24}")
register_exchange(SOURCE_EXCHANGE, "Yahoo")


def _pin(broker: str | None) -> str | None:
    """A ``broker=`` pin as this layer keys runtimes: stripped and lower-cased.

    ``_runtimes`` keys and ``ResolvedInstrument.source`` are lowercase by
    construction (``GatewayConfig.brokers`` is lower-cased when read from the
    environment and validated against the lowercase known-broker set, and the
    external source is registered as the literal ``"yahoo"``), so the caller's
    spelling is what needs normalizing — not the lookup side.
    """
    return None if broker is None else broker.strip().lower()


def parse_canonical(text: str, asset_class: str | None = None) -> InstrumentId:
    """Parse an external ID; ``asset_class=index`` normalizes to ``IDX``."""
    raw = text.strip().upper()
    if not raw:
        raise BadRequest("instrument id is required")
    if asset_class and asset_class.strip().lower() == "index":
        parts = [part for part in raw.split(":") if part]
        if not parts:
            raise BadRequest(f"invalid instrument id: {text!r}")
        return InstrumentId.index("IDX", parts[-1])
    if raw.startswith("IDX:"):
        parts = [part for part in raw.split(":") if part]
        if len(parts) < 2:
            raise BadRequest(f"invalid index id: {text!r}")
        return InstrumentId.index("IDX", parts[1])
    if raw.startswith(f"{SOURCE_EXCHANGE}:"):
        symbol = raw[len(SOURCE_EXCHANGE) + 1 :]
        if not _SOURCE_SYMBOL.fullmatch(symbol):
            # Same verdict as an unknown broker instrument: a malformed symbol
            # is indistinguishable from one Yahoo does not list.
            raise InstrumentNotFound("unknown instrument")
        return InstrumentId.index(SOURCE_EXCHANGE, symbol)
    try:
        parsed = InstrumentId.parse(raw)
    except ValueError as exc:
        raise BadRequest(str(exc)) from exc
    # A purely numeric underlying is a broker security ID, not a trading
    # symbol — security IDs are internal to the broker and never accepted
    # as canonical input.
    if parsed.underlying.isdigit():
        raise BadRequest(f"invalid instrument id: {text!r}")
    return parsed


@dataclass(frozen=True)
class ResolvedInstrument:
    instrument_id: InstrumentId
    instrument: Instrument
    brokers: tuple[str, ...]
    per_broker: Mapping[str, Instrument | None]
    lot_sizes: Mapping[str, int | None] = field(default_factory=dict)
    #: Name of the exclusive runtime serving an external source id, else None.
    source: str | None = None


@dataclass
class _ExpiryEntry:
    value: tuple[date, ...]
    expires_at: float


class InstrumentDirectory:
    def __init__(
        self,
        runtimes: Mapping[str, BrokerRuntime],
        *,
        clock: Callable[[], float] = time.monotonic,
        expiry_ttl: float = 300.0,
    ) -> None:
        self._runtimes = runtimes
        self._clock = clock
        self._expiry_ttl = expiry_ttl
        self._expiry_cache: dict[str, _ExpiryEntry] = {}
        self._lock = threading.Lock()

    def resolve(
        self, text: str, asset_class: str | None = None, *, capability: str | None = None
    ) -> ResolvedInstrument:
        instrument_id = parse_canonical(text, asset_class)
        per_broker: dict[str, Instrument | None] = {}
        lot_sizes: dict[str, int | None] = {}
        brokers: list[str] = []
        sources: list[str] = []
        for name, runtime in self._runtimes.items():
            instrument = runtime.instrument(instrument_id)
            per_broker[name] = instrument
            lot_sizes[name] = runtime.lot_size(instrument_id)
            if instrument is None or not runtime.available:
                continue
            if runtime.exclusive:
                sources.append(name)
            elif runtime.known(instrument_id):
                brokers.append(name)
        if str(instrument_id.exchange) == SOURCE_EXCHANGE:
            return self._resolve_source(instrument_id, per_broker, lot_sizes, sources, capability)
        try:
            canonical = instrument_from_id(instrument_id)
        except Exception as exc:  # noqa: BLE001 - malformed derivative IDs
            # Canonical wire message: the domain text names internal
            # construction details and must not reach the wire.
            raise InstrumentNotFound("unknown instrument") from exc
        if not brokers and not any(runtime.available for runtime in self._runtimes.values()):
            raise InstrumentNotFound("no broker is available")
        return ResolvedInstrument(
            instrument_id=instrument_id,
            instrument=canonical,
            brokers=tuple(brokers),
            per_broker=per_broker,
            lot_sizes=lot_sizes,
        )

    def _resolve_source(
        self,
        instrument_id: InstrumentId,
        per_broker: Mapping[str, Instrument | None],
        lot_sizes: Mapping[str, int | None],
        sources: list[str],
        capability: str | None,
    ) -> ResolvedInstrument:
        # An external source id is served by its source alone: never by a
        # broker, and never failed over to one.
        if not sources:
            raise InstrumentNotFound("unknown instrument")
        name = sources[0]
        runtime = self._runtimes[name]
        if capability is not None and not runtime.serves(capability):
            raise CapabilityUnsupported(f"{instrument_id} is not served for {capability}")
        return ResolvedInstrument(
            instrument_id=instrument_id,
            instrument=cast(Instrument, per_broker[name]),
            brokers=(name,),
            per_broker=per_broker,
            lot_sizes=lot_sizes,
            source=name,
        )

    def route(self, resolved: ResolvedInstrument, broker: str | None) -> str | None:
        """The runtime a request must go to, or ``broker`` when it is free to choose."""
        wanted = _pin(broker)
        if resolved.source is not None:
            if wanted is not None and wanted != resolved.source:
                raise BadRequest(f"{resolved.instrument_id} is served by {resolved.source} only")
            return resolved.source
        self.refuse_exclusive(broker, str(resolved.instrument_id))
        return wanted

    def refuse_exclusive(self, broker: str | None, subject: str | None = None) -> str | None:
        """Refuse a request pinned to an external source, which serves no broker id.

        ``route`` is the instrument-aware form of this verdict; paths that resolve
        no instrument (expired candles) call it directly. Without it a pinned
        ``broker=yahoo`` reaches a broker-only capability and the adapter's
        ``AttributeError`` becomes a 503 that benches a healthy source.

        Answers with the pin as this layer keys it, so a caller that forwards it as
        ``preferred`` pins the runtime the caller named instead of silently falling
        back to the capability's primary: the comparison is case-insensitive on both
        sides, so ``?broker=Yahoo`` is refused rather than served by a peer.

        A pin naming no configured runtime is refused here too, after that comparison
        (an empty ``?broker=`` stays the unpinned request it reads as). Dropped instead,
        ``router.order`` loses it and the capability's primary answers — so a typo like
        ``?broker=dahn`` silently reads the *other* broker's data, while
        ``/v1/portfolio`` already answered that same request with 400.
        """
        wanted = _pin(broker)
        runtime = self._runtimes.get(wanted) if wanted else None
        if runtime is not None and runtime.exclusive:
            raise BadRequest(
                f"{subject} is not served by {wanted}"
                if subject is not None
                else f"{wanted} serves {SOURCE_EXCHANGE}: instruments only"
            )
        if wanted and runtime is None:
            # The caller's own spelling, as ``/v1/portfolio`` echoes it.
            raise BadRequest(f"unknown broker: {broker!r}")
        return wanted

    def instrument(self, text: str, asset_class: str | None = None) -> Instrument:
        return self.resolve(text, asset_class).instrument

    def lot_size(self, instrument_id: InstrumentId | str, broker: str | None = None) -> int | None:
        return self._contract_meta("lot_size", instrument_id, broker)

    def tick_size(
        self, instrument_id: InstrumentId | str, broker: str | None = None
    ) -> float | None:
        """Minimum price step in rupees, or None when no broker master has it."""
        return self._contract_meta("tick_size", instrument_id, broker)

    def _contract_meta(
        self, field_name: str, instrument_id: InstrumentId | str, broker: str | None
    ) -> Any:
        if isinstance(instrument_id, InstrumentId):
            iid = instrument_id
        else:
            try:
                iid = parse_canonical(str(instrument_id))
            except BadRequest:
                return None
        names: list[str] = []
        wanted = _pin(broker)
        if wanted and wanted in self._runtimes:
            names.append(wanted)
        names.extend(name for name in self._runtimes if name not in names)
        for name in names:
            value = getattr(self._runtimes[name], field_name)(iid)
            if value is not None:
                return value
        return None

    def search(
        self,
        query: str,
        *,
        asset_class: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        wanted = asset_class.strip().lower() if asset_class else None
        q_upper = query.strip().upper()
        if not q_upper:
            return []
        merged: dict[str, dict[str, Any]] = {}
        for name, runtime in self._runtimes.items():
            for instrument in runtime.search(query):
                if wanted and str(instrument.asset_class.value).lower() != wanted:
                    continue
                key = str(instrument.instrument_id)
                entry = merged.setdefault(
                    key,
                    {"instrument": instrument, "brokers": set()},
                )
                entry["brokers"].add(name)

        def _sort_key(item: tuple[str, dict[str, Any]]) -> tuple[int, int, str, str]:
            iid_str, entry = item
            inst: Instrument = entry["instrument"]
            sym_u = inst.symbol.upper()
            ac = str(inst.asset_class.value).lower()
            exact_rank = 0 if sym_u == q_upper else (1 if sym_u.startswith(q_upper) else 2)
            spot_rank = 0 if ac in {"index", "equity"} else 1
            return (exact_rank, spot_rank, ac, iid_str)

        top_entries = sorted(merged.items(), key=_sort_key)[:limit]
        rows: list[dict[str, Any]] = []
        for _, entry in top_entries:
            inst = entry["instrument"]
            broker_names = sorted(entry["brokers"])
            lot_sizes: dict[str, int | None] = {}
            for name in broker_names:
                lot_size = self._runtimes[name].lot_size(inst.instrument_id)
                if lot_size is not None:
                    lot_sizes[name] = lot_size
            rows.append(
                {
                    **self.instrument_meta(inst, broker_names, lot_sizes),
                    "tick_size": self.tick_size(inst.instrument_id),
                }
            )
        return rows

    def expiries(self, underlying: Instrument) -> list[date]:
        key = str(underlying.instrument_id)
        now = self._clock()
        with self._lock:
            cached = self._expiry_cache.get(key)
            if cached is not None and cached.expires_at > now:
                return list(cached.value)
        today = to_ist_naive(datetime.now(UTC)).date()
        found: set[date] = set()
        for runtime in self._runtimes.values():
            # ``exclusive`` is load-bearing, not decoration: an external source has no
            # options, and the only reason a Yahoo runtime used to be unable to corrupt
            # this answer was that ``BrokerRuntime.search`` swallows every exception the
            # adapter raises for an unsupported lookup. A source that ever grows a real
            # symbol ``search`` would feed candidate expiries through the
            # underlying-name comparison below and decide which chain a broker answers.
            if not runtime.available or runtime.exclusive:
                continue
            for instrument in runtime.search(underlying.symbol):
                if not isinstance(instrument, Option):
                    continue
                if instrument.expiry is None or instrument.expiry < today:
                    continue
                if instrument.instrument_id.underlying.upper() != underlying.symbol.upper():
                    continue
                found.add(instrument.expiry)
        ordered = tuple(sorted(found))
        with self._lock:
            self._expiry_cache[key] = _ExpiryEntry(ordered, now + self._expiry_ttl)
        return list(ordered)

    def nearest_expiry(self, underlying: Instrument) -> date | None:
        dates = self.expiries(underlying)
        return dates[0] if dates else None

    @staticmethod
    def instrument_meta(
        instrument: Instrument,
        brokers: Iterable[str] = (),
        lot_sizes: Mapping[str, int | None] | None = None,
    ) -> dict[str, Any]:
        broker_list = list(brokers)
        sizes = dict(lot_sizes or {})
        resolved_lot_size = next(
            (sizes[name] for name in broker_list if sizes.get(name) is not None),
            None,
        )
        return {
            "instrument_id": str(instrument.instrument_id),
            "symbol": instrument.symbol,
            "exchange": str(instrument.exchange),
            "asset_class": str(instrument.asset_class.value).lower(),
            "expiry": instrument.expiry.isoformat() if instrument.expiry else None,
            "strike": str(instrument.strike) if instrument.strike is not None else None,
            "right": instrument.option_type,
            "lot_size": resolved_lot_size,
            "lot_size_by_broker": {
                name: value for name, value in sizes.items() if value is not None
            },
            "brokers": sorted(broker_list),
        }
