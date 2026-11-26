"""Provider construction and the Phase-1 field merge across sources.

``build_providers`` is the one place the enabled/disabled flags turn into instances,
so ``FundamentalsService`` (Task 7) builds the list once and tests hand in fakes.
``merge_snapshots`` folds whatever those providers returned into a single row; a
field only counts as supplied when it carries a usable value (see ``is_absent``).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Any, overload

from tradex_domain.fundamentals import FundamentalsProvider, FundamentalsSnapshot

from tradex_market_data.fundamentals.providers.nse import NSEFundamentalsProvider
from tradex_market_data.fundamentals.providers.yahoo import YahooFundamentalsProvider

log = logging.getLogger(__name__)

__all__ = [
    "NSEFundamentalsProvider",
    "YahooFundamentalsProvider",
    "build_providers",
    "coalesce",
    "is_absent",
    "merge_snapshots",
]

# Per field, the sources that outrank the rest; everything else follows in input
# order. NSE publishes these about its own listings, so it leads every numeric row.
# ``float_shares`` is the one field with a second authoritative voice: NSE omits it
# for many symbols while Yahoo leads with it, so yahoo outranks an unranked source
# there even though an unranked row listed first would otherwise take the field.
_FIELD_RANKING: dict[str, tuple[str, ...]] = {
    "float_shares": ("nse", "yahoo"),
    "shares_outstanding": ("nse",),
    "face_value": ("nse",),
    "isin": ("nse",),
    "sector": ("yahoo",),
    "industry": ("yahoo",),
}
_MERGED_FIELDS = tuple(_FIELD_RANKING)


def is_absent(value: Any) -> bool:
    """True when a field value carries no information worth publishing.

    Public because it is the repo's ONE absence rule: :func:`merge_snapshots` and
    :func:`coalesce` use it to decide what a source supplied, and the gateway's payload
    builder uses it to decide what a *stored* row supplied — the store hands back a
    hand-upserted ``0`` untouched, so without the same test on the read side a zero
    would reach the wire as a coverage-complete fact.

    ``None``, a blank string and a non-positive number are all "this source had
    nothing here". The zero case is what makes it more than a None check: NSE serves
    ``"0"`` for a float it does not publish, and treating that as a value would mask
    a real Yahoo share count with a float of zero. Applied uniformly to all six
    fields — a face value of 0 has no better claim to be published than a float of 0.

    Non-finite numbers are absent whatever their sign, and that has to be checked
    before any ordering: a ``Decimal`` NaN raises ``InvalidOperation`` on both
    ``value > 0`` and ``value <= 0``, a float NaN compares False in both directions,
    and an infinity would otherwise read as a very large real value.
    """
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (Decimal, float, int)):
        # Each float-ish type gets its own finite test: a stdlib float has no
        # ``is_finite()`` method (that one is numpy's), and ``math.isfinite`` must not
        # stand in for the Decimal branch because it converts through ``float`` —
        # ``math.isfinite(Decimal("1E+400"))`` is False for a perfectly finite value,
        # which would discard a large-but-real number. ``Decimal.is_finite`` is exact.
        # An ``int`` has no non-finite member, so it falls straight to the comparison.
        if isinstance(value, Decimal) and not value.is_finite():
            return True
        if isinstance(value, float) and not math.isfinite(value):
            return True
        return not value > 0
    return False


def build_providers(
    *,
    yahoo_enabled: bool = True,
    nse_enabled: bool = True,
    yahoo: FundamentalsProvider | None = None,
    nse: FundamentalsProvider | None = None,
) -> list[FundamentalsProvider]:
    """Return the enabled providers, ``[yahoo, nse]``.

    Injected instances are used as-is (identity preserved) so a test can assert on
    the object it passed in. The flags still govern: a disabled source stays out of
    the list even when an instance was handed over, because turning a source off has
    to work without also rewiring the caller.
    """
    providers: list[FundamentalsProvider] = []
    if yahoo_enabled:
        providers.append(yahoo if yahoo is not None else YahooFundamentalsProvider())
    if nse_enabled:
        providers.append(nse if nse is not None else NSEFundamentalsProvider())
    return providers


def merge_snapshots(snaps: Sequence[FundamentalsSnapshot | None]) -> FundamentalsSnapshot | None:
    """Fold one instrument's per-source snapshots into a single Phase-1 row.

    Expects raw per-provider rows for ONE instrument; feeding back a previously
    merged row (whose ``source`` contains ``"+"``) treats it as an unknown source.

    Field by field, the sources named in ``_FIELD_RANKING`` win, in that order, and
    every other snapshot — of any source, including ones this module has never heard
    of — is the fallback in input order. Returns ``None`` when nothing usable came in.

    A snapshot only counts if it actually supplied a value: ``None``, a blank string,
    a non-positive number and a non-finite one all lose to a real value from a
    lower-ranked source (``is_absent``). That is also what keeps a zero-filled NSE row
    from publishing ``float_shares=0`` over Yahoo's count.

    ``source`` joins the contributing snapshots in input order, and ``as_of`` is the
    newest ``as_of`` among those contributors, so a row that lost every field cannot
    drag the effective date forward. Duplicate snapshots of one source resolve to the
    newest, whole: a stale row's unique value would otherwise be published under a
    fresher ``as_of`` than it deserves (the drop is logged at debug when it loses
    data).
    """
    valid = [s for s in snaps if s is not None]
    if not valid:
        return None
    _require_one_instrument(valid)
    ordered = _newest_per_source(valid)

    values: dict[str, Any] = {}
    winners: list[FundamentalsSnapshot] = []
    for field, preferred in _FIELD_RANKING.items():
        for snap in _ranking_for(ordered, preferred):
            value = getattr(snap, field)
            if is_absent(value):
                continue
            values[field] = value
            # Identity, not equality: this only dedupes ``winners`` so each
            # contributing row is attributed once, and two distinct rows that
            # happen to compare equal must stay two separate contributors.
            if not any(snap is done for done in winners):
                winners.append(snap)
            break

    # ``source`` follows the caller's ordering, not the order the fields happened to
    # be resolved in: ``[yahoo, nse]`` in has to read ``"yahoo+nse"`` out.
    contributors = [s for s in ordered if any(s is won for won in winners)]

    if not contributors:
        return None

    return FundamentalsSnapshot(
        instrument_id=valid[0].instrument_id,
        as_of=max(s.as_of for s in contributors),
        source="+".join(s.source for s in contributors),
        float_shares=values.get("float_shares"),
        shares_outstanding=values.get("shares_outstanding"),
        face_value=values.get("face_value"),
        isin=values.get("isin"),
        sector=values.get("sector"),
        industry=values.get("industry"),
    )


@overload
def coalesce(new: None, stored: FundamentalsSnapshot | None) -> None: ...


@overload
def coalesce(
    new: FundamentalsSnapshot, stored: FundamentalsSnapshot | None
) -> FundamentalsSnapshot: ...


def coalesce(
    new: FundamentalsSnapshot | None, stored: FundamentalsSnapshot | None
) -> FundamentalsSnapshot | None:
    """Complete a partial fill with the values the stored row already has.

    The store keeps ONE latest row per instrument, so persisting a merge in which a
    provider was down would *delete* the fields that provider uniquely supplied — a
    Yahoo-only refill drops NSE's ``shares_outstanding``, ``face_value`` and ``isin``.
    This carries those across: each Phase-1 field takes ``stored``'s value only when
    ``new``'s is absent (see :func:`is_absent`) and ``stored``'s is present.

    It is not a merge and must not be used as one:

    * ``new is None`` returns ``None``, never ``stored``. A failed fill is a failed
      fill; callers keep their own aged-row fallback so ``degraded`` still means
      something on the wire.
    * ``as_of`` and ``source`` stay the new row's — including for carried fields:
      a stored value survives under the *fresh* date. That is the accepted trade of
      a one-row-per-instrument store (and it avoids re-ranking: :func:`merge_snapshots`
      on ``[stored, new]`` would rank by ``source``, which a persisted merge
      ("yahoo+nse") no longer matches). The cost: the next store-first read of the
      row reports ``degraded: false`` even for the carried-forward fields.
    * A stored row for a different instrument is ignored, not folded in.

    Returns ``new`` unchanged when there is nothing to take from it.
    """
    if new is None:
        return None
    if stored is None or stored.instrument_id != new.instrument_id:
        return new
    carried = {
        name: getattr(stored, name)
        for name in _MERGED_FIELDS
        if is_absent(getattr(new, name)) and not is_absent(getattr(stored, name))
    }
    return replace(new, **carried) if carried else new


def _ranking_for(
    ordered: Sequence[FundamentalsSnapshot], preferred: Sequence[str]
) -> list[FundamentalsSnapshot]:
    """Snapshots in ``preferred`` source order, then the rest in input order.

    The ranks themselves decide the order — ``[yahoo, nse]`` in still tries nse first
    for a float — and ``_newest_per_source`` guarantees at most one snapshot per
    source, so a source name resolves to a single row here.
    """
    by_source = {s.source: s for s in ordered}
    return [by_source[name] for name in preferred if name in by_source] + [
        s for s in ordered if s.source not in preferred
    ]


def _require_one_instrument(valid: Sequence[FundamentalsSnapshot]) -> None:
    """Refuse a merge across instruments rather than silently mis-merge it.

    ``instrument_id`` is a positional field of the result, so picking one of the
    inputs is a guess the caller would never see. Mixing instruments here is a
    caller bug — a per-instrument loop that lost its grouping.
    """
    first = valid[0].instrument_id
    for snap in valid[1:]:
        if snap.instrument_id != first:
            raise ValueError(
                "merge_snapshots needs snapshots for one instrument, got "
                f"{first} and {snap.instrument_id}"
            )


def _newest_per_source(valid: Sequence[FundamentalsSnapshot]) -> list[FundamentalsSnapshot]:
    """Keep one snapshot per ``source``, the newest ``as_of``.

    Input order (of first appearance) is preserved so ``source`` stays a stable,
    caller-visible ordering rather than an artifact of dict iteration. Same-day
    duplicates keep the earlier-listed row: nothing in the data says which is newer.
    When the dropped row carried a value the survivor lacks the merge loses real
    data, so the drop is named in a debug log rather than staying silent — "lacks"
    uses the same ``is_absent`` rule as the merge, so a zero the merge would discard
    does not get mourned as lost data.
    """
    newest: dict[str, FundamentalsSnapshot] = {}
    for snap in valid:
        current = newest.get(snap.source)
        if current is None:
            newest[snap.source] = snap
            continue
        kept, dropped = (snap, current) if snap.as_of > current.as_of else (current, snap)
        lost = [
            f
            for f in _MERGED_FIELDS
            if not is_absent(getattr(dropped, f)) and is_absent(getattr(kept, f))
        ]
        if lost:
            log.debug(
                "merge_snapshots dropped %s snapshot for %s (as_of %s); it uniquely held %s",
                dropped.source,
                dropped.instrument_id,
                dropped.as_of,
                ",".join(lost),
            )
        newest[snap.source] = kept
    return list(newest.values())
