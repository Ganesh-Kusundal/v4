"""``OrderStreamWatchdog`` -- the order-socket half of the old feed monitor.

The quote-tape monitors (``FeedStaleMonitor``, ``SymbolCadenceMonitor``) moved
to ``tradex_market_data.feed.monitor``; this module re-exports them so existing
importers keep working until INT removes the shim (W3B shim rule). The watchdog
stays in runtime: it watches the broker *order* stream, not the feed.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from tradex_domain.constants import ORDER_FEED_STALE_AFTER
from tradex_market_data.feed.monitor import *  # noqa: F403  (shim re-export)
from tradex_market_data.feed.monitor import (  # noqa: F401
    CADENCE_GRACE_SECONDS,
    CADENCE_WINDOW_SECONDS,
    CadenceViolation,
    FeedStaleMonitor,
    SymbolCadenceMonitor,
    in_session_hours,
    master_exempt,
    master_row_status,
    normalize_master_status,
)
from tradex_market_data.feed.readiness import FeedState

log = logging.getLogger(__name__)


#: Frame age (seconds) after which a quiet **order** stream is DEGRADED.
#: The quote threshold is 30s (AC-12); the order stream is twice as tolerant
#: because order updates are event-driven and legitimately rare, but it must
#: still be bounded — a socket that goes permanently quiet leaves a resting
#: order believed live, which is the more expensive failure of the two.

#: Bounded interval (seconds) within which the order stream must *prove* it is
#: alive after a subscription attempt.
#:
#: The frame-age rule can only judge a stream that has already answered once:
#: before the first frame there is no age, so ``age_seconds()`` is ``None`` and
#: a socket that never connects looks exactly like a quiet session. That is the
#: hole F16 names, and it is the expensive direction: an order socket that
#: never came up leaves every resting order believed live, forever.
#:
#: The deadline starts at the subscription attempt and ends when the stream
#: proves liveness, either by delivering a frame or by presenting readiness
#: evidence (a subscription acknowledgement, a heartbeat, or a qualified REST
#: health check). A quiet but healthy account proves liveness through the
#: evidence, so it never needs a trade to stay qualified.
ORDER_FEED_READY_AFTER = 90.0

#: The kinds of evidence that prove the order socket is answering, for a
#: stream that has not delivered an order frame.
#:
#: An unknown kind is rejected rather than counted, so a typo in a provider
#: adapter cannot silently become a liveness proof.
READINESS_EVIDENCE_KINDS = frozenset(
    {"SUBSCRIPTION_ACK", "HEARTBEAT", "REST_HEALTH"}
)


class OrderStreamWatchdog:
    """Frame-age watchdog for the broker order/portfolio stream (AC-12).

    :class:`FeedStaleMonitor` covers the *quote* tape only. This covers the
    other socket, and it exists for one specific reason: a silently dead order
    stream is the one that leaves a resting order believed live. The socket
    blocks in ``recv()`` forever, nothing raises, and every downstream
    "no update" reading is indistinguishable from "no fills happened" — so
    the only way to notice is to time the frames out ourselves.

    Unlike the quote path this is a plain frame counter, not per-instrument:
    the order stream carries no symbol to attribute staleness to.

    It marks the **same** :class:`~tradex_runtime.feed_supervisor.FeedSupervisor`
    the quote path marks, so a dead order socket trips the existing
    ``require_feed`` gate rather than needing a second, parallel gate that
    nothing reads. That is the fail-closed direction: a false DEGRADED is a
    refusal to trade, a missed DEGRADED is a resting order with no exit.
    """

    def __init__(
        self,
        supervisor: Any,
        *,
        stale_after: float = ORDER_FEED_STALE_AFTER,
        ready_after: float = ORDER_FEED_READY_AFTER,
        enabled: bool = True,
        clock: Callable[[], datetime] | None = None,
        probe: Callable[[], bool] | None = None,
    ) -> None:
        self._supervisor = supervisor
        #: Broker's existing REST health check (``verify_connection``). Its
        #: success is ``REST_HEALTH`` readiness evidence, so a quiet healthy
        #: account is not degraded for having no order to report. It proves
        #: the account answers over REST, not that the order socket does.
        self._probe = probe
        self._last_probe_at: datetime | None = None
        #: True only while the shared supervisor is DEGRADED because of *us*.
        self._caused_degrade = False
        self._stale_after = float(stale_after)
        self._ready_after = float(ready_after)
        self._enabled = bool(enabled)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._last_frame_at: datetime | None = None
        self._lock = threading.Lock()
        #: Set once the stream has gone quiet, cleared by the next frame, so a
        #: DEGRADED→READY transition is a real event rather than a poll artefact.
        self._reported = False
        #: When the subscription was attempted. Starts the readiness deadline.
        self._subscribed_at: datetime | None = None
        #: Last proof of liveness that did not need an order frame.
        self._last_readiness_at: datetime | None = None
        self._readiness_kind: str | None = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def stale_after(self) -> float:
        return self._stale_after

    @property
    def ready_after(self) -> float:
        return self._ready_after

    @property
    def last_frame_at(self) -> datetime | None:
        with self._lock:
            return self._last_frame_at

    @property
    def readiness_kind(self) -> str | None:
        with self._lock:
            return self._readiness_kind

    def mark_subscribed(self, at: datetime | None = None) -> None:
        """Record the subscription attempt that starts the readiness deadline.

        Called when the order subscription is actually attempted, not when the
        watchdog is constructed: a watchdog built for a mode that never
        subscribes must not age a stream nobody asked for.
        """
        with self._lock:
            self._subscribed_at = at or self._clock()

    def record_readiness(
        self, kind: str, at: datetime | None = None
    ) -> None:
        """Record proof that the order socket is answering.

        ``kind`` must be one of :data:`READINESS_EVIDENCE_KINDS`. A frame is
        the strongest proof and is recorded by :meth:`record_frame`; this is
        for the case where the account is simply quiet, so liveness has to come
        from somewhere other than an order update.
        """
        if kind not in READINESS_EVIDENCE_KINDS:
            raise ValueError(
                f"unknown order-stream readiness evidence {kind!r}; "
                f"expected one of {sorted(READINESS_EVIDENCE_KINDS)}"
            )
        with self._lock:
            self._last_readiness_at = at or self._clock()
            self._readiness_kind = kind

    def record_frame(self, at: datetime | None = None) -> None:
        """Stamp liveness. Called for **every** order-stream frame.

        Deliberately records on any frame, including a status-only update the
        fill bridge later discards: the question this answers is "is the
        socket answering at all", and a status frame is an answer.
        """
        with self._lock:
            self._last_frame_at = at or self._clock()
            self._reported = False

    def reset(self) -> None:
        """Forget the frame clock and restart the readiness deadline.

        A deliberate reconnect must not inherit the old socket's silence, and
        it must not inherit an exemption either: the deadline restarts from
        now, so the new socket has to prove liveness within the same bounded
        window as the first one.
        """
        with self._lock:
            self._last_frame_at = None
            self._reported = False
            self._last_readiness_at = None
            self._readiness_kind = None
            self._subscribed_at = self._clock()

    def age_seconds(self) -> float | None:
        """Seconds since the last frame; ``None`` if no frame has arrived."""
        with self._lock:
            last = self._last_frame_at
        if last is None:
            return None
        return max(0.0, (self._clock() - last).total_seconds())

    def readiness_state(self) -> str:
        """Where the stream stands on *readiness* (not on frame age).

        ``UNATTEMPTED`` no subscription was attempted, ``PENDING`` the deadline
        is running, ``PROVEN`` liveness was demonstrated, ``EXPIRED`` the
        deadline ran out without proof.
        """
        with self._lock:
            frame = self._last_frame_at
            readiness = self._last_readiness_at
            subscribed = self._subscribed_at
        now = self._clock()
        if frame is not None:
            return "PROVEN"
        if readiness is not None:
            age = max(0.0, (now - readiness).total_seconds())
            return "PROVEN" if age <= self._ready_after else "EXPIRED"
        if subscribed is not None:
            age = max(0.0, (now - subscribed).total_seconds())
            return "PENDING" if age <= self._ready_after else "EXPIRED"
        return "UNATTEMPTED"

    def stale_reason(self) -> str | None:
        """Why the stream cannot be trusted, or ``None`` when it can."""
        if not self._enabled:
            return None
        age = self.age_seconds()
        if age is not None:
            if age <= self._stale_after:
                return None
            with self._lock:
                proof = self._last_readiness_at
            if proof is not None and (self._clock() - proof).total_seconds() <= self._ready_after:
                return None  # quiet account, but REST/heartbeat proof is fresh
            return "SILENT_AFTER_LIVE"
        state = self.readiness_state()
        if state == "EXPIRED":
            return "NEVER_READY"
        return None

    def is_stale(self) -> bool:
        """Whether the order stream is too quiet to be trusted right now.

        The single staleness predicate this watchdog and the recovery gate
        share. A stream that has answered at least once is judged by frame age.
        A stream that has **never** answered is judged by the readiness
        deadline that starts at the subscription attempt: a socket that never
        comes up is the failure this lane exists for, and it used to be
        invisible because an unanswered stream had no age to measure.
        """
        return self.stale_reason() is not None

    def _run_probe(self) -> None:
        """Turn a passing REST health check into readiness evidence.

        Throttled to a third of the readiness window so a poll every few
        seconds does not spend provider quota; a raising or failing probe is
        simply no evidence.
        """
        if self._probe is None:
            return
        now = self._clock()
        last = self._last_probe_at
        if last is not None and (now - last).total_seconds() < self._ready_after / 3:
            return
        self._last_probe_at = now
        try:
            ok = bool(self._probe())
        except Exception:  # noqa: BLE001 - a broken probe is no evidence
            log.warning("order stream REST health probe failed", exc_info=True)
            return
        if ok:
            self.record_readiness("REST_HEALTH", now)

    def _restore(self) -> bool:
        """Undo a DEGRADED this watchdog caused once the stream is trusted again."""
        sup = self._supervisor
        if sup.state is FeedState.DEGRADED:
            epoch = sup.recovery_started()
            sup.recovery_succeeded(
                last_event_at=sup.last_event_at,
                recovered_through=sup.recovered_through,
                epoch=epoch,
            )
            log.warning("order stream healthy again: feed restored to READY")
        self._caused_degrade = False
        return True

    def check(self, *, quote_stale: bool = False) -> bool:
        """Mark the feed DEGRADED if the order stream is too quiet.

        When the stream is trusted again, restores a DEGRADED that this
        watchdog itself caused (not while the quote tape is also stale).

        Returns ``True`` when this call is the one that degraded. Never
        raises: a watchdog that dies is a watchdog that stopped watching.

        The verdict is re-asserted, not merely latched. A quote-side recovery
        can move the shared supervisor back to READY while the order socket is
        still silent, and a latched watchdog would leave that dead socket
        behind a healthy-looking feed forever.
        """
        reason = self.stale_reason()
        if reason is not None:
            self._run_probe()
            reason = self.stale_reason()
        if reason is None:
            if self._caused_degrade and not quote_stale:
                self._restore()
            return False
        with self._lock:
            already_reported = self._reported
            self._reported = True
        state = getattr(self._supervisor, "state", None)
        if already_reported and state is FeedState.DEGRADED:
            return False
        mark = getattr(self._supervisor, "mark_stale", None)
        if not callable(mark):
            return False
        mark()
        # Only own the degrade if we were the ones to cause it: a supervisor
        # already DEGRADED for another reason (failed recovery) is not ours to restore.
        if state is not FeedState.DEGRADED:
            self._caused_degrade = True
        if already_reported:
            # The supervisor had been recovered behind our back; the state is
            # re-asserted but the outage was already logged once.
            return False
        if reason == "NEVER_READY":
            log.warning(
                "order stream never proved readiness within %.1fs of the "
                "subscription attempt: marking feed DEGRADED — a resting order "
                "cannot be believed live on a socket that never answered",
                self._ready_after,
            )
        else:
            log.warning(
                "order stream silent for %.1fs (> %.1fs): marking feed DEGRADED — "
                "a resting order cannot be believed live on a dead socket",
                self.age_seconds() or 0.0, self._stale_after,
            )
        return True
