"""DeskState <-> JSON blob. Decoding builds each dataclass field by field, so an
unexpected stored key can never become an attribute."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, fields
from datetime import date
from typing import Any

from tradex_application.desk.types import Attestations, Candidate, MarketEvidence
from tradex_application.desk.workspace import (
    ArchivedDay,
    DeskDay,
    DeskState,
    HydratableCandidate,
    JournalEntry,
    MacroContext,
    RoutineProgress,
    SectorPerformance,
)

CODEC_VERSION = 1


class DeskBlobError(ValueError):
    """The stored blob is missing, a different version, or malformed."""


def _clean(x: Any) -> Any:
    # JSON has no NaN/Inf; null is what a non-finite float is stored as.
    if isinstance(x, float) and not math.isfinite(x):
        return None
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    return x


def state_to_blob(state: DeskState) -> dict[str, Any]:
    body = asdict(state)
    for c in body["candidates"]:
        c["position_plan"] = None  # derived, recomputed on hydration
    return {"v": CODEC_VERSION, "state": _clean(body)}


def _plain(cls: type, m: Any) -> Any:
    """Construct a flat dataclass from the keys it declares (others ignored)."""
    if not isinstance(m, Mapping):
        raise TypeError(f"{cls.__name__} must be an object")
    return cls(**{f.name: m[f.name] for f in fields(cls) if f.name in m})


def _list(v: Any) -> list[Any]:
    if not isinstance(v, list):
        raise TypeError("expected a list")
    return v


def _day(m: Any) -> DeskDay:
    d = _plain(DeskDay, m)
    if d.date:
        date.fromisoformat(d.date)  # an unparseable date would silently stop the daily roll
    return DeskDay(
        date=d.date,
        macro_context=_plain(MacroContext, m.get("macro_context", {})),
        routine_progress=_plain(RoutineProgress, m.get("routine_progress", {})),
        is_no_trade_day=d.is_no_trade_day,
        manual_no_trade_override=d.manual_no_trade_override,
    )


def _market(m: Any) -> MarketEvidence:
    ev = _plain(MarketEvidence, m)
    nan = float("nan")
    return MarketEvidence(
        price=nan if ev.price is None else ev.price,
        day_change_pct=nan if ev.day_change_pct is None else ev.day_change_pct,
        avg_daily_volume=nan if ev.avg_daily_volume is None else ev.avg_daily_volume,
        bid_price=nan if ev.bid_price is None else ev.bid_price,
        ask_price=nan if ev.ask_price is None else ev.ask_price,
        atr14=nan if ev.atr14 is None else ev.atr14,
        atr_timeframe=ev.atr_timeframe,
        beta=ev.beta,
        book_observed=ev.book_observed,
        bid_depth_qty=ev.bid_depth_qty,
    )


def _sector(m: Any) -> SectorPerformance:
    s = _plain(SectorPerformance, m)
    return SectorPerformance(
        sector=s.sector, change_pct=s.change_pct, status=s.status,
        index_symbol=s.index_symbol, index_level=s.index_level, source=s.source,
        liquid_peers=tuple(_list(m.get("liquid_peers", []))),
    )


def _candidate(m: Any) -> HydratableCandidate:
    h = _plain(HydratableCandidate, m)
    return HydratableCandidate(
        id=h.id, symbol=h.symbol, sector=h.sector, status=h.status,
        candidate=None if m.get("candidate") is None else _plain(Candidate, m["candidate"]),
        market=None if m.get("market") is None else _market(m["market"]),
        current_price=h.current_price, day_change_pct=h.day_change_pct,
        position_plan=None,
        order_id=h.order_id, cancel_idempotency_key=h.cancel_idempotency_key,
        submission_uncertain=h.submission_uncertain,
        attest=_plain(Attestations, m.get("attest", {})),
        source=h.source,
        evidence=h.evidence,
    )


def state_from_blob(blob: Mapping[str, Any]) -> DeskState:
    if not isinstance(blob, Mapping) or blob.get("v") != CODEC_VERSION:
        raise DeskBlobError(
            "unsupported desk blob version: "
            f"{blob.get('v') if isinstance(blob, Mapping) else None!r}"
        )
    try:
        s = blob["state"]
        d = _plain(DeskState, s)
        return DeskState(
            active_demo=d.active_demo,
            trading_day=None if s.get("trading_day") is None else _day(s["trading_day"]),
            news_events=tuple(_list(s.get("news_events", []))),
            sectors=tuple(_sector(x) for x in _list(s.get("sectors", []))),
            candidates=tuple(_candidate(x) for x in _list(s.get("candidates", []))),
            journal_entries=tuple(
                _plain(JournalEntry, x) for x in _list(s.get("journal_entries", []))
            ),
            archived_days=tuple(
                ArchivedDay(date=a.date, symbols=tuple(_list(x.get("symbols", []))))
                for x in _list(s.get("archived_days", []))
                for a in (_plain(ArchivedDay, x),)
            ),
            revenge_cooldown_active=d.revenge_cooldown_active,
            last_loss_symbol=d.last_loss_symbol,
        )
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise DeskBlobError(f"malformed desk blob: {e}") from e
