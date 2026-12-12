"""Indicator feature cache in the lake (W3F T2, wave 6).

A research sweep recomputes the same indicator over the same bars for every
parameter combination it tries: the indicator is the expensive part and it does
not depend on the strategy, so it is recomputed once per sweep for nothing.
This cache writes the values into the lake once and reads them back.

Two decisions make it safe rather than merely fast:

* **The key is the whole input.** ``FeatureRequest`` hashes the instrument, the
  indicator, its parameters, the timeframe, the window **and a digest of the
  bars**. A cache keyed only by "sma(20) on RELIANCE" would return yesterday's
  values for today's bars, which is a silent wrong answer — the one failure a
  cache must never have.
* **It writes through ``LakeWriter``.** The lake has one atomic write path
  (tmp → fsync → replace → directory fsync) under the lake lock, and a second
  one is how a reader sees half a partition. ``rewrite_parquet`` is that path.

Layout: ``<lake>/features/<symbol>/<key>.parquet``, one file per
(instrument, spec, window, bar digest). It is not Hive-partitioned like the
bars because it is not queried by symbol: it is read back by exact key.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from tradex_market_data.lake_writer import LakeWriter


@dataclass(frozen=True, slots=True)
class FeatureRequest:
    """One indicator computation, identified by every input that changes it."""

    instrument: str
    calculation_id: str
    parameters: Mapping[str, Any]
    timeframe: str
    start: datetime
    end: datetime
    #: A digest of the bars the values are computed from (timestamps + closes
    #: are enough, and cheap). Without it a cache hit is a guess about which
    #: bars produced the stored values.
    bars_digest: str

    def key(self) -> str:
        """The cache key: a sha256 of every field that changes the values."""
        payload = json.dumps(
            {
                "instrument": self.instrument,
                "calculation_id": self.calculation_id.lower(),
                "parameters": {str(k): str(v) for k, v in sorted(self.parameters.items())},
                "timeframe": self.timeframe,
                "start": self.start.isoformat(),
                "end": self.end.isoformat(),
                "bars_digest": self.bars_digest,
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @property
    def relative_path(self) -> Path:
        return Path("features") / self.instrument / f"{self.key()}.parquet"


class FeatureCache:
    """Read-through cache for indicator values, stored in the lake."""

    def __init__(
        self, writer: LakeWriter | None = None, *, root: Path | str | None = None
    ) -> None:
        self._writer = writer or LakeWriter(root)
        #: Set by ``get`` so a caller can tell a hit from a recompute.
        self.hits = 0
        self.misses = 0

    @property
    def root(self) -> Path:
        return self._writer.root

    def path_for(self, request: FeatureRequest) -> Path:
        return self.root / request.relative_path

    def peek(self, request: FeatureRequest) -> Sequence[float | None] | None:
        """The stored values for *request*, or ``None`` when it is not cached."""
        path = self.path_for(request)
        if not path.is_file():
            return None
        frame = pd.read_parquet(path)
        return [None if pd.isna(v) else float(v) for v in frame["value"].tolist()]

    def put(self, request: FeatureRequest, values: Sequence[float | None]) -> None:
        """Store *values* through the lake's one atomic write path."""
        frame = pd.DataFrame(
            {
                "index": list(range(len(values))),
                "value": pd.Series(list(values), dtype="float64"),
            }
        )
        self._writer.rewrite_parquet(self.path_for(request), frame)

    def get(
        self, request: FeatureRequest, compute: Callable[[], Sequence[float | None]]
    ) -> Sequence[float | None]:
        """Return cached values, or compute them once and store them.

        The stored list is length-aligned with the computation, `None` for an
        unwarmed bar; a cached ``None`` is a value, not a miss.
        """
        cached = self.peek(request)
        if cached is not None:
            self.hits += 1
            return cached
        self.misses += 1
        values = list(compute())
        self.put(request, values)
        return values


__all__ = ["FeatureCache", "FeatureRequest"]
