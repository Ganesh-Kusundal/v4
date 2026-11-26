"""Provider construction and the Phase-1 field merge across sources.

``build_providers`` is the one place the enabled/disabled flags turn into instances,
so ``FundamentalsService`` (Task 7) builds the list once and tests hand in fakes.
``merge_snapshots`` folds whatever those providers returned into a single row.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from tradex_domain.fundamentals import FundamentalsProvider, FundamentalsSnapshot

from tradex_market_data.fundamentals.providers.nse import NSEFundamentalsProvider
from tradex_market_data.fundamentals.providers.yahoo import YahooFundamentalsProvider

log = logging.getLogger(__name__)

__all__ = [
    "NSEFundamentalsProvider",
    "YahooFundamentalsProvider",
    "build_providers",
    "merge_snapshots",
]

# NSE publishes these about its own listings, so it outranks everything else; Yahoo
# is the only source for the descriptive pair and the fallback for a float NSE lacked.
_NSE_FIELDS = ("shares_outstanding", "face_value", "isin", "float_shares")
_YAHOO_FIELDS = ("sector", "industry")
_MERGED_FIELDS = _NSE_FIELDS + _YAHOO_FIELDS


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

    Field by field, the source named above wins, and every other snapshot — of any
    source, including ones this module has never heard of — is the fallback in input
    order. Returns ``None`` when nothing usable came in.

    A snapshot only counts if it actually supplied a value: ``source`` joins the
    contributing snapshots in input order, and ``as_of`` is the newest ``as_of``
    among those contributors, so a row that lost every field cannot drag the
    effective date forward. Duplicate snapshots of one source resolve to the newest,
    whole: a stale row's unique value would otherwise be published under a fresher
    ``as_of`` than it deserves (the drop is logged at debug when it loses data).
    """
    valid = [s for s in snaps if s is not None]
    if not valid:
        return None
    _require_one_instrument(valid)
    ordered = _newest_per_source(valid)

    values: dict[str, Any] = {}
    winners: list[FundamentalsSnapshot] = []
    for fields, preferred_source in ((_NSE_FIELDS, "nse"), (_YAHOO_FIELDS, "yahoo")):
        ranking = [s for s in ordered if s.source == preferred_source] + [
            s for s in ordered if s.source != preferred_source
        ]
        for field in fields:
            for snap in ranking:
                value = getattr(snap, field)
                if value is None:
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
    data, so the drop is named in a debug log rather than staying silent.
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
            if getattr(dropped, f) is not None and getattr(kept, f) is None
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
