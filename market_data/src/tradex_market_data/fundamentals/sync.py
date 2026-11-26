"""Scheduled fundamentals ingest: fetch providers, merge, persist. Off the hot path."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from tradex_domain.fundamentals import FundamentalsProvider
from tradex_domain.value_objects import InstrumentId

from tradex_market_data.fundamentals.providers import coalesce, merge_snapshots

log = logging.getLogger(__name__)


class SyncFundamentalsService:
    """Fetch the whole id list per provider, merge per instrument, persist once.

    ``providers`` is any sequence of objects exposing ``name`` and
    ``fetch(ids) -> Sequence[FundamentalsSnapshot]`` (the real
    ``FundamentalsProvider`` protocol or test fakes). A provider that raises is
    logged and skipped so one down source cannot abort the batch.

    Because the store keeps ONE latest row per instrument, a merged row is coalesced
    with the stored one before it is written: a backfill that loses NSE mid-run must not
    delete the ``shares_outstanding``/``face_value``/``isin`` an earlier run stored. The
    stored rows are read with :meth:`FundamentalsStore.read_many`, one parse for the
    whole batch.
    """

    def __init__(self, store, providers: Sequence[FundamentalsProvider]) -> None:
        self._store = store
        self._providers = list(providers)

    def sync(self, ids: Sequence[InstrumentId]) -> int:
        snaps = []
        for provider in self._providers:
            try:
                snaps.extend(provider.fetch(list(ids)))
            except Exception:  # noqa: BLE001 — a down provider must not abort the batch
                name = getattr(provider, "name", provider)
                log.warning("sync: provider %s failed", name, exc_info=True)
        stored = self._store.read_many(list(ids))
        merged = []
        # merge_snapshots raises on mixed instrument ids, so group before folding.
        by_id: dict[str, list] = {}
        for s in snaps:
            by_id.setdefault(str(s.instrument_id), []).append(s)
        for group in by_id.values():
            m = merge_snapshots(group)
            if m is not None:
                merged.append(coalesce(m, stored.get(str(m.instrument_id))))
        if merged:
            self._store.upsert(merged)
        return len(merged)
