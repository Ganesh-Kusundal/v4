"""Store-first fundamentals with provider fill, merge, TTL cache and single-flight.

Mirrors :class:`~tradex_market_data.news.NewsService`'s shape but reads the parquet
store first and only calls providers on a miss or a stale row, because reference
data changes on the order of quarters, not seconds. The market-cap/free-float
derivation is deliberately *outside* that cache (see :meth:`_one`): it rides a
live LTP fetch, so it is recomputed per request while the base payload keeps the
TTL rules. This layer produces one payload per instrument and leaves the HTTP
envelope to the route (Task 9).
"""

from __future__ import annotations

import http.client
import logging
import time
from collections.abc import Callable, Sequence
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from tradex_domain.fundamentals import (
    PHASE1_FIELDS,
    FundamentalsProvider,
    FundamentalsSnapshot,
)
from tradex_domain.value_objects import InstrumentId
from tradex_market_data.fundamentals.providers import coalesce, is_absent, merge_snapshots
from tradex_market_data.fundamentals.store import FundamentalsStore

from tradex_market_data.cache import SingleFlight, TTLCache
from tradex_market_data.config import FundamentalsConfig
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.errors import (
    BadRequest,
    FundamentalsUnavailable,
    InstrumentNotFound,
    UnsupportedField,
)
from tradex_market_data.quotes import QuoteService

log = logging.getLogger(__name__)

#: A provider that cannot be reached degrades the answer, it does not fail the
#: request. ``TimeoutError`` has been an ``OSError`` subclass since 3.10, and
#: ``HTTPException`` is what a truncated response raises — the same two families
#: ``providers/nse.py`` and ``providers/yahoo.py`` swallow internally. Anything
#: else (``TypeError``, ``ValueError`` from a caller bug) must stay loud.
_PROVIDER_ERRORS: tuple[type[BaseException], ...] = (OSError, http.client.HTTPException)

#: ``?source=`` values that mean "every enabled provider, merged" (design §5).
#: An omitted parameter, an empty query value and the literal ``auto`` are the same
#: request; any other name is a provider selector, and a name no provider answers
#: to selects nothing (the store is still served, and a cold store is unavailable).
_AUTO_SOURCES: frozenset[str | None] = frozenset({None, "", "auto"})


class FundamentalsService:
    """Reads the store, fills from providers, merges, and degrades on partial data."""

    def __init__(
        self,
        directory: InstrumentDirectory,
        store: FundamentalsStore,
        providers: Sequence[FundamentalsProvider],
        config: FundamentalsConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
        quotes: QuoteService | None = None,
    ) -> None:
        self._directory = directory
        self._store = store
        self._providers: list[FundamentalsProvider] = list(providers)
        self._config = config
        self._clock = clock
        # Optional so the reference-data read works with no quote feed wired (the
        # derived block then carries nulls); app wiring (Task 9/10) passes it in.
        self._quotes = quotes
        self._cache = TTLCache()
        self._flight = SingleFlight()

    def fundamentals(
        self,
        instruments: list[str],
        *,
        fields: list[str] | None = None,
        source: str | None = None,
        refresh: bool = False,
        derive: Callable[[InstrumentId], tuple[Decimal, int] | None] | None = None,
    ) -> list[dict[str, Any]]:
        """One payload per requested instrument, in the order they were asked for.

        Always a list: the single-instrument GET route unwraps ``items[0]`` and the
        batch route wraps the list, so the envelope lives there and not here.
        """
        if not instruments:
            raise BadRequest("instruments is required (comma-separated, e.g. NSE:TCS)")
        if len(instruments) > self._config.batch_max:
            raise BadRequest(f"at most {self._config.batch_max} instruments per request")
        requested = self.resolve_fields(fields)
        return [
            self._one(self._resolve(raw), requested, source, refresh, derive) for raw in instruments
        ]

    # ------------------------------------------------------------------ resolve

    def _resolve(self, raw: str) -> InstrumentId:
        """Turn an external token into an id, keeping the caller's token in the message.

        ``InstrumentDirectory.resolve`` already types its own failures, so each is
        re-raised with the token that caused it rather than sniffed from the text.
        Malformed tokens reach here as ``BadRequest`` (that is what
        ``parse_canonical`` turns ``InstrumentId``'s ``ValueError`` into); the
        ``ValueError`` arm is the id constructor itself, which the index shortcut
        calls unwrapped.
        """
        try:
            return self._directory.resolve(raw).instrument_id
        except InstrumentNotFound as exc:
            raise InstrumentNotFound(f"unknown instrument: {raw}") from exc
        except (BadRequest, ValueError) as exc:
            raise BadRequest(f"invalid instrument: {raw}") from exc

    def resolve_fields(self, fields: Sequence[str] | None) -> tuple[str, ...]:
        """Validate a requested field set once, before any per-instrument work.

        Public because it is a *request*-level property: the batch route calls it up
        front so one typo'd field name is a single 422 envelope instead of N identical
        ``unsupported_field`` items in a 200 body. Raises :class:`UnsupportedField`
        naming every offending field at once.
        """
        if not fields:
            return PHASE1_FIELDS
        unknown = [name for name in fields if name not in PHASE1_FIELDS]
        if unknown:
            raise UnsupportedField(f"unsupported field(s): {', '.join(unknown)}")
        return tuple(fields)

    # -------------------------------------------------------------------- read

    def _one(
        self,
        iid: InstrumentId,
        requested: Sequence[str],
        source: str | None,
        refresh: bool,
        derive: Callable[[InstrumentId], tuple[Decimal, int] | None] | None,
    ) -> dict[str, Any]:
        now = self._clock()
        # The BASE payload (fields/coverage/degraded) is derive-independent, so it
        # lives under this derive-free key and every caller — including the HTTP
        # surface, which always derives — gets it from the TTL. W6 withheld the
        # *derived block* from the cache by excluding derive callers wholesale, which
        # meant the production path never cached: every request paid a store read and
        # a cold store re-ran the fill. The block itself is still attached fresh per
        # request (see :meth:`_serve`): a price-derived market cap belongs to the
        # moment the price was read, not the moment the row was.
        cache_key = (str(iid), tuple(requested), source)
        if not refresh:
            hit = self._cache.get(cache_key, now)
            if hit is not None:
                return self._serve(hit, derive, cached=True)
        with self._flight.lock(cache_key):
            # Second check: a concurrent caller may have filled it while we queued.
            # ``refresh`` skips the get wholesale, so a refresh re-runs the fill.
            if not refresh:
                hit = self._cache.get(cache_key, now)
                if hit is not None:
                    return self._serve(hit, derive, cached=True)
            snap, from_store, fill_failed = self._load_snapshot(iid, source, refresh)
            if snap is None:
                raise InstrumentNotFound(f"no fundamentals for {iid}")
            payload = self._build_payload(iid, snap, requested, from_store, fill_failed)
            # Pin the answer only when the path that produced it had nothing left to
            # give. A fresh store read is exactly what the next request would read, and
            # a clean fill was just persisted, so both are safe to replay for the TTL.
            # A *degraded fill* is not: it is either a stale fallback or a partial
            # merge, and caching it would hide both the retried provider and any row the
            # sync script backfills, until the TTL expires.
            #
            # ``from_store`` covers the case where the fill never ran (fresh row, so the
            # provider was never reached); the gaps ``degraded`` then reports are a
            # property of the stored row, and replaying them is honest.
            #
            # The entry is (base payload without the ``cached`` flag, snapshot): the
            # flag is re-set on every serve so whatever path a hit took it reads
            # cached=True, and the snapshot lets a hit recompute ``derived`` without a
            # second store read. ``derived`` itself is never stored. The payload is
            # deep-copied: the dict comprehension alone would leave ``fields`` and
            # ``coverage`` as the same objects the live response holds, so any later
            # mutation of a response would write through into the cache.
            if from_store or not fill_failed:
                self._cache.put(
                    cache_key,
                    (
                        deepcopy({key: value for key, value in payload.items() if key != "cached"}),
                        snap,
                    ),
                    self._config.cache_ttl_seconds,
                    now,
                )
            return self._serve((payload, snap), derive, cached=bool(from_store))

    def _serve(
        self,
        entry: tuple[dict[str, Any], FundamentalsSnapshot],
        derive: Callable[[InstrumentId], tuple[Decimal, int] | None] | None,
        *,
        cached: bool,
    ) -> dict[str, Any]:
        """Copy the cached base payload and attach a freshly computed derived block.

        Always a new dict: the cached entry must never gain (or lose) a key through a
        caller's response. ``derive is not None`` lets mypy narrow the callable.
        """
        payload, snap = entry
        answer: dict[str, Any] = {**payload, "cached": cached}
        if derive is not None:
            answer["derived"] = self._compute_derived(snap, derive)
        return answer

    def _load_snapshot(
        self, iid: InstrumentId, source: str | None, refresh: bool
    ) -> tuple[FundamentalsSnapshot | None, bool, bool]:
        """Return (snapshot, served_from_store, provider_fill_failed).

        ``served_from_store`` is true only for the early return: a fresh row read
        straight out of parquet, with no provider consulted. Every other answer came
        off a fill, so it is either merged provider data (possibly partial, hence
        ``provider_fill_failed``) or the aged row used as a fallback.
        """
        existing = self._store.read(iid)
        if not refresh and existing is not None and not self._is_stale(existing):
            return existing, True, False
        selected = self._select_providers(source)
        if not selected and existing is None:
            # Two distinct empties: no provider is enabled at all (config), versus
            # enabled providers that the named ``source`` selects none of (selector).
            # Only the auto/None selector can mean "nothing enabled" when providers
            # exist, so a named source that matches nothing says which source missed.
            raise FundamentalsUnavailable(
                f"no providers match source {source!r}"
                if self._providers and source not in _AUTO_SOURCES
                else "no fundamentals provider enabled"
            )
        snaps: list[FundamentalsSnapshot] = []
        fill_failed = False
        for provider in selected:
            try:
                snaps.extend(provider.fetch([iid]))
            except _PROVIDER_ERRORS as exc:
                # Class name only: the message a data host raises carries its own
                # URL, and this is the same rule the sibling portfolio read follows.
                log.warning(
                    "fundamentals provider %s failed for %s (%s)",
                    provider.name,
                    iid,
                    type(exc).__name__,
                )
                fill_failed = True
        merged = merge_snapshots(snaps)
        if merged is not None:
            # Complete the partial fill with what the store already knows (F2). The
            # store keeps ONE latest row per instrument, so upserting a merge in which
            # a provider was down would delete the fields that provider uniquely
            # supplied. ``fill_failed`` is deliberately untouched: a coalesced row is
            # still a row the caller did not get from the network, so ``degraded`` keeps
            # reporting the outage. Never feed ``existing`` into ``merge_snapshots`` —
            # that would republish stored values under a fresh ``as_of`` and mangle the
            # per-source ranking (see the merge's own docstring).
            merged = coalesce(merged, existing)
            # Persisting the fill is what makes the next request a store read.
            self._store.upsert([merged])
            return merged, False, fill_failed
        if existing is not None:
            # Nothing fresh arrived; the caller gets the aged row and is told so.
            return existing, False, True
        return None, False, fill_failed

    def _is_stale(self, snap: FundamentalsSnapshot) -> bool:
        # Aged out of the accepted window. Computed from the snapshot already in
        # hand rather than ``store.is_fresh``, which would read the whole file twice.
        age_days = (datetime.now(UTC).date() - snap.as_of).days
        return age_days > self._config.stale_after_days

    def _select_providers(self, source: str | None) -> list[FundamentalsProvider]:
        """Every enabled provider for ``auto`` (design §5), otherwise just the named one.

        ``auto`` is the merge case, not a provider name: Yahoo brings float and
        sector, NSE brings the authoritative share counts and face value, and only a
        request that reaches both gets the whole row. A name that matches nothing
        selects nothing, which still serves a stored row and only fails cold.
        """
        if source in _AUTO_SOURCES:
            return list(self._providers)
        return [provider for provider in self._providers if provider.name == source]

    def _build_payload(
        self,
        iid: InstrumentId,
        snap: FundamentalsSnapshot,
        requested: Sequence[str],
        from_store: bool,
        fill_failed: bool,
    ) -> dict[str, Any]:
        # ``to_dict`` drops nulls, but null is not the only absent shape: a row that
        # reached the store without going through ``merge_snapshots`` (a hand-upserted
        # backfill, a legacy capture) can carry ``float_shares=0`` or ``sector=""``, and
        # those are placeholders, not facts. The read side therefore applies the SAME
        # ``is_absent`` rule the merge does — never a 0 on the wire, never counted as a
        # returned field for coverage.
        available = snap.to_dict()
        returned = [name for name in requested if not is_absent(getattr(snap, name))]
        incomplete = len(returned) != len(requested)
        payload: dict[str, Any] = {
            "instrument": str(iid),
            "as_of": snap.as_of.isoformat(),
            "source": snap.source,
            "fields": {name: available[name] for name in returned},
            # ``complete`` reads the request, not the row: every *effectively-requested*
            # field was returned. A caller who asked for two fields off a row that
            # carries those two is complete even if the row has other holes, and a
            # caller who asked for all six gets ``complete=false`` for each hole. That
            # is what makes design §5's "provider down but a stale snapshot exists →
            # degraded=true, coverage.complete=false" hold: the aged row is only called
            # complete when it genuinely carries the whole request.
            "coverage": {
                "requested": list(requested),
                "returned": returned,
                "complete": not incomplete,
            },
            "degraded": bool(fill_failed or incomplete),
            "cached": bool(from_store),
        }
        return payload

    # ----------------------------------------------------------------- derive

    def _derive_ltp(self, iid: InstrumentId) -> tuple[Decimal, int] | None:
        """Read one instrument's live LTP off the quote service, or ``None``.

        The default ``derive`` callable (wired by Tasks 9/10 as
        ``derive=svc._derive_ltp``). A price-fetch failure — the router being down,
        a ``GatewayError`` from resolution, a broker payload missing the field —
        degrades the *derived block*, not the fundamentals read, so the quote call
        is blanket-wrapped with a debug log; the caller sees ``market_cap=None``
        with a 200 rather than a 500 caused by a feed nobody asked about.
        Non-finite and non-positive prices (pre-open ``ltp=0`` included) are
        treated as absent, matching the market-data NaN-safety ruling.
        """
        if self._quotes is None:
            return None
        try:
            envelope = self._quotes.quotes([str(iid)])
            quote = (envelope.get("quotes") or {}).get(str(iid))
            if not quote or quote.get("ltp") is None:
                return None
            ltp = Decimal(str(quote["ltp"]))
            if not ltp.is_finite() or ltp <= 0:
                return None
            # Present-but-None ``ts`` collapses to 0 like a missing key: the quote
            # payload's timestamp is informational, and losing a valid market cap to
            # ``int(None)`` inside the blanket handler is the worse failure.
            return ltp, int(quote.get("ts") or 0)
        except Exception as exc:  # noqa: BLE001 — a price feed must not 500 the read
            log.debug(
                "fundamentals LTP derivation failed for %s (%s: %s)",
                iid,
                type(exc).__name__,
                exc,
            )
            return None

    def _compute_derived(
        self,
        snap: FundamentalsSnapshot,
        derive: Callable[[InstrumentId], tuple[Decimal, int] | None],
    ) -> dict[str, Any]:
        """Market cap from the snapshot's share count times the derived price.

        Nulls, not guesses: no price, no share count, or a zero count (a real
        hand-upserted row can carry zeros where the broker had no data) all yield
        ``None`` for the field they touch. Both arms test with :func:`is_absent`, the
        merge's own rule — ``free_float_pct`` needs it on *both* counts because a zero
        denominator would raise and a zero float is a placeholder, not a 0% fact.
        """
        price = derive(snap.instrument_id)
        market_cap = None
        free_float_pct = None
        # One absence rule for both arms (``is_absent``, as in the merge and the
        # payload): a 0 count is a placeholder, and ``Decimal(0) * ltp`` used to
        # render a confident ``market_cap: "0.00"`` for a row that has no count. The
        # locals carry the narrowing mypy cannot get out of a bare predicate call.
        shares = None if is_absent(snap.shares_outstanding) else snap.shares_outstanding
        floating = None if is_absent(snap.float_shares) else snap.float_shares
        if price is not None:
            ltp, ts = price
            if shares is not None:
                cap = (Decimal(shares) * ltp).quantize(Decimal("0.01"))
                market_cap = {
                    "value": str(cap),
                    "currency": "INR",
                    "as_of_price_ts": ts,
                    "ltp": str(ltp),
                }
            if shares is not None and floating is not None:
                free_float_pct = round(floating / shares * 100, 2)
        return {"market_cap": market_cap, "free_float_pct": free_float_pct}


__all__ = ["FundamentalsService"]
