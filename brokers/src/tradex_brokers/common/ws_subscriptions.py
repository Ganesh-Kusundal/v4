"""Single owner of a stream backend's subscription state.

A backend has one socket and therefore one *wire set* — the instruments the
venue has actually been asked to send — but any number of subscriptions over
one or more *modes* (Upstox serves quote ``full`` and depth ``full_d30`` on the
same connection; Dhan splits them across sockets, so it uses one mode each).

That state used to be kept in four hand-maintained copies per backend:
``_subscribed_instruments`` (ordered wire list), ``_instrument_refs``
(per-instrument counts), a per-mode key list, and each subscription's own
instrument set. Only some of them were updated on the partial-unsubscribe path,
and the copies drifted: an instrument dropped from the wire stayed in its
subscription's set, so re-subscribing it was a silent no-op on Dhan (no frame,
no wire entry, no ticks) and left a zero-refcount key on the Upstox wire (the
next unrelated unsubscribe tore down a live subscription).

:class:`SubscriptionLedger` makes the four views projections of one state, so
they cannot disagree:

* ``_refs[(instrument_id, mode)]`` — how many subscriptions hold it;
* ``_subs[subscription_id][mode]`` — which instruments that subscription holds;
* ``_mode_ids[mode]`` — instruments with at least one holder in that mode;
* ``_wire`` — ordered instruments with a holder in *any* mode.

Threading: the ledger owns no lock. Callers mutate it while holding the
backend's ``_state_lock`` (which is what every existing call site already
does), so a subscribe and a partial-unsubscribe cannot interleave.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any

from tradex_domain.instruments import Instrument
from tradex_domain.value_objects import InstrumentId

Refs = dict[tuple[InstrumentId, str], int]


def _instrument_id(value: Instrument | InstrumentId) -> InstrumentId:
    """Accept an instrument or a bare id (unsubscribe paths pass both)."""
    return getattr(value, "instrument_id", value)


class SubscriptionLedger:
    """Reference-counted subscription state for one stream backend.

    ``provider_key`` maps an ``InstrumentId`` to the venue's wire key, used to
    build replay/unsubscribe payloads; it may be ``None`` for a backend that
    only ever needs instruments (Dhan derives its own payloads).
    """

    def __init__(
        self, *, provider_key: Callable[[InstrumentId], Any] | None = None
    ) -> None:
        self._provider_key = provider_key
        self._refs: Refs = {}
        self._subs: dict[str, dict[str, set[InstrumentId]]] = {}
        self._mode_ids: dict[str, set[InstrumentId]] = {}
        self._wire: list[Instrument] = []
        self._wire_ids: set[InstrumentId] = set()

    # -- mutation -----------------------------------------------------------

    def register(
        self,
        subscription_id: str,
        instruments: Sequence[Instrument],
        *,
        mode: str,
    ) -> list[Instrument]:
        """Take a reference on *instruments* for *mode*.

        Returns the instruments that are newly on the wire **for this mode**,
        i.e. exactly those needing a subscribe frame now. An instrument already
        held by another subscription in the same mode needs no frame; one held
        only in a different mode does, and is returned.
        """
        by_mode = self._subs.setdefault(subscription_id, {}).setdefault(mode, set())
        mode_ids = self._mode_ids.setdefault(mode, set())
        new_in_mode: list[Instrument] = []
        for inst in instruments:
            iid = inst.instrument_id
            if iid in by_mode and self._refs.get((iid, mode), 0) > 0:
                continue
            by_mode.add(iid)
            self._refs[(iid, mode)] = self._refs.get((iid, mode), 0) + 1
            if iid not in mode_ids:
                mode_ids.add(iid)
                new_in_mode.append(inst)
            if iid not in self._wire_ids:
                self._wire_ids.add(iid)
                self._wire.append(inst)
        return new_in_mode

    def release_subscription(self, subscription_id: str) -> dict[str, list[InstrumentId]]:
        """Release everything *subscription_id* still holds.

        Returns the instruments released per mode (the caller sends an
        unsubscribe frame for those the venue supports).
        """
        by_mode = self._subs.pop(subscription_id, {})
        released: dict[str, list[InstrumentId]] = {}
        for mode, ids in by_mode.items():
            for iid in self._drop(ids, modes=(mode,)):
                released.setdefault(mode, []).append(iid)
        return released

    def release(
        self,
        instruments: Iterable[Instrument | InstrumentId],
        *,
        modes: Sequence[str] | None = None,
        subscription_id: str | None = None,
    ) -> dict[str, list[InstrumentId]]:
        """Release one hold on each of *instruments*.

        With ``subscription_id`` the hold released is that subscription's own,
        and an instrument it does not hold is left alone. Without it the caller
        is anonymous and the oldest holder lets go.

        This is the partial-unsubscribe path. Dropping the id from each
        subscription's own set is what lets the same subscription subscribe it
        again later and actually get a frame — the defect this ledger exists to
        prevent. ``modes`` defaults to every mode the instrument is held in.
        """
        released: dict[str, list[InstrumentId]] = {}
        for value in instruments:
            iid = _instrument_id(value)
            wanted = tuple(modes) if modes is not None else self._modes_of(iid)
            for mode in wanted:
                for released_id in self._drop(
                    (iid,), modes=(mode,), holder=subscription_id
                ):
                    released.setdefault(mode, []).append(released_id)
        return released

    def _drop(
        self,
        ids: Iterable[InstrumentId],
        *,
        modes: Sequence[str],
        holder: str | None = None,
    ) -> list[InstrumentId]:
        """Release one hold on each of *ids* in *modes*.

        A partial release says "one holder is going away" without naming it, so
        exactly one holder lets go — and the refcount follows the sets, which
        is the invariant that keeps them from drifting: ``refs[(iid, mode)]``
        equals the number of subscriptions holding ``iid`` in that mode. That
        is also what makes re-subscribe work: the released subscription no
        longer holds the id, so :meth:`register` sees it as new, re-adds it to
        the wire and asks for a frame.
        """
        released: list[InstrumentId] = []
        for iid in ids:
            for mode in modes:
                holders = self._holders(iid, mode)
                if holder is not None:
                    if holder not in holders:
                        continue  # the named subscription holds nothing here
                    holders = [holder]
                for subscription_id in holders[:1]:
                    self._subs[subscription_id][mode].discard(iid)
                    self._prune_subscription(subscription_id)
                refs = self._refs.get((iid, mode), 0)
                if refs <= 1:
                    self._refs.pop((iid, mode), None)
                    mode_ids = self._mode_ids.get(mode)
                    if mode_ids is not None and iid in mode_ids:
                        mode_ids.discard(iid)
                        if not mode_ids:
                            self._mode_ids.pop(mode, None)
                        released.append(iid)
                else:
                    self._refs[(iid, mode)] = refs - 1
            if not self._modes_of(iid):
                self._wire_ids.discard(iid)
                self._wire = [i for i in self._wire if i.instrument_id != iid]
        return released

    def _holders(self, iid: InstrumentId, mode: str) -> list[str]:
        """Subscription ids holding *iid* in *mode*, in registration order."""
        return [
            subscription_id
            for subscription_id, by_mode in self._subs.items()
            if iid in by_mode.get(mode, ())
        ]

    def _prune_subscription(self, subscription_id: str) -> None:
        """Drop a subscription entry once it holds nothing (keeps ``_subs`` tidy)."""
        by_mode = self._subs.get(subscription_id)
        if by_mode is None:
            return
        for mode in [mode for mode, ids in by_mode.items() if not ids]:
            by_mode.pop(mode, None)
        if not by_mode:
            self._subs.pop(subscription_id, None)

    # -- views --------------------------------------------------------------

    def wire(self) -> list[Instrument]:
        """The ordered instruments the venue is sending (any mode)."""
        return list(self._wire)

    def mode_instruments(self, mode: str) -> list[Instrument]:
        """Wire instruments held in *mode*, in first-subscribed order."""
        live = self._mode_ids.get(mode, set())
        return [inst for inst in self._wire if inst.instrument_id in live]

    def mode_keys(self, mode: str) -> list[str]:
        """Provider keys held in *mode*, in first-subscribed order."""
        if self._provider_key is None:
            return []
        keys: list[str] = []
        for inst in self.mode_instruments(mode):
            key = self._provider_key(inst.instrument_id)
            if key is not None:
                keys.append(str(key))
        return keys

    def modes(self) -> tuple[str, ...]:
        return tuple(self._mode_ids)

    def refs(self) -> Refs:
        """Snapshot of the per-(instrument, mode) reference counts."""
        return dict(self._refs)

    def flat_refs(self) -> dict[InstrumentId, int]:
        """Refcounts summed across modes, keyed by instrument (single-mode view)."""
        flat: dict[InstrumentId, int] = {}
        for (iid, _mode), count in self._refs.items():
            flat[iid] = flat.get(iid, 0) + count
        return flat

    def holds(self, subscription_id: str, instrument: Instrument | InstrumentId) -> bool:
        iid = _instrument_id(instrument)
        return any(
            iid in ids for ids in self._subs.get(subscription_id, {}).values()
        )

    def _modes_of(self, iid: InstrumentId) -> tuple[str, ...]:
        return tuple(mode for (held, mode) in self._refs if held == iid)


__all__ = ["SubscriptionLedger"]
